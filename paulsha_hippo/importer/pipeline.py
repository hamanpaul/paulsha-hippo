"""Idempotent Stage 2 memory ingestion pipeline."""

from __future__ import annotations

import fcntl
import json
import logging
import re
import shutil
import threading
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

from .adapters import claude, codex, copilot, grok, thala
from .adapters.base import AdapterResult, NormalizedSession
from . import _git
from . import registry
from . import title
from .classifier import classify_session
from .config import default_projects_path
from .frontmatter import render_markdown
from .project_resolver import normalize_remote, resolve_project
from .project_resolver import resolve_session_project, withhold_redacted
from .registry import load_union_projects_config
from .remote_backfill import root_registered_remote
from .sanitizer import SanitizationError, sanitize_session, text_sanitizer

_SCOPE_RANK = {"turn": 0, "subagent": 0, "pre_compact": 0, "session_end": 1, "watcher_final": 2}
_TERMINAL_STATUSES = {
    "written", "updated", "hash-duplicate", "stale-skip", "empty-skip", "self-skip", "trivial-skip",
}
_LEDGER_THREAD_LOCKS: dict[str, threading.Lock] = {}
_LEDGER_THREAD_LOCKS_GUARD = threading.Lock()

LOGGER = logging.getLogger("paulsha_hippo.importer")


class PipelineError(Exception):
    """Raised for ingestion errors that callers should present cleanly."""


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def content_hash(session: NormalizedSession, capture_scope: str) -> str:
    messages = session.get("assistant_messages")
    if not isinstance(messages, list):
        messages = [session.get("assistant_summary", "")] if session.get("assistant_summary") else []
    subset = {
        "tool": session.get("tool", ""),
        "session_id": session.get("session_id", ""),
        "parent_session_id": session.get("parent_session_id"),
        "capture_scope": capture_scope,
        "started_at": session.get("started_at"),
        "ended_at": session.get("ended_at"),
        "cwd": session.get("cwd"),
        "repo": session.get("repo"),
        "commit": session.get("commit"),
        "turn_count": session.get("turn_count", 0),
        "user_prompts": list(session.get("user_prompts") or []),
        "assistant_messages": list(messages),
        "touched_files": sorted(session.get("touched_files") or []),
        "referenced_artifacts": sorted(session.get("referenced_artifacts") or []),
    }
    return sha256(_canonical_json(subset).encode("utf-8")).hexdigest()


def completeness(session: NormalizedSession, capture_scope: str) -> tuple[int, int, int, int]:
    return (
        _SCOPE_RANK.get(capture_scope, 0),
        session["turn_count"],
        len(session["touched_files"]),
        len(session["user_prompts"]),
    )


def _capture_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _is_older_capture(
    *, incoming_at: str, incoming_scope: str, recorded: dict[str, Any]
) -> bool:
    incoming_time = _capture_timestamp(incoming_at)
    recorded_time = _capture_timestamp(recorded.get("captured_at"))
    if incoming_time is None or recorded_time is None:
        return False
    if incoming_time != recorded_time:
        return incoming_time < recorded_time
    return _SCOPE_RANK.get(incoming_scope, 0) < _SCOPE_RANK.get(
        str(recorded.get("capture_scope") or ""), 0
    )


# #7/#8 治理閘：自捕捉與空 session 短路（capture 端漏網時的第二層防護）。
_ATOMIZE_SKILL_SIGNATURES = (
    "name: atomize-knowledge-slice",
    "# Atomize Knowledge Slice",
    "把單一 session 的 fragments 蒸餾成可驗證的 knowledge slices",
)


def is_self_capture(session: NormalizedSession) -> bool:
    """#7 layer 2：user prompt 內容即 atomize skill 調用文本 → hippo 自蒸餾 session。"""
    for prompt in session.get("user_prompts", []):
        text = prompt if isinstance(prompt, str) else str(prompt)
        if any(sig in text for sig in _ATOMIZE_SKILL_SIGNATURES):
            return True
    return False


# title.apply 對空 session 的 summary 佔位符（即「無內容」訊號本身）。
_EMPTY_SUMMARY_PLACEHOLDERS = {"", "(無內容)"}


