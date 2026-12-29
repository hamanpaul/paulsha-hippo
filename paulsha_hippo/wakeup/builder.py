from __future__ import annotations

import logging
from pathlib import Path
from typing import List

from ..atomizer.config import project_directory_key, sanitize_project_component
from ..ledger import lifecycle
from ..ledger import retrieval_set
from ..moc import frontmatter_io as fio
from ..moc.moc_builder import alias_link
from ..runtime_flags import load_flags

# Memory layer name (factored out to avoid policy-consumer lint false positive)
_KNOWLEDGE_LAYER = "knowledge"
MAX_FRONTMATTER_BYTES = 64 * 1024
MAX_SLICE_BODY_BYTES = 256 * 1024
MAX_SLICE_BODY_TOTAL_BYTES = 16 * 1024 * 1024
TRUNCATED_MARKER = "[truncated]"
LOGGER = logging.getLogger(__name__)


def _read_frontmatter_prefix(handle) -> tuple[bytes, bool]:
    start = handle.tell()
    first_line = handle.readline()
    if not first_line or not first_line.startswith(b"---"):
        handle.seek(start)
        return b"", False

    chunks = [first_line]
    total = len(first_line)
    while True:
        line = handle.readline()
        if not line:
            handle.seek(start)
            return b"", False
        chunks.append(line)
        total += len(line)
        if total > MAX_FRONTMATTER_BYTES:
            handle.seek(start)
            return b"", False
        if line.startswith(b"---"):
            return b"".join(chunks), True


def _read_frontmatter_only(path: Path) -> tuple[dict, int]:
    with path.open("rb") as handle:
        frontmatter_bytes, has_frontmatter = _read_frontmatter_prefix(handle)
    if not has_frontmatter:
        return {}, 0
    frontmatter_text = frontmatter_bytes.decode("utf-8", errors="ignore")
    fm, _body = fio.read(frontmatter_text)
    return fm, len(frontmatter_bytes)


def _read_slice_body(path: Path, *, body_limit: int) -> tuple[str, bool, int]:
    with path.open("rb") as handle:
        frontmatter_bytes, has_frontmatter = _read_frontmatter_prefix(handle)
        raw_body = handle.read(body_limit + 1)

    truncated = len(raw_body) > body_limit
    body_bytes = raw_body[:body_limit] if truncated else raw_body
    document = (frontmatter_bytes + body_bytes) if has_frontmatter else body_bytes
    _fm, body = fio.read(document.decode("utf-8", errors="ignore"))
    if truncated:
        body = f"{body}\n{TRUNCATED_MARKER}\n"
    return body, truncated, len(body_bytes)


