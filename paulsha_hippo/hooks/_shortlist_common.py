"""Prompt-time shortlist: bm25 search -> shortlist injection + offered recording. Best-effort IO."""
from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import secrets
import shlex
import hashlib
import time
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from paulsha_hippo import push_shadow
from paulsha_hippo.importer.config import default_projects_path, load_projects_config
from paulsha_hippo.importer.project_resolver import resolve_project
from paulsha_hippo.moc import frontmatter_io as fio, search as search_mod
from paulsha_hippo.retrieval import (
    ShortlistPackReport,
    WIRE_MAX_BYTES,
    encode_claude_envelope,
    encode_copilot_envelope,
    first_informative_line as _first_informative_line,
    format_shortlist,
    is_contentless_prompt,
    is_machine_prompt,
    is_policy_rejected_meta,
    is_safe_locator,
    is_valid_slice_id,
    pack_shortlist_detailed,
    shortlist_header,
    shortlist_row,
    to_fts_query,
)
from paulsha_hippo.runtime_flags import load_flags
from paulsha_hippo.topic import collapse_same_topic
from paulsha_hippo.hooks._wakeup_common import (
    hippo_invocation, log_warn, offered_map_path as _offered_map_path, validate_tool,
)

SHORTLIST_K = 3
SHORTLIST_FETCH_K = 12

# Offer 早停門檻（issue：shortlist offer 訊噪比）。實測：每個 user prompt 觸發一次
# offer、長 session 累積 p90=39、max=127 個唯一 offered slice，但 9 次 offered→read
# 中 7 次發生在第 0-1 個 offer 事件、2 次在第 6 個，第 7 個事件之後零讀取——對「一直
# 沒在讀的 session」持續 offer 是純 context 污染。8 保留完整安全邊際（比實測讀取發生
# 的最後一個事件序號 6 多兩個事件）。
OFFER_STOP_AFTER_EVENTS = 8

DELIVERY_VERSION = "1"
_delivery_phase_hook: Callable[[str], None] = lambda phase: None


class DeliveryResult(tuple):
    """Small immutable result; status describes local emission only, never host delivery."""
    __slots__ = ()
    def __new__(cls, status: str, attempt_id: str = "", reason: str = ""):
        return tuple.__new__(cls, (status, attempt_id, reason))
    status = property(lambda self: self[0])
    attempt_id = property(lambda self: self[1])
    reason = property(lambda self: self[2])


def _delivery_state_path(root: Path, tool: str, session_id: str) -> Path:
    key = hashlib.sha256((tool + "\0" + session_id).encode("utf-8")).hexdigest()
    return Path(root) / "runtime" / "wakeup" / "delivery" / f"{key}.json"