def is_empty_session(session: NormalizedSession) -> bool:
    """#8：無 user prompt、無 touched files、summary 空/佔位、turn 微量 → 無蒸餾價值。"""
    if session.get("user_prompts"):
        return False
    if session.get("touched_files"):
        return False
    if str(session.get("assistant_summary", "")).strip() not in _EMPTY_SUMMARY_PLACEHOLDERS:
        return False
    return int(session.get("turn_count", 0)) <= 1


# trivial-session 治理閘（is_empty_session 的鄰居，決策鏈序在其後）。
#
# 判準來源與門檻：tools/validate_trivial_gate.py，2026-07-30 對 memory root 下
# 23,909 個歷史 written session 回測（archive/queue 的 written queue payload，透過
# importer 自己的 _extract + sanitize_session 重建 NormalizedSession；ground truth
# 取 processing ledger 每 session 最終 state）。
#
# 發現：no-findings（23,368 個, 97.7% 的 written session）裡 99.8%（23,327 個）的
# user_prompts 內嵌 title.py 標題生成 prompt 模板（``_PROMPT``/``_ATOM_PROMPT``）本文
# ——這是與 #7 同類的遞迴自捕捉：title.apply() 呼叫外部 CLI 生成標題時，CLI 子行程
# 本身又觸發一次 SessionEnd hook，把「生成標題用的 prompt」錯當成新使用者 session
# 蒸餾進佇列。此簽章在可驗證資料上對 promoted（379 筆可驗證，扣掉已被既有
# self-skip/empty-skip 攔下的 2 筆後為風險池）與 parked（9 筆）的誤殺數皆為 0，
# no-findings 捕獲率 99.9%（23,327/23,358）。
#
# 探索但拒絕的候選：「turn_count<=1 + 無 touched_files + 短 prompt（<=100 字元）」這類
# 泛化結構門檻——同一份資料顯示會誤殺至少 18 個真實 promoted session（例：2 字元
# prompt 的 claude-code session 命中 484 字摘要；codex session user_prompts 為空（其
# transcript 常規缺失）但 assistant_summary 近 3000 字）。任何要涵蓋這些邊界案例的
# 門檻都必須放寬到幾乎攔不到雜訊，故不採用；只保留 title 生成 prompt 簽章這一條
# 高精準判準。保守原則：僅在明確命中簽章時才擋，其餘一律放行（寧漏勿殺）。


def _build_title_gen_signature(template: str, placeholder: str) -> str:
    """從 title.py 的 prompt 模板切出簽章固定字首，並 fail-fast 防止靜默失效。

    ``str.split`` 在 placeholder 消失時會回退成「整條模板當一段」，簽章就變成
    含字面 ``"{prompt}"``／``"{body}"`` 的完整模板——這種字串對「佔位符已被實際
    內容取代」的 rendered 文字（真實遞迴自捕捉的 user_prompts）永遠比不中，
    trivial-skip 從此形同虛設，卻不會有任何例外或測試失敗指出來。三個結構斷言
    把這種未來的模板改動變成 import 當下就炸的錯誤，而不是悄悄失去保護：
    (a) placeholder 確實存在（split 後必為兩段）、(b) 簽章長度 >= 20 字元（太短
    不足以當高精準簽章、容易誤命中無關文字）、(c) 簽章本身不含未解析的 ``"{"``
    （代表 placeholder 抓錯或模板裡還有其他佔位符夾在字首內）。
    """
    parts = template.split(placeholder, 1)
    if len(parts) != 2:
        raise ValueError(
            f"title-gen template no longer contains placeholder {placeholder!r}; "
            "trivial-session signature would silently stop matching rendered text"
        )
    prefix = parts[0]
    if len(prefix) < 20:
        raise ValueError(
            f"title-gen template prefix too short ({len(prefix)} chars) to be a safe signature"
        )
    if "{" in prefix:
        raise ValueError(
            "title-gen template prefix still contains an unresolved placeholder"
        )
    return prefix


_TITLE_GEN_SIGNATURES = (
    _build_title_gen_signature(title._PROMPT, "{prompt}"),
    _build_title_gen_signature(title._ATOM_PROMPT, "{body}"),
)


