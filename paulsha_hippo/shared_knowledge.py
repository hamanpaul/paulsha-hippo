"""跨電腦共用筆記（議題 222）。

每台電腦把可推薦的筆記單向複製到 ``<shared_knowledge>/<本機主機名>/<slice_id>.md``，只讀其他
子資料夾。預設不設定，行為與沒有這個功能時相同。這裡只判定設定與找檔案，每次讀檔的 hook 都會載入；
複製與索引在 ``moc/shared_index``。設計見
``docs/superpowers/specs/2026-12-29-shared-knowledge-design.md``。
"""
from __future__ import annotations

import re
import socket
from pathlib import Path

from . import paths
from .runtime_flags import load_flags

# 蒸餾產生的 id 格式。`retrieval.is_valid_slice_id` 較寬（接受 README），不能用來決定刪哪些檔。
NOTE_ID = re.compile(r"sl-[0-9a-f]{16}")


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
    if not value:
        return None, ""
    memory = Path(memory_root).resolve()
    if memory != paths.configured_memory_root().resolve():
        return None, ""
    host = host_name()
    if host in ("", ".", "..") or "/" in host:
        return None, "shared_knowledge disabled: host name is not usable as a folder name"
    try:
        root = Path(value).expanduser()
        if not root.is_absolute():
            return None, "shared_knowledge disabled: path is not absolute"
        root = root.resolve()
        if not root.is_dir():
            return None, "shared_knowledge disabled: folder does not exist"
        if (root / host).is_symlink():  # 清理副本時會刪到連結目標（knowledge 或別台）的檔案
            return None, "shared_knowledge disabled: own subfolder is a symlink"
        if _overlap(root, memory) or _overlap(root, (memory / "knowledge").resolve()):
            return None, "shared_knowledge disabled: folder overlaps the memory root"
    except (OSError, RuntimeError) as exc:  # 掛載斷線、沒有權限、~使用者不存在：本機推薦照常
        return None, f"shared_knowledge disabled: {type(exc).__name__}"
    return root, ""


def shared_root(memory_root: Path) -> Path | None:
    return locate(memory_root)[0]


def other_folders(root: Path) -> list[Path]:
    return [folder for folder in sorted(root.iterdir())
            if folder.name != host_name() and folder.is_dir() and not folder.is_symlink()]


def root_of(memory_root: Path, path: Path) -> Path | None:
    """``path`` 是共用資料夾裡的筆記時回傳共用資料夾；解析 symlink 後在外面的不算。"""
    if path.suffix != ".md" or not NOTE_ID.fullmatch(path.stem) or not path.is_file():
        return None  # 先看檔名：每次讀檔的 hook 都會走到這裡，多數檔案不必讀設定
    root = shared_root(memory_root)
    return root if root is not None and path.resolve().is_relative_to(root) else None


def find_note(memory_root: Path, slice_id: str) -> Path | None:
    """依主機名順序找別台共用的筆記。"""
    root = shared_root(memory_root) if NOTE_ID.fullmatch(slice_id) else None
    if root is None:
        return None
    candidates = (folder / f"{slice_id}.md" for folder in other_folders(root))
    return next((path for path in candidates if root_of(memory_root, path)), None)