def _read_delivery_state(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def delivery_suppressed(root: Path, tool: str, session_id: str) -> bool:
    """Check pending/unknown delivery state before flag routing; corrupt state fails closed."""
    if not session_id or session_id == "unknown":
        return True
    path = _delivery_state_path(root, tool, session_id)
    try:
        with _session_lock(_offered_map_path(root, tool, session_id)):
            return _delivery_suppressed_locked(root, tool, session_id, path)
    except Exception:
        return True


def _delivery_suppressed_locked(root: Path, tool: str, session_id: str,
                                path: Path | None = None) -> bool:
    """Reconcile pending delivery while caller owns this session's lock."""
    path = path or _delivery_state_path(root, tool, session_id)
    try:
        state = _read_delivery_state(path)
        if state is None:
            return path.exists()
        attempt_id = state.get("attempt_id")
        if attempt_id:
            try:
                ledger = Path(root) / "runtime" / "ledger" / "offered.jsonl"
                for line in ledger.read_text(encoding="utf-8").splitlines():
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if (event.get("attempt_id") == attempt_id
                            and event.get("session_id") == session_id
                            and event.get("tool") == tool):
                        pairs = [(item["sl_id"], item["path"]) for item in event.get("offered", [])
                                 if isinstance(item, dict) and item.get("sl_id") and item.get("path")]
                        _commit_offered_map(_offered_map_path(root, tool, session_id), pairs)
                        path.unlink(missing_ok=True)
                        return False
            except OSError:
                pass
        if state.get("status") == "unknown":
            return True
        if state.get("status") == "pending" and float(state.get("deadline", 0)) <= time.time():
            state["status"] = "unknown"
            state["reason"] = "reservation expired without a committed ledger event"
            _write_delivery_state(path, state)
            return True
        return state.get("status") != "released"
    except Exception:
        return True


def _write_delivery_state(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}-{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        dirfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _families(root: Path) -> tuple:
    """讀 projects.yaml 的 families（同義專案分組），best-effort：讀取／解析失敗一律回 `()`。

    供 collapse_same_topic 的 family_key 跨專案別名判定用；本函式的失敗不得中斷
    shortlist 管線（呼叫端已在最外層 try/except 內），失敗即退回「不跨專案分組」。
    """
    try:
        return tuple(load_projects_config(default_projects_path(root)).families)
    except Exception:
        return ()


def _norm_title_key(s: str) -> str:
    return re.sub(r"[\W_]+", "", s).lower()


SUMMARY_MAX_CHARS = 160
_LIST_MARK_RE = re.compile(r"^(?:[-*+>]|\d+[.)])\s+")


def _clip(text: str) -> str:
    return text if len(text) <= SUMMARY_MAX_CHARS else text[: SUMMARY_MAX_CHARS - 1].rstrip() + "…"


def _summary(path: str, title: str = "") -> str:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""
    return _summary_of(text, title)


def _summary_of(text: str, title: str = "") -> str:
    """推薦列的一句話說明：第一句有內容的內文；整則只有標題時才退回第一個標題。

    「## 適用範圍」「## 事實」這類小標題說不出筆記在講什麼，agent 無從判斷要不要讀。
    """
    lines = text.splitlines()
    # skip YAML frontmatter if present
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
        lines = lines[end + 1:]
    tkey = _norm_title_key(title)
    heading = label = ""
    fenced = False
    for ln in lines:
        s = ln.strip()
        if s.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced or not s or s.startswith(("|", "相關標題：")):
            continue
        is_heading = s.startswith("#")
        s = (s.lstrip("#") if is_heading else _LIST_MARK_RE.sub("", s)).replace("**", "").strip()
        key = _norm_title_key(s)
        if not key or (tkey and key == tkey):
            continue
        if is_heading:
            heading = heading or s
            continue
        if not label and s.endswith((":", "：")):
            label = s  # 「規則：」這種引導句要接下一句才有意義
            continue
        return _clip(label + s)
    return _clip(label or heading)


def _redact(root: Path, tool: str, project: str, session_ref: str, text: str) -> str:
    """Boundary-check memory content before it is injected to the agent (memory-consumer).

    Uses policy.check_boundary and FAILS CLOSED: if the safety check is unavailable
    (any policy load/runtime error) we return "" so no un-redacted memory text reaches
    the model context. check_boundary loads a default policy and succeeds in normal
    operation, so this only suppresses the shortlist on a genuine redaction failure.
    """
    try:
        from paulsha_hippo import policy
        return policy.check_boundary(
            "external_to_raw", text, project_slug=project or "_unknown",
            session_ref=session_ref,
        ).text
    except Exception as exc:
        log_warn(root, tool, f"shortlist redaction failed; suppressing shortlist: {exc}")
        return ""


def _scan_offered_ledger(root: Path, tool: str, session_id: str) -> tuple[list[tuple[str, str]], int]:
    """單一 pass 掃描 offered ledger：回傳（本 (tool, session_id) 的 (sl_id, path) 清單，事件筆數）。

    事件筆數＝符合 session_id＋tool 的 ledger 行數（同一行＝同一次 offer 事件，不論該行
    內含幾個 (sl_id, path)）——OFFER_STOP_AFTER_EVENTS 早停判斷即以此為準。與
    `_offered_pairs_from_ledger`（見下）共用同一次檔案讀取／逐行 parse，讓事件計數
    「近乎免費」地搭在既有掃描路徑上，不需為早停判斷再多掃一遍 offered.jsonl。
    讀不到（不存在／IO／單行壞）一律略過該來源（fail-open），不讓恢復路徑因殘缺 ledger 崩掉。
    """
    pairs: list[tuple[str, str]] = []
    event_count = 0
    try:
        raw = (root / "runtime" / "ledger" / "offered.jsonl").read_text(encoding="utf-8")
    except OSError:
        return pairs, event_count
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("session_id") != session_id or ev.get("tool") != tool:
            continue
        event_count += 1
        for item in ev.get("offered") or []:
            sid = item.get("sl_id") if isinstance(item, dict) else None
            p = item.get("path") if isinstance(item, dict) else None
            if sid and p:
                pairs.append((str(sid), str(p)))
    return pairs, event_count


def _offered_pairs_from_ledger(root: Path, tool: str, session_id: str) -> list[tuple[str, str]]:
    """從 append-only offered ledger 還原本 (tool, session_id) 曾 offer 的 (sl_id, path) 清單。

    ledger 是 offered 的**單一真值**、跨 session 共用（同一 offered.jsonl）；依 session_id＋tool
    過濾出本 session 的事件。per-session map 為此清單的衍生 cache——硬中止或 cache 寫入失敗
    落在「ledger 有、map 無」時，這裡是重建 map／判定 offered 的權威來源。讀不到（不存在／IO／
    單行壞）一律略過該來源（fail-open），不讓恢復路徑因殘缺 ledger 崩掉。
    """
    pairs, _ = _scan_offered_ledger(root, tool, session_id)
    return pairs


def _load_offered_ids(root: Path, tool: str, session_id: str) -> set[str]:
    """本 (tool, session_id) 已 offer 的 sl_id 集合——以 offered ledger（單一真值）為準。

    回傳 per-session map 的 sl_id ∪ offered ledger 的 sl_id。map 是衍生 cache：反轉發布順序
    （先 ledger 後 map）後，硬中止／cache 寫入失敗可能落在「ledger 有、map 無」，聯集 ledger
    使去重判定不漏掉已 offer 的 slice——既不重複送達、也不永久去重。純讀取、不持鎖、不寫檔，
    可安全在既有 per-session flock 臨界區內呼叫（reconcile 已於同鎖內先補齊 map）。map 讀取
    失敗（不存在／壞檔／非法 tool）視為空集合（fail-open），仍以 ledger 補全。
    """
    ids: set[str] = set()
    try:
        payload = json.loads(_offered_map_path(root, tool, session_id).read_text(encoding="utf-8"))
        by_id = payload.get("by_id")
        if isinstance(by_id, dict):
            ids.update(str(k) for k in by_id.keys())
    except Exception:
        pass
    ids.update(sid for sid, _ in _offered_pairs_from_ledger(root, tool, session_id))
    return ids


@contextlib.contextmanager
def _session_lock(mpath: Path):
    """Per-session 排他 flock（鎖檔固定命名、與 offered map 同目錄）。

    序列化同一 (tool, session_id) 的所有 writer。完整 recall 管線在此鎖內
    從「重讀 seen」一路持有到「ledger append＋map commit」，兩個進程對同一
    session 併發跑 build_shortlist_and_record 時不會各自讀到空 seen 而重複
    claim 同一 slice（重複曝光＋offered_count 膨脹）；直接呼叫 _record_offered
    的 writer 也共用同一把鎖，彼此互斥。持鎖進程死亡時 kernel 自動釋放，不
    殘留死鎖。
    """
    mpath.parent.mkdir(parents=True, exist_ok=True)
    lock_path = mpath.with_name(f".{mpath.name}.lock")
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(lock_handle, fcntl.LOCK_UN)


def _append_offered_ledger(root: Path, tool: str, session_id: str, project: str,
                           offered: list[tuple[str, str]],
                           collapsed: dict[str, list[str]] | None = None,
                           delivery: Mapping[str, Any] | None = None) -> None:
    """Append 一筆 offered 事件到 append-only ledger 並 fsync 落盤。呼叫端持 per-session flock。

    ledger 是 offered 的單一真值＋crash commit point：write 後 flush＋fsync 確保硬中止
    （SIGKILL／hook timeout／主機中斷）發生前已落盤——否則資料僅留在 Python／OS 緩衝，強制
    終止會連同「map 尚未更新」一起遺失，重現本 finding 的缺口（見 _publish_offered）。

    collapsed：同主題折疊掉的 slice_id 對照表（{kept_sl_id: [collapsed_sl_id, ...]}），
    僅供稽核——被折疊者不在 offered 內（沒 offer 就不能算 offered）。空 dict／None
    時省略該鍵，維持 flag-off／無折疊發生時的 ledger 事件與折疊功能上線前逐位元組相同。
    """
    led_dir = root / "runtime" / "ledger"
    led_dir.mkdir(parents=True, exist_ok=True)
    ev = {"ts": datetime.now(timezone.utc).isoformat(), "session_id": session_id,
          "tool": tool, "project": project,
          "offered": [{"sl_id": sid, "path": p} for sid, p in offered]}
    if collapsed:
        ev["collapsed"] = collapsed
    if delivery:
        ev.update({k: delivery[k] for k in ("attempt_id", "version", "decision_time", "emitted_time")
                   if k in delivery})
        if _read_precedes_offer(root, tool, session_id, offered, ev["ts"]):
            ev["timing_race"] = "read_before_offer"
    with (led_dir / "offered.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _commit_offered_map(mpath: Path, offered: list[tuple[str, str]]) -> None:
    """讀取→合併→原子替換 per-session sl_id<->path map。呼叫端須持 per-session flock。

    暫存檔 per-writer 唯一（pid＋隨機後綴）避免多 writer 互搶同名 tmp，replace
    仍原子。必須在 _session_lock 內呼叫，序列化 read→merge→replace——否則並發
    更新互相覆蓋（丟 slice）→ post-tool hook 把真實讀取誤記 offered:false。
    """
    mpath.parent.mkdir(parents=True, exist_ok=True)
    cur = {"by_path": {}, "by_id": {}}
    if mpath.exists():
        try:
            cur = json.loads(mpath.read_text(encoding="utf-8"))
        except Exception:
            cur = {"by_path": {}, "by_id": {}}
    for sid, p in offered:
        cur["by_path"][p] = sid
        cur["by_id"][sid] = p
    tmp = mpath.with_name(f".{mpath.name}.{os.getpid()}-{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
        tmp.replace(mpath)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _reconcile_offered_map(root: Path, tool: str, session_id: str, mpath: Path) -> int:
    """以 offered ledger（單一真值）補齊 per-session map——ledger 有但 map 無的 slice 寫回 map。呼叫端持 flock。

    map 是 ledger 的衍生 cache。反轉發布順序（先 ledger 後 map）後，硬中止或 map cache 寫入
    失敗會落在「ledger 有、map 無」；在同一把 per-session flock 內、claim 去重前先 reconcile，
    把 ledger 的 offered slice 補回 map，使 (a) 去重判定回到 ledger 真值、(b) post-tool 讀取端
    直接讀 map by_path 時拿到的即 ledger 可重建的真值。無缺漏時不寫檔（省去多餘的原子 replace，
    維持既有 map 冪等）。map 讀取失敗（壞檔）視為空 → 由 _commit_offered_map 以 ledger 重建。

    補寫（_commit_offered_map）為 **best-effort**：ledger 才是單一真值、_load_offered_ids 已無
    條件聯集 ledger sl_id，去重正確性不依賴這次快取健化是否成功。補寫失敗（磁碟滿／權限／IO——
    正是 _publish_offered 明文容忍的同一類故障）僅 log_warn、不 raise，避免無關的儲存層故障讓整輪
    claim/redact/publish fail-closed 而吞掉全新、從未 offer 過的命中 slice；下一輪仍會以 ledger 重試。

    回傳本 (tool, session_id) 的歷史 offer 事件筆數——與上面 reconcile 用的 pairs 出自同一次
    `_scan_offered_ledger` 掃描，供呼叫端做 OFFER_STOP_AFTER_EVENTS 早停判斷，不需為此再多掃
    一遍 offered.jsonl（見該常數與 build_shortlist_and_record 的早停分支）。
    """
    pairs, event_count = _scan_offered_ledger(root, tool, session_id)
    if not pairs:
        return event_count
    by_id: dict = {}
    try:
        payload = json.loads(mpath.read_text(encoding="utf-8"))
        if isinstance(payload.get("by_id"), dict):
            by_id = payload["by_id"]
    except Exception:
        by_id = {}
    missing = [(sid, p) for sid, p in pairs if by_id.get(sid) != p]
    if missing:
        # best-effort cache 健化（比照 _publish_offered 對同一 _commit_offered_map 的容忍）：
        # 補寫失敗只 log_warn、不 raise，讓本輪 claim/redact/publish 照常進行——ledger 為單一
        # 真值，_load_offered_ids 已聯集 ledger，去重正確性不依賴這次補寫；下輪仍以 ledger 重試。
        try:
            _commit_offered_map(mpath, missing)
        except Exception as exc:
            log_warn(root, tool,
                     f"offered map reconcile write failed; ledger remains authoritative "
                     f"and map will be retried from ledger next round: {exc}")
    return event_count


def _publish_offered(root: Path, tool: str, session_id: str, project: str,
                     mpath: Path, offered: list[tuple[str, str]],
                     collapsed: dict[str, list[str]] | None = None,
                     delivery: Mapping[str, Any] | None = None) -> None:
    """發布一筆 offered 事件——offered ledger 為單一真值＋commit point，per-session map 為可重建 cache。呼叫端持 flock。

    排序反轉為「先 ledger、後 map」並讓 ledger fsync 落盤，關閉前輪 map-先寫留下的
    crash-consistency 缺口：舊序在 map commit 與 ledger append 之間被 SIGKILL／hook timeout
    強制中止時，map 已標記 slice 為 seen 但 ledger 無事件 → 該 slice 永久被去重、不再送達
    （違反全有或全無）；前輪只修可捕捉例外路徑（rollback），涵蓋不到硬中止。

      1. 先 append 不可逆的 offered ledger 並 fsync（durable commit point）。失敗 → 尚無任何
         產物發布，raise 由外層 fail-closed，相同輸入可乾淨重試（無半發布、無重複事件）。
      2. 再更新可重建的 map cache。硬中止只會落在「ledger 有、map 無」＝安全側：map 為 ledger
         衍生，下一輪 _reconcile_offered_map／_load_offered_ids 以 ledger 為準補齊——既不永久遺漏、
         也不重複送達。

    map 更新失敗不回滾、不外拋（ledger 已是真值，其失敗態等同硬中止落點，由 reconcile 重建）：
    僅記 warning。若在此 fail-closed，會使 agent 收不到「已 commit」的 offer、重現前輪
    offered-but-undelivered 的指標膨脹，故降級為 best-effort cache 更新。
    """
    # 一律以 keyword 傳 collapsed（None／{} 時 _append_offered_ledger 內部即省略該鍵，
    # ledger 事件與折疊功能上線前逐位元組相同）；不再依 collapsed 真假切換 5-/6-arg
    # 呼叫形狀——那是為了遷就舊版 monkeypatch 替身的權宜寫法，正確做法是替身跟著新簽名走。
    if delivery is None:
        _append_offered_ledger(root, tool, session_id, project, offered, collapsed=collapsed)
    else:
        _delivery_phase_hook("before_ledger")
        _append_offered_ledger(root, tool, session_id, project, offered, collapsed=collapsed,
                               delivery=delivery)
        _delivery_phase_hook("before_map")
    try:
        _commit_offered_map(mpath, offered)
    except Exception as exc:
        log_warn(root, tool,
                 f"offered map cache update failed after ledger commit; map will be "
                 f"rebuilt from ledger on next reconcile: {exc}")


def _record_offered(root: Path, tool: str, session_id: str, project: str,
                    offered: list[tuple[str, str]],
                    collapsed: dict[str, list[str]] | None = None) -> None:
    """原子發布 offered（map commit＋ledger append），全程持 per-session flock。Best-effort。

    保留給直接呼叫端（顯式 recall 只記帳、既有並發測試）。完整 shortlist 管線改由
    build_shortlist_and_record 在同一把鎖內連同「重讀 seen → claim」一起持有（見該函式），
    使去重判定與 claim 對同一 session 原子。兩者皆委由 _publish_offered 原子發布——map
    commit 與 ledger append 全有或全無，任一階段失敗不單邊發布。
    """
    try:
        mpath = _offered_map_path(root, tool, session_id)
        with _session_lock(mpath):
            _publish_offered(root, tool, session_id, project, mpath, offered, collapsed)
    except Exception as exc:
        log_warn(root, tool, f"failed to record offered: {exc}")


def _session_has_engaged(root: Path, tool: str, session_id: str) -> bool:
    """本 (tool, session_id) 在 memory_usage.jsonl 中是否曾有讀取／applied 事件。

    判定依據（不分 offered true/false 的直讀也算——直讀一樣證明使用者主動在看記憶檔）：
      - ``source == "read"``（claude/copilot post-tool-use hook 對 Read 記下的事件）
      - ``kind == "applied"``（`hippo usage mark-applied` 寫入的顯式採用訊號）

    供 OFFER_STOP_AFTER_EVENTS 早停判斷使用：只要 session 證明過在消費記憶，就永不早停
    （繼續供給）。這是本次早停功能唯一新增的檔案掃描成本，且早停中的 session 每個 prompt
    都要掃一次——串流逐行讀取（`open()` 逐行 iterate，不 `read_text()` 整檔載入）、命中
    即提前 return，memory_usage.jsonl 會隨時間持續成長，不應假設整檔能常駐記憶體一次讀完。
    讀不到（不存在／IO／單行壞）一律視為未曾讀取／未曾 applied（fail-open）——與
    `_offered_pairs_from_ledger` 同款式：新 session 本就不存在此檔，這是常態而非例外。
    """
    path = root / "runtime" / "ledger" / "memory_usage.jsonl"
    try:
        handle = path.open("rb")
    except OSError:
        return False
    try:
        for raw_line in handle:
            try:
                line = raw_line.decode("utf-8").strip()
            except UnicodeDecodeError:
                continue
            if not line:
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if ev.get("session_id") != session_id or ev.get("tool") != tool:
                continue
            if ev.get("source") == "read" or ev.get("kind") == "applied":
                return True
        return False
    except OSError:
        return False
    finally:
        handle.close()


def applied_command(root: Path, tool: str, session_id: str) -> str:
    """mark-applied 的完整可貼命令（session 歸因已填，尾端接 slice_id）。"""
    argv = hippo_invocation(root) + [
        "usage", "mark-applied", "--memory-root", str(root),
        "--session-id", session_id, "--tool", tool, "--slice-id",
    ]
    return " ".join(shlex.quote(arg) for arg in argv)


def _applied_hint(root: Path, tool: str, session_id: str) -> str:
    """applied 顯式訊號回報指引（契約 8）。"""
    cmd = applied_command(root, tool, session_id)
    return (
        f"> 若上列某條記憶實際影響了你的做法，回報 applied（--slice-id 值＝"
        f"該筆記 frontmatter 的 slice_id）：`{cmd} <slice_id>`"
    )


def claim_candidates(root: Path, hits: list[dict], flags, seen: set[str]
                     ) -> tuple[list[dict], dict[str, list[str]]]:
    """可 claim 的候選池（依注入順序）與同主題折疊對照表；claim＝前 SHORTLIST_K 則。

    同主題折疊（flag on 時）→ 去掉無 slice_id 者與本 session 已 offer（seen）者。
    prompt hook 與 `hippo shortlist freeze`（#158，seen＝空集合＝全新 session）共用這一條
    路徑，確保凍結樣本的「現況 top-3」就是 hook 實際會注入的那幾則。flag off 時 pool
    就是原始 hits，行為與折疊上線前逐位元組相同。
    """
    collapsed: dict[str, list[str]] = {}
    pool = hits
    if flags.collapse_same_topic:
        pool, collapsed = collapse_same_topic(hits, families=_families(root))
    eligible = [h for h in pool if h.get("slice_id") and h["slice_id"] not in seen]
    return eligible, collapsed


def _record_push_shadow(root: Path, tool: str, session_id: str, project: str, query: str,
                        hits: list[dict], claim: list[dict], block: str, hint: str,
                        injected: str, flags, show_cmd: str, started_at: float) -> None:
    """#158 push shadow：以現行管線已算好的產物記一筆收窄 shadow 事件。永不 raise。

    只讀 hits／claim／block／hint／injected，不修改任何一個——注入內容因此與 shadow
    關閉時逐位元相同。push_shadow.record 自身已 best-effort；這裡再包一層，確保即使
    record 以外的呼叫（組未 redact 的 header／rows 等）出錯也不會冒到 build_shortlist_and_record
    的外層 except（那會把已 commit 的注入吞成 ''）。
    """
    try:
        config = getattr(flags, "push_shadow", None)
        if config is None or not config.enabled:
            return

        header = shortlist_header(hint=flags.read_hint, show_command=show_cmd)
        rows = [shortlist_row(h) for h in claim]
        push_shadow.record(
            root, tool=tool, session_id=session_id, project=project, query=query,
            hits=hits, claim=claim, block=block, hint=hint, injected=injected,
            config=config, started_at=started_at, header=header, rows=rows,
            log=lambda msg: log_warn(root, tool, msg))
    except Exception as exc:
        try:
            log_warn(root, tool, f"push shadow failed (injection unaffected): {exc}")
        except Exception:
            pass


def _decision_ranked(root: Path, tool: str, session_id: str, project: str, prompt: str, hits: list[dict],
                     *, bypass_early_stop: bool) -> list[dict] | None:
    """以 decision model 重排候選；沒設定、用不了或失敗時回 None，呼叫端沿用原本的 hits。永不 raise。"""
    try:
        from paulsha_hippo import decision_model

        settings, _reason = decision_model.load()
        if settings is None:
            return None
        pairs, events = _scan_offered_ledger(root, tool, session_id)
        if (not bypass_early_stop and events >= OFFER_STOP_AFTER_EVENTS
                and not _session_has_engaged(root, tool, session_id)):
            return None  # 稍後就會早停，不必送出
        seen = {sid for sid, _path in pairs}
        # 與 fallback 共用同一批候選：模型只改順序，不增加推薦的範圍。
        eligible, _collapsed = claim_candidates(root, hits, load_flags(), seen)
        if len(eligible) <= SHORTLIST_K:
            return None  # 全部都會推薦，排序沒有意義
        order = decision_model.rank(root, tool=tool, session_id=session_id, project=project, prompt=prompt,
                                    candidates=eligible, settings=settings, keep=SHORTLIST_K)
        if order is None:
            return None
        by_order = set(order)
        by_id = {h.get("slice_id"): h for h in hits}
        # 其餘候選接在後面，臨界區內的折疊與去重才看得到完整的組別。
        return [by_id[sid] for sid in order] + [h for h in hits if h.get("slice_id") not in by_order]
    except Exception as exc:  # noqa: BLE001 - 排序是加值，不得讓短清單消失
        log_warn(root, tool, f"decision model unavailable: {type(exc).__name__}")
        return None


def build_shortlist_and_record(root: Path, tool: str, session_id: str,
                               cwd: str | None, prompt: str,
                               *, bypass_early_stop: bool = False,
                               record_push_shadow: bool = True,
                               _delivery: dict[str, Any] | None = None) -> str:
    """Resolve project, search by prompt, build shortlist, record offered. Returns '' if nothing.

    bypass_early_stop：跳過 OFFER_STOP_AFTER_EVENTS 早停判斷（其餘去重／redaction／
    publish 邏輯不變）。預設 False，供 UserPromptSubmit 自動 hook 使用（維持早停）；
    `hippo recall` CLI（顯式召回，使用者主動操作）改傳 True——早停是為了抑制「自動、
    session 沒在讀」的持續 offer 噪音，不應靜默擋掉使用者主動要求的一次召回。

    record_push_shadow：#158 push shadow 只量「未經請求的自動注入」。預設 True（兩條
    UserPromptSubmit hook 不帶參數即適用，舊版 hook 腳本搭新套件也不失效）；`hippo
    recall` 屬使用者主動拉取，傳 False。實際是否記錄仍由 `shortlist.push_shadow.enabled`
    （預設關閉）決定；shadow 永不改變本函式的回傳值。
    """
    try:
        started_at = push_shadow.clock()  # 只供 shadow 記 pipeline_ms；失敗不得影響注入
    except Exception:
        started_at = 0.0
    try:
        # tool 進入 offered-map 檔名；recall 的 --tool 為外部輸入——非法即整條
        # pipeline fail-closed（不注入、不記 offered），不讓歸因破損的 shortlist 流出。
        validate_tool(tool)
        if (not bypass_early_stop and session_id and session_id != "unknown"
                and delivery_suppressed(root, tool, session_id)):
            return ""
        if not prompt or prompt.lstrip().startswith("/"):
            return ""
        if not bypass_early_stop and (is_machine_prompt(prompt) or is_contentless_prompt(prompt)):
            return ""  # 只擋自動注入；顯式 recall 照常
        project = resolve_project(cwd=cwd, memory_root=str(root))
        if project in ("_unknown", ""):
            return ""
        query = to_fts_query(prompt)
        if not query:
            return ""
        try:
            hits = search_mod.search(root, query, project=project,
                                     limit=SHORTLIST_FETCH_K, include_decayed=False,
                                     shared=_delivery is None)
        except search_mod.SearchIndexError:
            return ""
        if not hits:
            return ""
        bm25_hits = hits
        # 網路呼叫放在 session 鎖外；回 None 時 hits 原封不動。
        hits = _decision_ranked(root, tool, session_id, project, prompt, hits,
                                bypass_early_stop=bypass_early_stop) or hits
        # tool 已於函式頂端驗證；建 offered-map 路徑（_offered_map_path 內含第二層
        # traversal 防護）並持 per-session flock，把「重讀 seen → claim hits → redact →
        # 原子發布（map commit + ledger append）」整段併入同一原子臨界區——兩個進程對同一
        # (tool, session_id) 併發時不會各讀空 seen 而重複 claim／重複曝光同一 slice。
        # search 屬只讀且不需序列化，留在鎖外。
        mpath = _offered_map_path(root, tool, session_id)
        with _session_lock(mpath):
            if (not bypass_early_stop and session_id and session_id != "unknown"
                    and _delivery_suppressed_locked(root, tool, session_id)):
                return ""
            # map 為 offered ledger 的衍生 cache：claim 去重前先以 ledger（單一真值）reconcile，
            # 補齊硬中止／前次 cache 寫入失敗殘留的「ledger 有、map 無」，使去重判定與 post-tool
            # 讀取端皆回到 ledger 可重建的真值（seen 亦已聯集 ledger，reconcile 另把真值落回 map）。
            # 回傳值為本 (tool, session_id) 的歷史 offer 事件筆數——與 reconcile 用的 pairs
            # 出自同一次 ledger 掃描，供下面的 OFFER_STOP_AFTER_EVENTS 早停判斷使用。
            offer_event_count = _reconcile_offered_map(root, tool, session_id, mpath)
            if (not bypass_early_stop
                    and offer_event_count >= OFFER_STOP_AFTER_EVENTS
                    and not _session_has_engaged(root, tool, session_id)):
                # 早停（實測依據見 OFFER_STOP_AFTER_EVENTS 常數）：session 已 offer 超過門檻次數
                # 且全程沒有任何讀取／applied 訊號——持續 offer 是純 context 污染。不建 shortlist、
                # 不記新 offered ledger 事件；早停狀態不落任何新檔，每次重算（無 schema migration、
                # 無 reconcile 負擔）。session 只要曾有讀取／applied，_session_has_engaged 恆真，
                # 永不早停（繼續供給）。bypass_early_stop=True（顯式 recall）永遠跳過此判斷。
                return ""
            seen = _load_offered_ids(root, tool, session_id)
            flags = load_flags()
            # fix 2a：同主題折疊在 claim 之前跑（被折疊者不進 claim → 不會被 offer／
            # claimed，只留在 collapsed 供稽核）；flag off 時 pool 就是原始 hits，
            # 行為與折疊上線前逐位元組相同。因為每輪的 hits 都重新含最新者，若最新
            # 者已 offer 過（進了 seen），舊者仍會被同一輪的折疊規則再次吃掉——不會
            # 因為「最新者已離開 claim」而讓舊者漏網重新曝光。
            eligible, collapsed = claim_candidates(root, hits, flags, seen)
            claim = eligible[:SHORTLIST_K]
            collapsed = {k: v for k, v in collapsed.items() if any(h["slice_id"] == k for h in claim)}
            if not claim:
                return ""
            if _delivery is not None:
                # The bounded path packs the exact wrapper wire before reserving. It must not
                # publish a success event until the caller's single fd write is complete.
                encoder = _delivery["encode"]
                limit = _delivery["wire_limit"]
                report = pack_bounded_shortlist(
                    root, tool, session_id, project, claim, flags=flags,
                    encode=encoder, wire_limit=limit)
                if not report.wire_bytes or not report.accepted_ids:
                    return ""
                accepted = set(report.accepted_ids)
                collapsed = {k: v for k, v in collapsed.items() if k in accepted}
                offered = [(str(h["slice_id"]), str(h["path"])) for h in claim
                           if h.get("slice_id") in accepted and h.get("path")]
                attempt_id = secrets.token_hex(16)
                timeout_s = float(os.environ["HIPPO_BOUNDED_DELIVERY_TIMEOUT_SECONDS"])
                state_path = _delivery_state_path(root, tool, session_id)
                state = {
                    "status": "pending", "attempt_id": attempt_id,
                    "tool": tool,
                    "session_sha256": hashlib.sha256(session_id.encode("utf-8")).hexdigest(),
                    "candidate_ids": [sid for sid, _ in offered],
                    "version": DELIVERY_VERSION,
                    "decision_time": datetime.now(timezone.utc).isoformat(),
                    "deadline": time.time() + timeout_s,
                    "offered": offered, "project": project,
                    "collapsed": collapsed,
                }
                try:
                    _delivery_phase_hook("before_reserve")
                    _write_delivery_state(state_path, state)
                except OSError as exc:
                    log_warn(root, tool, f"delivery reservation failed; no output: {exc}")
                    return ""
                _delivery.update(wire=report.wire_bytes, attempt_id=attempt_id,
                                 state_path=state_path, state=state)
                return ""
            for h in claim:
                h["summary"] = _summary(h.get("path", ""), str(h.get("title") or ""))
            show_cmd = " ".join(shlex.quote(a) for a in hippo_invocation(root) + [
                "show", "--memory-root", str(root), "--agent", "--tool", tool, "--session-id", session_id])
            block = _redact(root, tool, project, session_id,
                            format_shortlist(claim, hint=flags.read_hint, show_command=show_cmd))
            if not block:
                # fail-closed: redaction suppressed the shortlist -> inject nothing and do
                # NOT record offered (nothing was surfaced to the agent).
                return ""
            offered = [(h["slice_id"], h["path"]) for h in claim if h.get("path")]
            # applied-hint 於不可逆 commit point 之前算好：_applied_hint 只需 root/tool/
            # session_id、不依賴 _publish_offered 的回傳，故可在 commit 前算。它會呼叫
            # hippo_invocation() → Path.exists() stat hooks/.venv/bin/python；該 stat 遇
            # PermissionError(EACCES)／NFS ESTALE/EIO 等（皆不在 Path.exists() 內部吞掉的
            # errno {ENOENT,ENOTDIR,EBADF,ELOOP} 之列）會原樣往外拋。放在 publish 之前，
            # 一旦拋出時尚無任何產物發布 → 外層 fail-closed 回 '' 為乾淨失敗，相同輸入可重試
            # （slice 尚未進 seen）。若排在 _publish_offered（durable、不可逆）之後才算，該例外
            # 會被最外層 except 吞成 ''，但 offered.jsonl／map 已把 slice 記成 offered →
            # 後續呼叫 _load_offered_ids 永久去重、該 slice 再也不會出現在 shortlist（永久遺漏）。
            hint = _applied_hint(root, tool, session_id)
            # 發布：先 fsync offered ledger（單一真值＋commit point）後更新 map cache。ledger
            # append 失敗會 raise，由下方外層 fail-closed 回 ''——不出現「ledger 已記但 agent 收不到
            # shortlist」的膨脹；ledger 成功後的硬中止只落在「ledger 有、map 無」安全側，由 reconcile
            # 重建（見 _publish_offered）。commit point 之後僅剩兩個既有 str 的串接（不會拋）與
            # 永不 raise 的 #158 push shadow（_record_push_shadow），故
            # 不存在「offer 已 durable 落盤但回傳被吞成 ''」的永久遺漏窗口。
            _publish_offered(root, tool, session_id, project, mpath, offered, collapsed=collapsed)
        injected = block + "\n" + hint
        if record_push_shadow:
            # commit point 之後：shadow 僅唯讀既有產物、開關判斷也在其 try 內、永不 raise
            # （見 _record_push_shadow），維持「offer 已 durable 落盤就一定回傳注入」的不變量。
            # 鎖已釋放，不拉長臨界區。
            _record_push_shadow(root, tool, session_id, project, query, bm25_hits, claim, block,
                                hint, injected, flags, show_cmd, started_at)
        return injected
    except Exception as exc:
        log_warn(root, tool, f"shortlist failed: {exc}")
        return ""


def envelope_encoder_for_tool(tool: str) -> Callable[[str], bytes]:
    """依受支援的 prompt wrapper 回傳固定 JSON wire 編碼器。"""
    if tool == "claude-code":
        return encode_claude_envelope
    if tool == "copilot-cli":
        return encode_copilot_envelope
    raise ValueError(f"unsupported bounded-delivery tool: {tool!r}")


def bounded_delivery_capable() -> bool:
    """Require an explicit, versioned host declaration and enforced hard timeout."""
    return (
        os.environ.get("HIPPO_BOUNDED_DELIVERY_VERSION") == DELIVERY_VERSION
        and os.environ.get("HIPPO_BOUNDED_DELIVERY_HARD_TIMEOUT") == "1"
        and os.environ.get("HIPPO_BOUNDED_DELIVERY_NO_MIXED_WRITERS") == "1"
        and os.environ.get("HIPPO_BOUNDED_DELIVERY_FIFO") == "1"
        and os.environ.get("HIPPO_BOUNDED_DELIVERY_TIMEOUT_SECONDS", "").isdigit()
        and int(os.environ.get("HIPPO_BOUNDED_DELIVERY_TIMEOUT_SECONDS", "0")) > 0
    )


def emit_shortlist(root: Path, tool: str, session_id: str, cwd: str | None,
                   prompt: str, *, encode: Callable[[str], bytes], fd: int,
                   writer: Callable[[bytes], int] | None = None) -> DeliveryResult:
    """Opt-in one-write delivery. `emitted` means local fd accepted all bytes, never delivered."""
    validate_tool(tool)
    if not bounded_delivery_capable():
        return DeliveryResult("empty", reason="host capability declaration missing")
    if not session_id or session_id == "unknown":
        return DeliveryResult("empty", reason="valid session id required")
    data: dict[str, Any] = {}
    try:
        flags = load_flags()
        if not flags.bounded_delivery:
            return DeliveryResult("empty", reason="bounded delivery flag is off")
        if delivery_suppressed(root, tool, session_id):
            return DeliveryResult("empty", reason="session has pending or unknown attempt")
        from paulsha_hippo.retrieval import WIRE_MAX_BYTES, effective_wire_limit, fd_pipe_buf
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            return DeliveryResult("empty", reason="host fd is not a dedicated FIFO/pipe")
        wire_limit = effective_wire_limit(fd_pipe_buf(fd), hard_cap=WIRE_MAX_BYTES)
        if wire_limit <= 0:
            return DeliveryResult("empty", reason="invalid pipe atomic write limit")
        if fd == 1:
            import sys
            buffer = getattr(sys.stdout, "buffer", None)
            raw = getattr(buffer, "raw", buffer)
            fileno = getattr(raw, "fileno", None)
            if (buffer is None or getattr(buffer, "closed", True)
                    or not callable(fileno) or fileno() != fd):
                return DeliveryResult("empty", reason="stdout buffer ownership is not verifiable")
        data.update(encode=encode, wire_limit=wire_limit)
        build_shortlist_and_record(root, tool, session_id, cwd, prompt, _delivery=data)
        wire = data.get("wire")
        if not wire:
            return DeliveryResult("empty")
        if len(wire) > wire_limit:
            _release_delivery_reservation(root, tool, session_id, data)
            return DeliveryResult("empty", reason="wire exceeded validated atomic limit")
        _delivery_phase_hook("before_output")
        write = writer or (lambda chunk: os.write(fd, chunk))
        try:
            count = write(wire)
        except OSError as exc:
            if exc.errno in (errno.EPIPE, errno.EBADF, errno.EINVAL):
                _release_delivery_reservation(root, tool, session_id, data)
                return DeliveryResult("not_emitted", data["attempt_id"], str(exc))
            _set_delivery_unknown(root, tool, session_id, data, f"write outcome unknown: {exc}")
            return DeliveryResult("unknown", data["attempt_id"], str(exc))
        if count == 0:
            _release_delivery_reservation(root, tool, session_id, data)
            return DeliveryResult("not_emitted", data["attempt_id"], "zero-byte write")
        if count != len(wire):
            _set_delivery_unknown(root, tool, session_id, data, f"partial write: {count}/{len(wire)} bytes")
            return DeliveryResult("unknown", data["attempt_id"], "partial write")
        state = dict(data["state"])
        emitted_time = datetime.now(timezone.utc).isoformat()
        delivery = {"attempt_id": data["attempt_id"], "version": DELIVERY_VERSION,
                    "decision_time": state["decision_time"], "emitted_time": emitted_time,
                    }
        try:
            mpath = _offered_map_path(root, tool, session_id)
            with _session_lock(mpath):
                current = _read_delivery_state(data["state_path"])
                if (not current or current.get("attempt_id") != data["attempt_id"]
                        or current.get("status") != "pending"
                        or float(current.get("deadline", 0)) <= time.time()):
                    raise RuntimeError("reservation mismatch or hard deadline expired")
                _publish_offered(root, tool, session_id, state["project"], mpath,
                                 [tuple(item) for item in state["offered"]],
                                 collapsed=state.get("collapsed"), delivery=delivery)
                data["state_path"].unlink(missing_ok=True)
        except Exception as exc:
            _set_delivery_unknown(root, tool, session_id, data, f"write completed but local commit failed: {exc}")
            return DeliveryResult("unknown", data["attempt_id"], str(exc))
        return DeliveryResult("emitted", data["attempt_id"])
    except Exception as exc:
        if data.get("attempt_id"):
            _set_delivery_unknown(root, tool, session_id, data, f"post-reservation failure: {exc}")
            return DeliveryResult("unknown", data["attempt_id"], str(exc))
        return DeliveryResult("empty", reason=str(exc))


def _read_precedes_offer(root: Path, tool: str, session_id: str,
                         offered: list[tuple[str, str]], offer_time: str) -> bool:
    """Detect a read of one of this attempt's offered slices before ledger commit.

    Called from _append_offered_ledger while the per-session lock is held. `offer_time`
    is the timestamp that will be written to the offer event, and read events retain
    their original timestamps.
    """
    path = Path(root) / "runtime" / "ledger" / "memory_usage.jsonl"
    offered_ids = {sid for sid, _ in offered}
    offered_paths = {str(Path(locator)) for _, locator in offered}
    try:
        cutoff = datetime.fromisoformat(offer_time)
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                    if (event.get("tool") == tool and event.get("session_id") == session_id
                            and event.get("source") == "read"
                            and (event.get("sl_id") in offered_ids
                                 or str(Path(event.get("path", ""))) in offered_paths)):
                        read_ts = event.get("ts")
                        if read_ts and datetime.fromisoformat(str(read_ts)) < cutoff:
                            return True
                except (ValueError, TypeError):
                    continue
    except OSError:
        pass
    return False


def _set_delivery_unknown(root: Path, tool: str, session_id: str,
                          data: Mapping[str, Any], reason: str) -> None:
    path = data.get("state_path")
    state = data.get("state")
    if path and state:
        try:
            with _session_lock(_offered_map_path(root, tool, session_id)):
                current = _read_delivery_state(path)
                if (current and current.get("attempt_id") == data.get("attempt_id")
                        and current.get("status") == "pending"):
                    updated = dict(current)
                    updated.update(status="unknown", reason=reason, unknown_time=time.time())
                    _write_delivery_state(path, updated)
        except Exception:
            # Leave the durable pending reservation to become unknown at its deadline.
            pass


def _release_delivery_reservation(root: Path, tool: str, session_id: str,
                                  data: Mapping[str, Any]) -> None:
    path = data.get("state_path")
    if path:
        try:
            with _session_lock(_offered_map_path(root, tool, session_id)):
                current = _read_delivery_state(path)
                if current and current.get("attempt_id") == data.get("attempt_id") and current.get("status") == "pending":
                    path.unlink(missing_ok=True)
                    dirfd = os.open(path.parent, os.O_RDONLY)
                    try:
                        os.fsync(dirfd)
                    finally:
                        os.close(dirfd)
        except OSError:
            pass


def read_safe_source(root: Path, hit: Mapping[str, Any]) -> dict[str, Any]:
    """安全讀取單筆候選全文與 frontmatter：檢查識別、路徑不越界、政策狀態與完整性。"""
    sid = hit.get("slice_id")
    raw_path = hit.get("path")
    if not is_valid_slice_id(sid):
        return {"slice_id": sid, "path": raw_path, "pre_drop_reason": "missing_slice_id"}
    slice_id = str(sid)
    if not isinstance(raw_path, str) or not raw_path:
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "missing_locator"}

    knowledge_root = Path(root) / "knowledge"
    if not is_safe_locator(raw_path, allowed_root=knowledge_root):
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "path_out_of_bounds"}

    try:
        resolved_root = knowledge_root.resolve(strict=True)
        resolved_target = Path(raw_path).resolve(strict=True)
    except OSError:
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "path_out_of_bounds"}
    if not resolved_target.is_file() or not resolved_target.is_relative_to(resolved_root):
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "path_out_of_bounds"}

    try:
        raw_text = resolved_target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "source_unreadable"}

    fm, body = fio.read(raw_text)
    if not isinstance(fm, Mapping) or not fm:
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "invalid_frontmatter"}
    fm_sid = fm.get("slice_id")
    if not is_valid_slice_id(fm_sid):
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "missing_slice_id"}
    if str(fm_sid) != slice_id:
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "slice_id_mismatch"}
    if is_policy_rejected_meta(fm) or is_policy_rejected_meta(hit):
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "policy_rejected"}
    if fm.get("active") is False:
        return {"slice_id": slice_id, "path": raw_path, "pre_drop_reason": "inactive_slice"}

    title = str(fm.get("title") or fm.get("atom_title") or hit.get("title") or "").strip()
    return {
        "slice_id": slice_id,
        "path": raw_path,
        "allowed_root": str(knowledge_root),
        "title": title,
        "body": body,
        "summary": _first_informative_line(body, title),
        "conflict": bool(fm.get("conflict") is True or hit.get("conflict") is True),
        "policy_rejected": bool(hit.get("policy_rejected") is True),
        "classification": hit.get("classification") or fm.get("classification", ""),
        "classification_level": hit.get("classification_level") or fm.get("classification_level", ""),
        "policy_status": hit.get("policy_status") or fm.get("policy_status", ""),
    }