def is_trivial_session(session: NormalizedSession) -> bool:
    """user prompt 內容即 hippo 自身標題生成 prompt 模板 → 遞迴自捕捉雜訊（無蒸餾價值）。"""
    for prompt in session.get("user_prompts") or []:
        text = prompt if isinstance(prompt, str) else str(prompt)
        if any(sig in text for sig in _TITLE_GEN_SIGNATURES):
            return True
    return False


def _read_tool(queue_path: Path) -> str:
    try:
        with queue_path.open(encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError as exc:
        raise PipelineError(f"queue item not found: {queue_path}") from exc
    except json.JSONDecodeError as exc:
        raise PipelineError(f"queue item is not valid JSON: {queue_path}") from exc
    if not isinstance(payload, dict):
        raise PipelineError(f"queue item must contain a top-level JSON object: {queue_path}")
    tool = payload.get("tool") or payload.get("source_agent") or payload.get("agent")
    if isinstance(tool, str) and tool:
        return tool
    raise PipelineError(f"queue item is missing tool: {queue_path}")


def _extract(queue_path: Path) -> AdapterResult:
    tool = _read_tool(queue_path)
    normalized = tool.lower().replace("_", "-")
    if normalized in {"claude", "claude-code"}:
        return claude.extract(queue_path)
    if normalized == "codex":
        return codex.extract(queue_path)
    if normalized in {"copilot", "copilot-cli", "github-copilot-cli"}:
        return copilot.extract(queue_path)
    if normalized == "grok":
        return grok.extract(queue_path)
    if normalized == "thala":
        return thala.extract(queue_path)
    raise PipelineError(f"unsupported tool: {tool}")


def idempotency_key(session: NormalizedSession) -> str:
    logical_key = logical_session_key(session)
    capture_id = str(session.get("capture_id") or "")
    return f"{logical_key}:{capture_id}" if capture_id else logical_key


def logical_session_key(session: NormalizedSession) -> str:
    return f"{session['tool']}:{session['session_id']}"


def safe_key(key: str) -> str:
    return re.sub(r"[\\/]+", "__", key.replace(":", "__"))


_LOCK_SHARD_COUNT = 64
_SHARD_LOCK_NAME_RE = re.compile(r"^lock_shard_[0-3][0-9a-f]\.lock$")


def shard_lock_path(memory_root: Path, key: str) -> Path:
    """契約 4：importer per-key lock → 固定 64 個 hash shard。

    檔名 ``lock_shard_{h:02x}.lock``，``h = crc32(safe_key(key)) % 64``。
    取代 per-key 無界 lock 檔（#19）：碰撞只降低並行度，不影響互斥正確性。
    """
    h = zlib.crc32(safe_key(key).encode("utf-8")) % _LOCK_SHARD_COUNT
    return Path(memory_root) / "runtime" / "locks" / f"lock_shard_{h:02x}.lock"


def is_shard_lock_name(name: str) -> bool:
    """檔名是否為現行 shard lock（lock_shard_00.lock ～ lock_shard_3f.lock）。"""
    return bool(_SHARD_LOCK_NAME_RE.fullmatch(name))


def _date_parts(session: NormalizedSession) -> tuple[str, str, str]:
    captured_at = session.get("ended_at") or session.get("started_at")
    if isinstance(captured_at, str) and re.match(r"^\d{4}-\d{2}-\d{2}", captured_at):
        return captured_at, captured_at[:10], captured_at[:7]
    now = datetime.now(timezone.utc).isoformat()
    return now, now[:10], now[:7]


def _ledger_path(memory_root: Path) -> Path:
    return memory_root / "runtime" / "ledger" / "import.jsonl"


def _ledger_lock_path(memory_root: Path) -> Path:
    return memory_root / "runtime" / "locks" / "import-ledger.lock"


def _thread_lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve(strict=False))
    with _LEDGER_THREAD_LOCKS_GUARD:
        lock = _LEDGER_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LEDGER_THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def _locked_ledger(memory_root: Path):
    lock_path = _ledger_lock_path(memory_root)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    thread_lock = _thread_lock_for(lock_path)
    with thread_lock:
        with lock_path.open("a+", encoding="utf-8") as lock_handle:
            fcntl.flock(lock_handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_handle, fcntl.LOCK_UN)