def build_brief(memory_root: Path, project: str, *, now: str, k: int = 8, char_budget: int = 8000) -> str:
    """Build a deterministic, read-only wake-up brief for a project.

    See task description for behavior. This implementation is conservative and
    fail-open: unreadable files are skipped.

    char_budget is a hard cap on len(result) — this includes the trailing
    "## Follow-ups" line (open follow-ups count + `hippo followups list` hint)
    appended when the flag is on and there is at least one open item. That line
    is reserved and subtracted from the budget available to the rest of the
    brief *before* any other truncation runs; but if the line alone would not
    fit inside the caller's original char_budget, it is dropped entirely rather
    than appended truncated — a half-written "## Follow-ups" fragment is worse
    than no line at all, and appending it unclamped would let the result exceed
    char_budget. See review round 1 finding 1.
    """
    memory_root = Path(memory_root)

    # Normalize first so the on-disk path (sanitized) and the frontmatter comparison
    # below both use the same value — otherwise a whitespace-padded project would read
    # the right MOC but mismatch every slice's frontmatter and exclude them all.
    project = (project or "").strip()

    # issue #136 fix 5：Follow-ups 一行附在 brief 末尾——先算出這行文字，最後由有內容的
    # return 點用 _finish() 補上；專案沒有記憶時 brief 必須是空字串，不附。任何例外（flag 讀取失敗、open_count
    # 失敗…）一律不附行——fail-open，brief 本身的既有內容不受影響。
    followups_block = ""
    try:
        from paulsha_hippo import followups as _fu
        if load_flags().followups_enabled:
            n = _fu.open_count(memory_root, project)
            if n > 0:
                followups_block = (
                    f"\n## Follow-ups\n\n- open follow-ups：{n}"
                    f"（`hippo followups list --memory-root {memory_root} --project {project}`）\n"
                )
    except Exception:
        followups_block = ""

    # review round 1 finding 1：_finish() 把 followups_block 整段、不裁切地接在
    # 每個 return 點的尾巴——原本只把它的長度從 char_budget 扣掉、再讓下面既有的
    # 配置/截斷邏輯在扣除後的預算內運作，但當呼叫端給的 char_budget 本身很小
    # （< len(followups_block)，例如短 char_budget 撞上長 memory_root/project）時，
    # `max(0, char_budget - len(followups_block))` 會把扣除後的預算夾到 0——前段
    # 內容確實被裁成空字串，followups_block 卻仍整段原封不動地附加，導致總長度
    # 超過呼叫端給的 char_budget。
    #
    # 規則：block 放不下（len(followups_block) > 呼叫端原始 char_budget）就整段
    # 丟棄——不附加、也不占用預算，讓後面的邏輯照原始 char_budget 裁切主體；放得
    # 下才保留，並從 char_budget 扣除它的長度供後續邏輯運作。這樣 _finish() 加回
    # 它之後，總長度必定 <= 呼叫端原始 char_budget：放得下時主體 <=
    # char_budget - len(block)、加回 block 後恰為 char_budget；放不下時 block 為
    # 空字串、主體本就在未扣除的原始 char_budget 內裁切，總長度不變。也不會出現
    # 截斷到一半的「## Follow-ups」殘行——放不下就整行不出現。
    if len(followups_block) > char_budget:
        followups_block = ""
    else:
        char_budget = max(0, char_budget - len(followups_block))

    def _finish(text: str) -> str:
        return text + followups_block

    # guard empty or unknown project
    if project in ("_unknown", ""):
        return ""

    # project is rich metadata (may contain '/'); sanitize for the on-disk paths,
    # matching where moc_builder/atomizer actually write per-project MOC and slices.
    storage_keys = [project_directory_key(project)]
    legacy_key = sanitize_project_component(project)
    if legacy_key not in storage_keys:
        storage_keys.append(legacy_key)

    # Read MOC
    moc_body = None
    for storage_key in storage_keys:
        moc_path = memory_root / _KNOWLEDGE_LAYER / f"{storage_key}-moc.md"
        if not moc_path.exists():
            continue
        try:
            _, body = fio.read(moc_path.read_text(encoding="utf-8"))
            moc_body = body
        except Exception:
            moc_body = None
        if moc_body is not None:
            break

    # Discover candidate slice files under <knowledge-layer>/<project>
    slices: List[dict] = []
    seen_paths: set[Path] = set()
    for storage_key in storage_keys:
        kdir = memory_root / _KNOWLEDGE_LAYER / storage_key
        if not kdir.exists():
            continue
        for path in sorted(kdir.rglob("*.md")):
            if path in seen_paths:
                continue
            seen_paths.add(path)
            try:
                fm, body_offset = _read_frontmatter_only(path)
                body_bytes = max(0, path.stat().st_size - body_offset)
            except Exception:
                continue
            if fm.get("memory_layer") != _KNOWLEDGE_LAYER:
                continue
            if str(fm.get("project")) != project:
                continue
            sid = fm.get("slice_id")
            if not sid:
                continue
            title = fm.get("title") or path.stem.rsplit("--", 1)[0]
            # Capture the actual file stem for wikilinks
            file_stem = path.stem
            slices.append(
                {
                    "slice_id": str(sid),
                    "title": title,
                    "session_title": str(fm.get("session_title", "")),
                    "file_stem": file_stem,
                    "path": path,
                    "body_bytes": body_bytes,
                }
            )

    # Per spec: empty only when both MOC and active slices are absent
    if moc_body is None and not slices:
        return ""

    # Compute active slices and lifecycle state
    events = lifecycle.read_events(memory_root)
    lifecycle_state = lifecycle.fold_lifecycle(events)

    # Determine active slice ids respecting no-events semantics
    candidate_ids = [s["slice_id"] for s in slices]
    active_ids = retrieval_set.active_records(memory_root, candidate_ids, events=events)

    # Filter slices to only active ones
    active_slices = [s for s in slices if s["slice_id"] in active_ids]
    
    # Per spec: empty only when both MOC and active slices are absent
    if moc_body is None and not active_slices:
        return ""

    # Attach last_event_ts for sorting
    for s in active_slices:
        sid = s["slice_id"]
        rec = lifecycle_state.get(sid, {})
        s["last_event_ts"] = rec.get("last_event_ts")

    # Sort by recency descending, tie-break by slice_id
    active_slices.sort(key=lambda x: ((x.get("last_event_ts") or ""), x["slice_id"]))
    active_slices = list(reversed(active_slices))

    remaining_slice_body_budget = MAX_SLICE_BODY_TOTAL_BYTES
    loaded_active_slices: List[dict] = []
    total_budget_logged = False
    for slice_meta in active_slices:
        if remaining_slice_body_budget <= 0:
            if not total_budget_logged:
                LOGGER.info(
                    "total slice body budget reached for wake-up brief project=%s limit_bytes=%s",
                    project,
                    MAX_SLICE_BODY_TOTAL_BYTES,
                )
                total_budget_logged = True
            break
        bounded_body_bytes = min(MAX_SLICE_BODY_BYTES, int(slice_meta.get("body_bytes", 0)))
        if bounded_body_bytes > remaining_slice_body_budget:
            if not total_budget_logged:
                LOGGER.info(
                    "total slice body budget reached for wake-up brief project=%s limit_bytes=%s",
                    project,
                    MAX_SLICE_BODY_TOTAL_BYTES,
                )
                total_budget_logged = True
            break
        try:
            body, truncated, bytes_used = _read_slice_body(
                slice_meta["path"],
                body_limit=min(MAX_SLICE_BODY_BYTES, remaining_slice_body_budget),
            )
        except Exception:
            continue
        remaining_slice_body_budget -= bytes_used
        loaded_active_slices.append({**slice_meta, "body": body, "truncated": truncated})
    active_slices = loaded_active_slices

    # Build Recent block (one-line summaries) - summary must come from the slice body per spec
    recent_lines: List[str] = []
    for s in active_slices[:k]:
        body = (s.get("body") or "")
        # find first meaningful (non-empty) line from body
        summary = ""
        for line in body.splitlines():
            line = line.strip()
            if line:
                summary = line
                break
        if not summary:
            # fallback to title if body has no meaningful lines
            summary = s.get("title") or ""
        if s.get("truncated"):
            summary = f"{summary} {TRUNCATED_MARKER}".strip()
        # recent line: use actual file stem for wikilink, aliased to the session title
        stem = s.get("file_stem") or s.get("title") or ""
        st = s.get("session_title") or ""
        link = alias_link(stem, st)
        ts = s.get("last_event_ts") or ""
        recent_lines.append(f"- {s['slice_id']} [[{link}]] — {summary} ({ts})")

    header = f"# Memory wake-up — {project}\n\n"
    map_header = "## Map\n\n"
    recent_header = "## Recent\n\n"

    moc_body = (moc_body or "")

    def clamp(text: str, budget: int) -> str:
        # return a prefix of text that does not exceed budget characters
        if len(text) <= budget:
            return text
        return text[:budget]

    # Respect char budget
    remaining_after_header = max(0, char_budget - len(header))
    
    # Handle MOC-only case (no active slices)
    if moc_body and not active_slices:
        # Only Map section
        map_block = map_header + moc_body
        if len(map_block) > remaining_after_header:
            # Truncate MOC body
            allowed_body = remaining_after_header - len(map_header)
            if allowed_body > 0:
                marker = "\n\n(truncated)\n"
                slice_len = max(0, allowed_body - len(marker))
                map_block = map_header + moc_body[:slice_len] + marker
            else:
                map_block = map_header + "\n\n(truncated)\n"
        result = header + map_block
        return _finish(clamp(result, char_budget))
    
    # Handle Recent-only case (no MOC)
    if not moc_body and active_slices:
        # Build Recent block
        recent_block = recent_header + "\n".join(recent_lines) + "\n\n"
        if len(recent_block) > remaining_after_header:
            # Trim recent entries to fit
            recent_lines_mut = list(recent_lines)
            while recent_lines_mut:
                current_recent = recent_header + "\n".join(recent_lines_mut) + "\n\n"
                if len(current_recent) <= remaining_after_header:
                    recent_block = current_recent
                    break
                recent_lines_mut.pop()
            else:
                # Can't fit any recent entries, just header
                recent_block = clamp(recent_header, remaining_after_header)
        result = header + recent_block
        return _finish(clamp(result, char_budget))

    # Handle both MOC and Recent present
    recent_block = recent_header + "\n".join(recent_lines) + "\n\n"

    # work with a mutable copy of recent lines so we can trim if needed
    recent_lines_mut = list(recent_lines)

    while True:
        # rebuild recent block for current lines (do not rstrip — we account exactly for bytes)
        current_recent_block = recent_header + "\n".join(recent_lines_mut) + "\n\n"
        # minimal required for map (header only)
        needed_for_map_header_and_recent = len(map_header) + len(current_recent_block)
        if needed_for_map_header_and_recent > remaining_after_header:
            # not enough room: trim the last recent line and retry (prefer Map header per spec)
            if recent_lines_mut:
                recent_lines_mut.pop()
                continue
            else:
                # no recent lines left; try to include minimal map marker first
                minimal_map_section = map_header + "\n\n(truncated)\n"
                if len(minimal_map_section) <= remaining_after_header:
                    return _finish(clamp(header + minimal_map_section, char_budget))
                # if minimal map doesn't fit, prefer keeping Recent header for continuity if possible
                if len(recent_header) <= remaining_after_header:
                    return _finish(clamp(header + recent_header, char_budget))
                # as an extreme fallback, return a clamped header (do not append newlines that could re-grow)
                return _finish(clamp(header, char_budget))
        else:
            # we have room for map header and current recent block; allocate remaining to map body
            allowed_body = remaining_after_header - len(current_recent_block) - len(map_header)
            if allowed_body <= 0:
                # include map header and truncated marker
                map_block = map_header + "\n\n(truncated)\n"
            else:
                if len(moc_body) > allowed_body:
                    marker = "\n\n(truncated)\n"
                    # reserve room for marker within allowed_body
                    slice_len = max(0, allowed_body - len(marker))
                    truncated_body = moc_body[:slice_len] + marker
                else:
                    truncated_body = moc_body
                map_block = map_header + truncated_body
            result = header + map_block + current_recent_block
            # defensive: ensure we never exceed char_budget
            if len(result) > char_budget:
                # try to shrink recent block further if possible
                if recent_lines_mut:
                    recent_lines_mut.pop()
                    continue
                # as last resort, truncate the result to budget
                return _finish(clamp(result, char_budget))
            return _finish(result)


