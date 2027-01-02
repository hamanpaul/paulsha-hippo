"""外部任務系統回報的筆記使用情形（議題 249）。只記錄，不影響檢索排序。"""
from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .task_memory_provider import _NOTE_ID_RE

USAGES = ("applied", "consulted_no_change", "not_relevant", "stale_or_wrong", "already_known", "not_read")
MAX_ITEMS = 500
MAX_JOB_CHARS = 256
_FIELDS = {"note_id", "job", "usage"}


def validate(items: Any) -> list[dict[str, Any]] | None:
    """核對後依筆記與 job 排序，順序不同的重送才會視為相同。格式不符時回傳 ``None``。"""
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        return None
    for item in items:
        if (
            not isinstance(item, dict) or set(item) != _FIELDS
            or not isinstance(item["note_id"], str) or not _NOTE_ID_RE.fullmatch(item["note_id"])
            or not isinstance(item["job"], str) or not 1 <= len(item["job"]) <= MAX_JOB_CHARS
            or item["usage"] is not None and item["usage"] not in USAGES
        ):
            return None
    keys = {(item["note_id"], item["job"]) for item in items}
    return sorted(items, key=lambda item: (item["note_id"], item["job"])) if len(keys) == len(items) else None


def record(root: Path, *, producer: str, project: str, task_id: str, closed_at: str, items: list[dict[str, Any]]) -> None:
    """一個任務一行，新的一行取代舊的。重送相同內容，或結案時間比已記錄的早，就不寫。"""
    line = {"producer": producer, "project": project, "task_id": task_id, "closed_at": closed_at, "notes": items}
    path, lock = _path(root), root / "runtime" / "locks" / "task-note-usage.lock"
    for directory in (path.parent, lock.parent):
        directory.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as held:
        # 讀取與寫入在同一把鎖內，同時送入的兩份才不會重複，也不會讓較舊的排在後面。
        fcntl.flock(held, fcntl.LOCK_EX)
        known = _latest(root).get((producer, project, task_id))
        if known is None and not items or known == line or known and _time(known) > _time(line):
            return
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
    for line in _latest(Path(root).expanduser()).values():
        for item in line["notes"]:
            row = counts.setdefault(item["note_id"], dict.fromkeys(("provided", *USAGES, "unreported"), 0))
            row["provided"] += 1
            row[item["usage"] or "unreported"] += 1
    return [{"note_id": note, **row} for note, row in sorted(counts.items(), key=lambda kv: (-kv[1]["provided"], kv[0]))]


def _path(root: Path) -> Path:
    return root / "runtime" / "ledger" / "task-note-usage.jsonl"


def _time(line: Mapping[str, Any]) -> datetime:
    return datetime.fromisoformat(line["closed_at"].replace("Z", "+00:00"))


def _latest(root: Path) -> dict[tuple[str, str, str], dict[str, Any]]:
    try:
        lines = _path(root).read_bytes().splitlines()
    except FileNotFoundError:
        return {}
    latest = {}
    for line in lines:
        try:
            row = json.loads(line)
            latest[(row["producer"], row["project"], row["task_id"])] = row
        except (ValueError, KeyError, TypeError):
            continue  # 寫到一半中斷的一行，可能斷在一個字的中間。任務重送時會補上
    return latest