def _load_recorded(memory_root: Path, key: str) -> dict[str, Any] | None:
    ledger = _ledger_path(memory_root)
    if not ledger.exists():
        return None
    recorded: dict[str, Any] | None = None
    with ledger.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("idempotency_key") != key:
                continue
            if entry.get("status") in {"written", "updated"}:
                recorded = entry
    return recorded


def _logical_key_from_entry(entry: dict[str, Any]) -> str:
    logical = entry.get("logical_session_key")
    if isinstance(logical, str) and logical:
        return logical
    key = str(entry.get("idempotency_key") or "")
    parts = key.split(":")
    return ":".join(parts[:2]) if len(parts) >= 2 else key


def _load_logical_records(memory_root: Path, logical_key: str) -> list[dict[str, Any]]:
    ledger = _ledger_path(memory_root)
    if not ledger.exists():
        return []
    records: list[dict[str, Any]] = []
    with ledger.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if _logical_key_from_entry(entry) != logical_key:
                continue
            if entry.get("status") in {"written", "updated"}:
                records.append(entry)
    return records


def _append_ledger(memory_root: Path, entry: dict[str, Any]) -> None:
    ledger = _ledger_path(memory_root)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _archive_path(memory_root: Path, month: str, key: str, status: str, incoming_hash: str) -> Path:
    archive_dir = memory_root / "archive" / "queue" / month
    stem = f"{safe_key(key)}--{safe_key(status)}--{incoming_hash[:12]}"
    candidate = archive_dir / f"{stem}.json"
    suffix = 2
    while candidate.exists():
        candidate = archive_dir / f"{stem}--{suffix}.json"
        suffix += 1
    return candidate


def _archive_queue(queue_path: Path, archive_path: Path) -> None:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    if queue_path.resolve() == archive_path.resolve():
        return
    shutil.copy2(str(queue_path), str(archive_path))


def _remove_queue(queue_path: Path) -> None:
    queue_path.unlink()


def _remove_stale_inbox(previous_inbox_path: str | None, current_inbox_path: Path) -> None:
    if not previous_inbox_path:
        return
    previous = Path(previous_inbox_path)
    if previous == current_inbox_path:
        return
    if previous.exists():
        previous.unlink()


def _decision_entry(
    *,
    status: str,
    key: str,
    logical_key: str,
    capture_id: str,
    queue_path: Path,
    inbox_path: Path,
    archive_path: Path,
    incoming_hash: str,
    incoming_completeness: tuple[int, int, int, int],
    captured_at: str,
    capture_scope: str,
    recorded: dict[str, Any] | None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "idempotency_key": key,
        "logical_session_key": logical_key,
        "capture_id": capture_id,
        "queue_path": str(queue_path),
        "inbox_path": str(inbox_path),
        "archive_path": str(archive_path),
        "content_hash": incoming_hash,
        "completeness": list(incoming_completeness),
        "captured_at": captured_at,
        "capture_scope": capture_scope,
    }
    if recorded is not None:
        entry["from_completeness"] = recorded.get("completeness")
        entry["to_completeness"] = list(incoming_completeness)
        entry["recorded_hash"] = recorded.get("content_hash")
        entry["incoming_hash"] = incoming_hash
        entry["previous_inbox_path"] = recorded.get("inbox_path")
    return entry


def _persisted_session(session: NormalizedSession, *, raw_payload_pointer: str) -> NormalizedSession:
    persisted: NormalizedSession = dict(session)
    persisted["raw_payload_pointer"] = raw_payload_pointer
    return persisted


