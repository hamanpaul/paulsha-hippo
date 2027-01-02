"""外部任務系統回報的筆記使用情形（議題 249）。只記錄，不影響檢索排序。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

USAGES = ("applied", "consulted_no_change", "not_relevant", "stale_or_wrong", "already_known", "not_read")
MAX_ITEMS = 500
MAX_ID_CHARS = 256  # 和 provide 送出的筆記識別碼相同
_FIELDS = {"note_id", "job", "usage"}


def validate(items: Any) -> list[dict[str, Any]] | None:
    """核對後依筆記與 job 排序，順序不同的重送才會視為相同。格式不符時回傳 ``None``。"""
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        return None
    for item in items:
        if (
            not isinstance(item, dict) or set(item) != _FIELDS
            or any(not isinstance(item[key], str) or not 1 <= len(item[key]) <= MAX_ID_CHARS for key in ("note_id", "job"))
            or item["usage"] is not None and item["usage"] not in USAGES
        ):
            return None
    keys = {(item["note_id"], item["job"]) for item in items}
    return sorted(items, key=lambda item: (item["note_id"], item["job"])) if len(keys) == len(items) else None


def record(root: Path, *, producer: str, project: str, task_id: str, closed_at: str, items: list[dict[str, Any]]) -> None:
    """一個任務一行。和最後一次相同就不寫，不同時新的一行取代舊的。"""
    key = (producer, project, task_id)
    if _latest(root).get(key, []) == items:
        return
    line = {"producer": producer, "project": project, "task_id": task_id, "closed_at": closed_at, "notes": items}
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab+") as handle:
        # 上次寫到一半中斷時先換行，這一行才不會接在後面一起失效。
        if handle.tell() and (handle.seek(-1, os.SEEK_END), handle.read(1))[1] != b"\n":
            handle.write(b"\n")
        handle.write(json.dumps(line, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n")
        handle.flush()
        os.fsync(handle.fileno())


def summary(root: str | Path) -> list[dict[str, Any]]:
    """每則筆記附給 job 的次數與各種使用情形的次數，附上次數多的在前。"""
    counts: dict[str, dict[str, int]] = {}
    for items in _latest(Path(root).expanduser()).values():
        for item in items:
            row = counts.setdefault(item["note_id"], dict.fromkeys(("provided", *USAGES, "unreported"), 0))
            row["provided"] += 1
            row[item["usage"] or "unreported"] += 1
    return [{"note_id": note, **row} for note, row in sorted(counts.items(), key=lambda kv: (-kv[1]["provided"], kv[0]))]


def _path(root: Path) -> Path:
    return root / "runtime" / "ledger" / "task-note-usage.jsonl"


def _latest(root: Path) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    try:
        lines = _path(root).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    latest = {}
    for line in lines:
        try:
            row: Mapping[str, Any] = json.loads(line)
            latest[(row["producer"], row["project"], row["task_id"])] = row["notes"]
        except (ValueError, KeyError, TypeError):
            continue  # 寫到一半中斷的一行，任務重送時會補上
    return latest