def _redact_strict(root: Path, tool: str, project: str, session_ref: str, text: str) -> str:
    """呼叫外部邊界遮蔽器；失敗時外拋，由 pack_shortlist 整包空回（fail-closed）。"""
    from paulsha_hippo import policy

    try:
        return policy.check_boundary(
            "external_to_raw",
            text,
            project_slug=project or "_unknown",
            session_ref=session_ref,
        ).text
    except Exception as exc:
        log_warn(root, tool, f"shortlist bounded redaction failed; suppressing pack: {exc}")
        raise


def pack_bounded_shortlist(
    root: Path,
    tool: str,
    session_id: str,
    project: str,
    claim: Sequence[Mapping[str, Any]],
    *,
    flags=None,
    presentation: str = "structured",
    encode: Callable[[str], bytes] | None = None,
    wire_limit: int = WIRE_MAX_BYTES,
) -> ShortlistPackReport:
    """離線／純組包入口：固定取前 SHORTLIST_K 候選（不補位），檢查安全來源並組出有界 wire。

    不寫 ledger、不更新 map、不輸出 stdout；專供離線驗證與後續送達管線共用。
    """
    active_flags = flags if flags is not None else load_flags()
    encoder = encode if encode is not None else envelope_encoder_for_tool(tool)
    pool = list(claim[:SHORTLIST_K])
    if not pool:
        return ShortlistPackReport(b"", (), {}, {}, "")
    show_cmd = " ".join(shlex.quote(a) for a in hippo_invocation(root) + [
        "show", "--memory-root", str(root), "--agent", "--tool", tool, "--session-id", session_id])
    header = shortlist_header(hint=active_flags.read_hint, show_command=show_cmd)
    hint = _applied_hint(root, tool, session_id)
    rows = [read_safe_source(root, h) for h in pool]
    return pack_shortlist_detailed(
        rows,
        header=header,
        hint=hint,
        redact=lambda s: _redact_strict(root, tool, project, session_id, s),
        encode=encoder,
        wire_limit=wire_limit,
        presentation=presentation,
        allowed_root=Path(root) / "knowledge",
    )