def _record_registry_discovery(memory_root: Path, discovery: dict[str, Any] | None) -> None:
    """Opt-in（project_registry.auto_write）時把已解析的 project mapping 寫回 registry（#14）。

    Fail-open：registry 寫入失敗不得影響 ingest 主流程，僅記 warning。
    slug 為 _unknown 或 roots+remotes 全空（非 repo、無 remote 的雜訊 session）不寫。
    """
    if not discovery:
        return
    slug = discovery.get("slug")
    roots = [item for item in discovery.get("roots", []) if item]
    remotes = [item for item in discovery.get("remotes", []) if item]
    if not slug or slug == "_unknown":
        return
    if not roots and not remotes:
        return
    if not registry.auto_write_enabled():
        return
    try:
        registry.record_discovery(
            slug=slug,
            roots=roots,
            remotes=remotes,
            registry_path=registry.default_registry_path(memory_root),
        )
    except (OSError, ValueError) as exc:
        LOGGER.warning("project registry auto-write failed (fail-open): %s", exc)


def _discovery_candidate(
    *,
    slug: str,
    main_root: str | None,
    remotes: tuple[str, ...],
    memory_root: Path,
    probed_remote: str = "",
) -> dict[str, Any] | None:
    """Discovery 寫入 gate（#14）：僅當 slug 由 remote 正規化派生時才產生 registry 候選。

    dir-name / basename fallback slug 一律 skip（記 debug log）——寫入 gate 一刀切掉
    整個污染家族：
    - 無 remote 錨定（remoteless repo / linked worktree / 非 repo 目錄）：slug 必為
      fallback 派生，寫入後經 union-read 反饋污染解析（如「worktree 目錄名 slug ↦
      主 repo root」的自我矛盾 mapping 翻轉主 repo 歸屬）。
    - 有 remote 但 slug 非由該 remote 派生（cwd 已刪的 ephemeral worktree、git 逾時
      → basename fallback）：垃圾 slug 掛真 remote，真 repo 下個 session 經 remote
      match 解析成垃圾 slug（自我強化污染）。
    remote 派生判準：slug 等於某 anchor remote 的正規形（無 config 匹配時
    resolve_project 的 raw remote slug），或等於 config/registry 以該 remote
    重解析（remote-only，不帶 cwd）出的 slug。判準逐 remote 套用：只有個別
    通過驗證的 remote 才寫入輸出 remotes——payload 夾帶不相干 remote_url 而
    slug 實由現場探測 remote 派生時，不相干 remote 不得搭便車落盤（否則真
    remote 恰為該值的無關 repo 會經 union-read remote match 被誤判成本 slug，
    自我強化污染的另一變體）。

    root 登記派生（#117）：slug 由「恰等於主 repo root 的 registered root」派生時，
    以現場 git 探測的 `probed_remote`（不含 payload remote）補進該 slug——否則只登記
    roots 的既有 project 永遠補不到 remotes，`<repo>-worktrees/<branch>` 只能落 raw
    remote 另開 bucket。祖先目錄 root、多 slug 共登同 root、remote 已被其他 slug
    認領者一律不補（判準見 importer/remote_backfill.py）。
    """
    anchor_remotes = tuple(sorted({value for value in remotes if value}))
    if not slug or slug == "_unknown" or not anchor_remotes:
        LOGGER.debug(
            "project registry discovery skipped（無 remote 錨定，fallback slug 不落盤）: slug=%s",
            slug,
        )
        return None
    validated_remotes = tuple(
        remote
        for remote in anchor_remotes
        if slug == remote or slug == resolve_project(remote_url=remote, memory_root=str(memory_root))
    )
    if not validated_remotes and main_root and probed_remote:
        root_remote = root_registered_remote(
            slug=slug,
            main_root=main_root,
            probed_remote=probed_remote,
            projects=load_union_projects_config(
                default_projects_path(memory_root), registry.default_registry_path(memory_root)
            ),
        )
        if root_remote:
            validated_remotes = (root_remote,)
    if not validated_remotes:
        LOGGER.debug(
            "project registry discovery skipped（slug 非 remote 派生，不落盤）: slug=%s remotes=%s",
            slug,
            anchor_remotes,
        )
        return None
    return {
        "slug": slug,
        "roots": [main_root] if main_root else [],
        "remotes": list(validated_remotes),
    }


