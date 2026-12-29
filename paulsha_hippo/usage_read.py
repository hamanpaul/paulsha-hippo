"""read 事件的唯一寫入器：PostToolUse hooks 與 ``hippo show`` 共用同一 schema。

`ledger/usage.py` 的 reader 因此對「用工具讀檔」與「用 show 取精簡視圖」一視同仁，
省下的 Read 不會讓看過率失真。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from paulsha_hippo.hooks._wakeup_common import offered_map_path


def _offered_map(root: Path, tool: str, session_id: str, key: str) -> dict:
    """per-session offered map 的 ``by_id``／``by_path``；查不到或壞檔一律 {}（寧缺勿誤標）。"""
    try:
        value = json.loads(
            offered_map_path(root, tool, session_id).read_text(encoding="utf-8")).get(key, {})
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _append(root: Path, *, tool: str, session_id: str, sl_id: str, path: Path,
            project: str, offered: bool) -> dict:
    ev = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": session_id,
        "tool": tool,
        "project": project,
        "sl_id": sl_id,
        "path": str(path),
        "source": "read",
        "offered": offered,
    }
    led = root / "runtime" / "ledger"
    led.mkdir(parents=True, exist_ok=True)
    with (led / "memory_usage.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return ev


def append_read_event(
    root: Path, *, tool: str, session_id: str, sl_id: str, path: Path, project: str
) -> dict:
    """``hippo show``：以 slice_id 歸因。"""
    offered = sl_id in _offered_map(root, tool, session_id, "by_id")
    return _append(root, tool=tool, session_id=session_id, sl_id=sl_id, path=path,
                   project=project, offered=offered)


def _field(text: str, name: str) -> str:
    found = re.search(rf"^{name}:\s*(\S+)", text, re.MULTILINE)
    return found.group(1).strip().strip("'\"") if found else ""


def record_file_read(root: Path, tool: str, session_id: str, file_path: object) -> None:
    """PostToolUse：讀的是 knowledge 底下或別台共用的筆記檔才記；目錄與其他路徑略過。"""
    from paulsha_hippo import policy, shared_knowledge  # memory-consumer: boundary-aware

    if not file_path:
        return
    path = Path(str(file_path)).resolve()
    if not path.is_file():
        return
    if (root / "knowledge").resolve() not in path.parents and not shared_knowledge.root_of(root, path):
        return
    # offered map 的鍵是 shortlist 當時給出的字面路徑；memory root 若是 symlink，
    # resolve 後會不同，故三種寫法都比對，避免把真正 offer 過的讀取記成 offered=False。
    by_path = _offered_map(root, tool, session_id, "by_path")
    candidates = (str(file_path), str(Path(str(file_path))), str(path))
    offered_id = next((by_path[c] for c in candidates if c in by_path), "")
    try:
        head = path.read_text(encoding="utf-8", errors="ignore")[:2000]
    except Exception:
        head = ""
    project = _field(head, "project")
    try:
        # best-effort：內容上游已蒸餾過，檢查失敗也不該丟掉歸因。
        head = policy.check_boundary(
            "external_to_raw", head, project_slug=project or "_unknown", session_ref=session_id,
        ).text
    except Exception:
        pass
    _append(root, tool=tool, session_id=session_id, sl_id=offered_id or _field(head, "slice_id"),
            path=path, project=project or _field(head, "project"), offered=bool(offered_id))