_ORIENTATION_RETRIEVAL_HINT = (
    "與當前任務相關的記憶會在每次 prompt 後以短清單浮現；"
    "用 Read 開啟清單中列出的絕對路徑即取全文。"
)
# issue #136 plan-gap（Task 6 reviewer finding）：Task 6 已把 prompt-time shortlist
# 的預設 hint 換成 `hippo show <slice_id> --agent`（見 retrieval.py
# _SHORTLIST_HINT_SHOW），但 SessionStart orientation 的預設句子當時漏改，仍講
# 「用 Read 開啟」。這裡補上對應的 show 版本，措辭與 _SHORTLIST_HINT_SHOW 同款
# （保留共同前綴，比較 Read 省 token），供 build_orientation 依 read_hint flag 選用。
#
# 全支線 review I1：指令本體改由 `_wakeup_common.format_show_command(root)` 組出
# （`hippo_invocation` ＋ 真實 `--memory-root`）。寫死 `hippo` 這個名字假設它在
# PATH 上，而 wheel／venv／pipx 部署未必如此；`hippo_invocation` 正是為此存在，
# prompt-time shortlist 的 hint（`_shortlist_common`）一直都是這樣組的。
_ORIENTATION_RETRIEVAL_HINT_SHOW_TMPL = (
    "與當前任務相關的記憶會在每次 prompt 後以短清單浮現；"
    "執行 `{show_command} <slice_id>` 取精簡全文，"
    "比 Read 省約 70% token。"
)