def _preview_queue_item_unlocked(queue_item: str | Path, *, memory_root: str | Path) -> dict[str, Any]:
    queue_path = Path(queue_item)
    root = Path(memory_root)
    result = _extract(queue_path)
    try:
        sanitize = text_sanitizer(result.session)
        session = sanitize_session(dict(result.session), sanitize)
        session = title.apply(session, memory_root=root, sanitize=sanitize)
    except SanitizationError as exc:
        raise PipelineError(str(exc)) from exc
    remote_url = result.raw_payload.get("remote_url") or result.raw_payload.get("remote") or result.session.get("repo")
    if not isinstance(remote_url, str):
        remote_url = None
    key = idempotency_key(session)
    logical_key = logical_session_key(session)
    incoming_hash = content_hash(session, result.capture_scope)
    incoming_completeness = completeness(session, result.capture_scope)
    captured_at, day, month = _date_parts(session)

    # #7/#8/trivial-session 短路：不寫 inbox、不入蒸餾佇列，僅 archive+ledger+移除 queue。
    skip_status = None
    if is_self_capture(session):
        skip_status = "self-skip"
    elif is_empty_session(session):
        skip_status = "empty-skip"
    elif is_trivial_session(session):
        skip_status = "trivial-skip"
    if skip_status is not None:
        archive_path = _archive_path(root, month, key, skip_status, incoming_hash)
        decision = _decision_entry(
            status=skip_status,
            key=key,
            logical_key=logical_key,
            capture_id=str(session.get("capture_id") or ""),
            queue_path=queue_path,
            inbox_path=root / "inbox" / "_skipped" / f"{safe_key(session['session_id'])}.md",
            archive_path=archive_path,
            incoming_hash=incoming_hash,
            incoming_completeness=incoming_completeness,
            captured_at=captured_at,
            capture_scope=result.capture_scope,
            recorded=(_load_logical_records(root, logical_key) or [None])[-1],
        )
        if skip_status == "empty-skip":
            # 沒有內容但仍是使用者開啟了專案；janitor 以此推算筆記到期日。自捕捉則不是。
            decision["project"] = resolve_session_project(
                result.session, session, remote_url=remote_url, memory_root=str(root), sanitize=sanitize)
        decision["skip_reason"] = skip_status
        decision["rendered"] = ""
        return decision
    bucket = classify_session(session)
    project = resolve_session_project(
        result.session,
        session,
        remote_url=remote_url,
        memory_root=str(root),
        sanitize=sanitize,
    )
    inbox_path = root / "inbox" / bucket / session["tool"] / day / f"{safe_key(session['session_id'])}.md"
    exact_recorded = _load_recorded(root, key)
    logical_records = _load_logical_records(root, logical_key)
    recorded = exact_recorded or (logical_records[-1] if logical_records else None)
    route_changed = recorded is not None and (
        recorded.get("inbox_path") != str(inbox_path) or recorded.get("project") != project
    )
    semantic_duplicate = next(
        (entry for entry in reversed(logical_records) if entry.get("content_hash") == incoming_hash),
        None,
    )
    if recorded is None:
        status = "written"
    elif _is_older_capture(
        incoming_at=captured_at,
        incoming_scope=result.capture_scope,
        recorded=recorded,
    ):
        status = "stale-skip"
    elif route_changed:
        status = "updated"
    elif semantic_duplicate is not None:
        status = "hash-duplicate"
    else:
        status = "updated"
    archive_path = _archive_path(root, month, key, status, incoming_hash)
    rendered_session = _persisted_session(session, raw_payload_pointer=str(archive_path))
    discovered_toplevel = _git.git_toplevel(session.get("cwd"))
    discovered_remote = normalize_remote(_git.git_remote(discovered_toplevel))
    provenance_repo = withhold_redacted(discovered_remote or "_unknown", sanitize)
    main_root = _git.git_main_toplevel(discovered_toplevel)
    payload_commit = session.get("commit")
    if payload_commit:
        provenance_commit, commit_source = str(payload_commit), "hook"
    else:
        discovered_head = _git.git_head(discovered_toplevel)
        provenance_commit = discovered_head or None
        commit_source = "import-discovery" if discovered_head else None
    # 持久化面只信顯式 remote 鍵（remote_url / remote）：remote_url 的 fallback 鏈含
    # session['repo']（toplevel 路徑形輸入，僅供 resolve_project 比對 match-only），
    # normalize_remote 會把路徑變造成假 remote（work/...、github.com/a/b），不得寫入 registry（#14）。
    explicit_remote = result.raw_payload.get("remote_url") or result.raw_payload.get("remote")
    payload_remote = normalize_remote(explicit_remote) if isinstance(explicit_remote, str) else ""
    # discovery 的 slug 必須與 roots 同源（#14）：roots 記歸併後的主 repo root，但
    # project 是以 session cwd（可能是 linked worktree）解析。remoteless worktree 會
    # 落到 worktree 目錄名 fallback，寫入「worktree 名 slug ↦ 主 repo root」的自我
    # 矛盾 mapping，union-read 後反饋汙染主 repo 本體 session 的歸屬。linked worktree
    # 情境一律改以 main_root 重新推導 slug——依構造保證該 root 的未來解析結果就是
    # 此 slug；有 remote 時 worktree 與主 checkout 共用 remote，推導結果不變。
    discovery_slug = project
    if main_root and discovered_toplevel and Path(main_root) != Path(discovered_toplevel):
        discovery_slug = resolve_project(
            cwd=main_root,
            git_toplevel=main_root,
            remote_url=remote_url,
            memory_root=str(root),
        )
    discovery_slug = withhold_redacted(discovery_slug, sanitize)
    decision = _decision_entry(
        status=status,
        key=key,
        logical_key=logical_key,
        capture_id=str(session.get("capture_id") or ""),
        queue_path=queue_path,
        inbox_path=inbox_path,
        archive_path=archive_path,
        incoming_hash=incoming_hash,
        incoming_completeness=incoming_completeness,
        captured_at=captured_at,
        capture_scope=result.capture_scope,
        recorded=recorded,
    )
    decision["classifier_bucket"] = bucket
    decision["project"] = project
    decision["discovery"] = _discovery_candidate(
        slug=discovery_slug,
        main_root=main_root,
        remotes=(payload_remote, discovered_remote),
        memory_root=root,
        probed_remote=discovered_remote,
    )
    decision["rendered"] = render_markdown(
        rendered_session,
        project=project,
        classifier_bucket=bucket,
        captured_at=captured_at,
        provenance_repo=provenance_repo,
        provenance_commit=provenance_commit,
        provenance_commit_source=commit_source,
    )
    return decision


