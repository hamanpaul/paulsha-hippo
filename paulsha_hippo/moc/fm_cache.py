"""Frontmatter 快取：一輪 dream 會把整個 knowledge 樹讀 9 次，解析只需做一次。

- 只在 ``active(memory_root)`` 期間生效；其他呼叫端（CLI、dry-run、測試）的
  ``get()`` 一律回 None，照走各自原本的解析。
- 鍵是 inode，並比對 (dev, ctime, mtime, size)；任何改寫或改名都會更新 ctime。
- 只收「各 parser 看法一致」的正規檔案。格式稍有異常者回 None，由呼叫端用自己的
  parser 處理，因此各處刻意不同的錯誤語意不受影響。
- 純衍生資料：檔案毀損或刪除時重建即可。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..lib.lifecycle.schema import compute_checksum
from . import frontmatter_io

# 維護 pass 會用到的欄位；其餘（尤其佔一半位元組的 distiller）不進快取。
FIELDS = frozenset({
    "aliases", "alias_of", "artifact_kind", "atom_title", "captured_at", "checksum",
    "distilled_from", "entity", "entity_kind", "memory_layer", "project", "provenance",
    "publication_id", "related", "session_title", "slice_id", "source_agent",
    "source_session", "supersedes", "tags", "title",
})
BODY_OK = "_checksum_ok"
# distiller 佔 frontmatter 一半以上，但沒有 pass 會用到。每行都是產生器寫得出的單純
# 純量時才整段略過；只要有一行不符就完整解析，讓毀損照舊被發現。
_SCALAR = r'(?!\d{4}-\d)(?:[A-Za-z0-9][A-Za-z0-9_.+/-]*(?: [A-Za-z0-9_.+/()-]+)*|"[ !#-\[\]-~\u00a0-\u2027\u202a-\ud7ff\ue000-\ufefe\uff00-\ufffd\U00010000-\U0010ffff]*")'
_DISTILLER = re.compile(
    rf"^distiller:\n(?:  \w+: {_SCALAR}\n|  \w+:\n(?:    -\n(?:      \w+: {_SCALAR}\n)+)+)+(?=\w|\Z)",
    re.MULTILINE,
)
_SCHEMA = 1
# 剛寫入的檔案可能在同一個時間刻度內再被改寫，暫不快取（同 git 的 racy index）。
_RACY_NS = 1_000_000_000
_ODD_BREAKS = ("\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")
_conn: sqlite3.Connection | None = None


def cache_path(memory_root: Path) -> Path:
    return memory_root / "runtime" / "cache" / "frontmatter.db"


def _open(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA synchronous=OFF")
        if conn.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA:
            conn.execute("DROP TABLE IF EXISTS fm")
            conn.execute(f"PRAGMA user_version={_SCHEMA}")
        conn.execute("CREATE TABLE IF NOT EXISTS fm (ino INTEGER PRIMARY KEY, stamp TEXT, data TEXT)")
        return conn
    except BaseException:
        conn.close()
        raise


@contextmanager
def active(memory_root: Path) -> Iterator[None]:
    """啟用快取。快取本身的任何失敗都只退回無快取，不影響 dream。"""
    global _conn
    path = cache_path(memory_root)
    previous = _conn
    try:
        try:
            _conn = _open(path)
        except sqlite3.DatabaseError:
            path.unlink(missing_ok=True)
            _conn = _open(path)
    except (OSError, sqlite3.Error):
        _conn = None
    try:
        yield
    finally:
        if _conn is not None:
            try:
                _conn.commit()
            except sqlite3.Error:
                pass
            _conn.close()
        _conn = previous


def _project(text: str) -> dict[str, Any] | None:
    """正規檔案 → 欄位投影；任何 parser 可能有不同看法的內容 → None。"""
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 3)
    if end < 0:
        return None
    block, body = text[4:end + 1], text[end + 5:]
    if any(ch in block for ch in _ODD_BREAKS) or any(
            line.strip() == "---" for line in block.split("\n")):
        return None
    data = frontmatter_io.load_yaml(_DISTILLER.sub("", block, count=1))
    if not isinstance(data, dict) or not data:
        return None
    kept = {key: value for key, value in data.items() if key in FIELDS}
    if "checksum" in kept:
        kept[BODY_OK] = str(kept["checksum"]) == compute_checksum(body)
    return kept


def note_paths(base: Path) -> Iterator[Path]:
    """依 ``sorted(base.rglob("*.md"))`` 的順序逐一產生；快照只存字串，走訪期間可安全改名或刪檔。

    把分隔符換成最小字元後的字串序，等於 Path 的逐段比較序。
    """
    names = [f"{parent}{os.sep}{name}" for parent, dirs, files in os.walk(base)
             for group in (files, dirs) for name in group if name.endswith(".md")]
    names.sort(key=lambda name: name.replace(os.sep, "\0"))
    return map(Path, names)


def get(path: Path) -> dict[str, Any] | None:
    """回傳欄位投影；未啟用、讀不到或非正規檔案時回 None。"""
    if _conn is None:
        return None
    try:
        st = os.stat(path)
        stamp = f"{st.st_dev}:{st.st_ctime_ns}:{st.st_mtime_ns}:{st.st_size}"
        row = _conn.execute("SELECT stamp, data FROM fm WHERE ino=?", (st.st_ino,)).fetchone()
        if row is not None and row[0] == stamp:
            return json.loads(row[1])
        data = _project(Path(path).read_text(encoding="utf-8"))
        encoded = json.dumps(data, ensure_ascii=False)
        if data is not None and json.loads(encoded) != data:
            return None
        if time.time_ns() - st.st_ctime_ns > _RACY_NS:
            _conn.execute("INSERT OR REPLACE INTO fm VALUES (?,?,?)", (st.st_ino, stamp, encoded))
        return data
    except Exception:  # 快取不得成為新的失敗來源；原路徑會重新讀取並回報真正的錯誤
        return None