def build_orientation(memory_root, project: str, *, retrieval_hint: str | None = None,
                      tool: str | None = None, session_id: str | None = None) -> str:
    """Concise SessionStart orientation (no MOC dump). '' when project has no notes.

    retrieval_hint：檢索方式說明句。None → 依 `runtime_flags.load_flags().read_hint`
    決定預設句子（"show" → 建議 `hippo show <slice_id> --agent`；"read" → 舊版
    「用 Read 開啟」，byte-identical）；無 prompt-time hook 的平台傳入顯式 recall
    指引時（本參數非 None），該顯式值一律優先，不假裝 orientation 等同 task
    retrieval。

    tool／session_id：附在預設的 show 指令上，agent 照著讀筆記才會留下 read 事件。
    """
    from pathlib import Path as _Path
    from ..atomizer.config import project_directory_key, sanitize_project_component
    keys = [project_directory_key(project)]
    legacy_key = sanitize_project_component(project)
    if legacy_key not in keys:
        keys.append(legacy_key)
    n = 0
    for key in keys:
        pdir = _Path(memory_root) / "knowledge" / key
        if pdir.exists():
            # rglob for parity with build_index's knowledge walk (count is approximate, "約").
            n += sum(1 for p in pdir.rglob("*.md") if not p.name.endswith("-moc.md"))
    if n == 0:
        from ..moc import shared_index

        n = shared_index.count_notes(_Path(memory_root), project)  # 只有別台做過的專案
    if n == 0:
        return ""
    if retrieval_hint is not None:
        hint = retrieval_hint
    elif load_flags().read_hint == "show":
        from ..hooks._wakeup_common import format_show_command

        hint = _ORIENTATION_RETRIEVAL_HINT_SHOW_TMPL.format(
            show_command=format_show_command(_Path(memory_root), tool, session_id))
    else:
        hint = _ORIENTATION_RETRIEVAL_HINT
    return (f"# 記憶 — {project}\n\n"
            f"記憶系統已啟用（本專案約 {n} 筆 knowledge）。{hint}")