def preview_queue_item(queue_item: str | Path, *, memory_root: str | Path) -> dict[str, Any]:
    root = Path(memory_root)
    with _locked_ledger(root):
        return _preview_queue_item_unlocked(queue_item, memory_root=root)


def ingest_queue_item(queue_item: str | Path, *, memory_root: str | Path, dry_run: bool = False) -> dict[str, Any]:
    queue_path = Path(queue_item)
    root = Path(memory_root)
    decision = preview_queue_item(queue_path, memory_root=root)
    rendered = decision.pop("rendered")
    if dry_run:
        decision["dry_run"] = True
        decision["rendered"] = rendered
        return decision

    lock_path = shard_lock_path(root, decision["logical_session_key"])
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX)
            with _locked_ledger(root):
                decision = _preview_queue_item_unlocked(queue_path, memory_root=root)
                rendered = decision.pop("rendered")
                discovery = decision.pop("discovery", None)
                inbox_path = Path(decision["inbox_path"])
                archive_path = Path(decision["archive_path"])
                if decision["status"] in {"written", "updated"}:
                    _archive_queue(queue_path, archive_path)
                    _atomic_write(inbox_path, rendered)
                    _remove_stale_inbox(decision.get("previous_inbox_path"), inbox_path)
                    _append_ledger(root, decision)
                    _remove_queue(queue_path)
                elif decision["status"] in _TERMINAL_STATUSES:
                    _archive_queue(queue_path, archive_path)
                    _append_ledger(root, decision)
                    _remove_queue(queue_path)
            _record_registry_discovery(root, discovery)
            if discovery is not None:
                decision["discovery"] = discovery
            return decision
        finally:
            fcntl.flock(lock_handle, fcntl.LOCK_UN)
