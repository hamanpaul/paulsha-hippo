"""跨電腦共用筆記（議題 222）。

每台電腦把可推薦的筆記單向複製到 ``<shared_knowledge>/<本機主機名>/<slice_id>.md``，只讀其他
子資料夾。預設不設定，行為與沒有這個功能時相同。設計見
``docs/superpowers/specs/2026-12-29-shared-knowledge-design.md``。
"""
from __future__ import annotations

import re
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

from . import paths
from .moc import search
from .runtime_flags import load_flags

# 蒸餾產生的 id 格式。`retrieval.is_valid_slice_id` 較寬（接受 README），不能用來決定刪哪些檔。
_NOTE_ID = re.compile(r"sl-[0-9a-f]{16}")


def host_name() -> str:
    return socket.gethostname()


def _overlap(a: Path, b: Path) -> bool:
    return a.is_relative_to(b) or b.is_relative_to(a)


def locate(memory_root: Path) -> tuple[Path | None, str]:
    """回傳（解析後的共用資料夾, 警告）；沒有啟用時前者為 None。

    只認設定檔指定（或預設）的那個 ``memory_root``：對複本或測試用的記憶庫執行 dream 時，
    不能依複本的內容增刪正式的共用筆記。
    """
    value = load_flags().shared_knowledge
    memory = Path(memory_root).resolve()
    if not value or memory != paths.configured_memory_root().resolve():
        return None, ""
    host = host_name()
    if host in ("", ".", "..") or "/" in host:
        return None, "shared_knowledge disabled: host name is not usable as a folder name"
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        return None, "shared_knowledge disabled: folder does not exist"
    # 子資料夾也要解析：它若是指向 knowledge 的 symlink，清理副本時會刪到原本的筆記。
    for private in (memory, (memory / "knowledge").resolve()):
        if _overlap(root, private) or _overlap((root / host).resolve(), private):
            return None, "shared_knowledge disabled: folder overlaps the memory root"
    return root, ""


def shared_root(memory_root: Path) -> Path | None:
    return locate(memory_root)[0]


def export_notes(memory_root: Path, root: Path) -> dict[str, int]:
    """把本機索引中可推薦的筆記同步到自己的子資料夾；別台的子資料夾一律不碰。"""
    own = root / host_name()
    own.mkdir(exist_ok=True)
    with closing(sqlite3.connect(search.index_path(memory_root))) as conn:
        rows = conn.execute("SELECT slice_id, path FROM slice_meta WHERE active = 1").fetchall()
    wanted = {f"{sid}.md": Path(path) for sid, path in rows if _NOTE_ID.fullmatch(sid)}
    written = removed = 0
    for name, source in wanted.items():
        data, target = source.read_bytes(), own / name
        if target.is_file() and target.read_bytes() == data:
            continue
        # 點開頭的暫存檔不會被同步出去。不逐檔 fsync：副本可重建，下一輪會比對內容補正。
        tmp = own / f".{name}.tmp"
        tmp.write_bytes(data)
        tmp.replace(target)
        written += 1
    for path in own.glob("*.md"):
        # 只清自己產生的檔名；使用者放在這裡的其他檔案不動。
        if path.name not in wanted and _NOTE_ID.fullmatch(path.stem):
            path.unlink()
            removed += 1
    return {"exported": len(wanted), "written": written, "removed": removed}
