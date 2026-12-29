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
from typing import Iterator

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


def index_path(memory_root: Path) -> Path:
    return Path(memory_root) / "runtime" / "indexes" / "shared.db"


def repo_key(project: str) -> str:
    """各台對同一個 repo 的命名不同（完整 remote 或簡稱），一律取最後一段、不分大小寫。"""
    return project.rstrip("/").rsplit("/", 1)[-1].casefold()


def _other_notes(root: Path) -> Iterator[Path]:
    for folder in sorted(root.iterdir()):
        if folder.name != host_name() and folder.is_dir() and not folder.is_symlink():
            yield from (p for p in sorted(folder.glob("*.md")) if _NOTE_ID.fullmatch(p.stem))


def _shared_row(path: Path) -> tuple | None:
    """（id, 專案, 標題, 標籤, 內文, 時間, 關聯權重, 路徑）；檔案不合格時回 None。

    能不能推薦由原本那台決定：資料夾裡有的就是可推薦的，這裡只檢查格式。
    """
    if path.is_symlink():
        return None
    try:
        fm, body = search.load_note(path)
    except Exception:  # noqa: BLE001 - 同步到一半或別台寫壞的檔案不得影響其他筆記
        return None
    tags = search._tags_fts_text(fm.get("tags")) if fm else None
    project = repo_key(str(fm.get("project") or "")) if fm else ""
    if tags is None or not project or fm.get("slice_id") != path.stem:
        return None
    related = fm.get("related")
    return (path.stem, project, str(fm.get("title", "")), tags, body, str(fm.get("captured_at", "")),
            len(related) if isinstance(related, list) else 0, str(path))


def build_index(memory_root: Path, root: Path) -> dict[str, int]:
    """重建混合索引：只收有共用筆記的專案，其他專案放進來會改變它們的排名。

    呼叫端須持有索引寫入鎖，且本機索引剛建好。
    """
    target = index_path(memory_root)
    tmp = search._unique_tmp(target)
    notes = skipped = 0
    projects: set[str] = set()
    try:
        with closing(sqlite3.connect(tmp)) as conn:
            search.create_slice_tables(conn)
            conn.execute("ATTACH DATABASE ? AS local", (str(search.index_path(memory_root)),))
            seen = {row[0] for row in conn.execute("SELECT slice_id FROM local.slice_meta")}  # 同 id 時本機優先
            for path in _other_notes(root):
                row = _shared_row(path)
                if row is None or row[0] in seen:
                    skipped += 1
                    continue
                sid, project, title, tags, body, captured_at, weight, location = row
                seen.add(sid)
                projects.add(project)
                notes += 1
                conn.execute("INSERT INTO slices_fts VALUES (?,?,?,?,?)", (sid, project, title, tags, body))
                conn.execute("INSERT INTO slice_meta VALUES (?,?,?,1,?,?,0,NULL)",
                             (sid, project, captured_at, weight, location))
            conn.create_function("repo_key", 1, repo_key, deterministic=True)
            conn.create_function("has_shared", 1, lambda project: repo_key(project) in projects, deterministic=True)
            conn.execute("INSERT INTO slices_fts SELECT slice_id, repo_key(project), title, tags, body "
                         "FROM local.slices_fts WHERE has_shared(project) ORDER BY rowid")
            conn.execute("INSERT INTO slice_meta SELECT slice_id, repo_key(project), captured_at, active, link_weight, "
                         "path, read_count, last_read_at FROM local.slice_meta WHERE has_shared(project) ORDER BY rowid")
            conn.commit()
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return {"notes": notes, "skipped": skipped, "projects": len(projects)}


def query_target(memory_root: Path, project: str) -> tuple[Path, str, Path] | None:
    """（混合索引, 專案鍵, 共用資料夾）；沒啟用、比本機索引舊或不含該專案時回 None。"""
    root, path, key = shared_root(memory_root), index_path(memory_root), repo_key(project)
    if root is None:
        return None
    try:
        if path.stat().st_mtime_ns < search.index_path(memory_root).stat().st_mtime_ns:
            return None
        with closing(sqlite3.connect(path)) as conn:
            found = conn.execute("SELECT 1 FROM slice_meta WHERE project = ? LIMIT 1", (key,)).fetchone()
    except (OSError, sqlite3.Error):
        return None
    return (path, key, root) if found else None


def sync(memory_root: Path) -> tuple[dict[str, int], list[str]]:
    """本機索引建好後執行：先複製出去，再重建混合索引。回傳（統計, 警告），不丟例外。

    警告會讓該輪 dream 成為 partial，只用於本機自己的問題；別台檔案的問題只計入 skipped。
    """
    root, warning = locate(memory_root)
    if root is None:
        return {}, [warning] if warning else []
    try:
        with search._index_write_lock(memory_root):
            return {**export_notes(memory_root, root), **build_index(memory_root, root)}, []
    except Exception as exc:  # noqa: BLE001 - 共用是加值功能，失敗時本機推薦照常
        return {}, [f"shared knowledge sync failed: {type(exc).__name__}: {exc}"]
