"""``hippo show``：knowledge note 的 ref 解析與 agent 精簡視圖渲染。

問題脈絡（issue #136）：knowledge note 79% 是 frontmatter bytes（其中
`distiller` 區塊佔 54%），agent 用 `Read` 讀一筆 note 要多付 ~3x token。
`render_agent_view` 只印人類語意需要的最小 header（不含
`distiller`/`checksum`/`publication_id`/`distilled_from` 等機器歸因欄位）
＋原文 body。
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from . import paths, shared_knowledge


class ShowError(Exception):
    pass


def _is_note(memory_root: Path, path: Path) -> bool:
    """既存檔案，且解析 symlink 後仍在 knowledge 內。邊界取 knowledge 自身的實體路徑：memory root
    或 knowledge 本身都可以是 symlink（見 docs/storage-layout.md），單一筆記則不得連到庫外。"""
    return path.is_file() and path.resolve().is_relative_to((memory_root / "knowledge").resolve())


def _indexed_path(memory_root: Path, slice_id: str) -> Path | None:
    """先問索引，省去走訪整個 knowledge 樹；索引缺席或過期時回 None 改走檔案搜尋。"""
    db = memory_root / "runtime" / "indexes" / "retrieval.db"
    if not db.is_file():
        return None
    try:
        with closing(sqlite3.connect(db)) as conn:
            row = conn.execute("SELECT path FROM slice_meta WHERE slice_id=?", (slice_id,)).fetchone()
    except sqlite3.Error:
        return None
    path = Path(row[0]) if row and row[0] else None
    if path is None or not path.name.endswith(f"--{slice_id}.md"):
        return None
    # 索引存絕對路徑；memory root 搬移或複製後可能仍指向舊 root。
    return path if _is_note(memory_root, path) else None


def resolve_ref(memory_root: Path, ref: str) -> Path:
    """``ref`` 是 knowledge 內或別台共用的既存筆記路徑則直接用；否則視為 slice_id，先於 knowledge
    目錄下唯一比對檔名，找不到再看別台共用的筆記。"""
    candidate = Path(ref)
    if _is_note(memory_root, candidate) or shared_knowledge.root_of(memory_root, candidate):
        return candidate
    return _resolve_id(memory_root, ref)


def read_note(memory_root: Path, path: Path) -> str:
    """讀取 ``resolve_ref`` 找到的筆記。邊界在開檔當下再驗一次：解析之後才被換成連到庫外的
    symlink 時丟例外（ValueError／OSError），不回傳外部內容。"""
    root = shared_knowledge.root_of(memory_root, path) or (memory_root / "knowledge").resolve()
    with open(paths.open_beneath(root, path.resolve().relative_to(root)), encoding="utf-8") as stream:
        return stream.read()


def _resolve_id(memory_root: Path, ref: str) -> Path:
    """只在目前 root 的 knowledge 內找，不把 ref 當路徑。"""
    indexed = _indexed_path(memory_root, ref)
    if indexed is not None:
        return indexed
    hits = (
        sorted(p for p in (memory_root / "knowledge").rglob(f"*--{ref}.md") if _is_note(memory_root, p))
        if (memory_root / "knowledge").is_dir()
        else []
    )
    if not hits and (shared := shared_knowledge.find_note(memory_root, ref)) is not None:
        return shared
    if len(hits) != 1:
        raise ShowError(
            f"show: {ref}: {'not found' if not hits else 'ambiguous'} ({len(hits)} match)"
            f" in {memory_root / 'knowledge'}"
        )
    return hits[0]


def redact_for_agent(text: str, *, project: str, session_ref: str) -> str:
    """印出到 agent 之前跑一次 `external_to_raw` boundary check（issue #136 fix 11b：
    `hippo show` 是 memory-consumer，fix 3b 當時漏了這一步）。

    比照 `hooks/_shortlist_common._redact` 的呼叫慣例，但 fail-closed 的方式不同：這裡
    直接把例外原樣往上拋，讓呼叫端（`cli._show`）決定「不印任何內容、warning 到
    stderr、exit 1」——CLI 印出動作與遮蔽判斷分離，才能讓 CLI 端統一處理 exit code。
    """
    from paulsha_hippo import policy

    return policy.check_boundary(
        "external_to_raw", text, project_slug=project or "_unknown", session_ref=session_ref,
    ).text


RELATED_MAX = 3
_RELATED_RE = re.compile(r"--(sl-[0-9a-f]+)(?:[|#][^\]]*)?\]\]$")


def related_view(memory_root: Path, fm: dict) -> str:
    """相關筆記清單（仍可推薦者，同專案、較新者優先）；沒有或索引不可用時回空字串。"""
    raw = fm.get("related") if isinstance(fm.get("related"), list) else []
    ids = [m.group(1) for item in raw if (m := _RELATED_RE.search(str(item)))]
    db = memory_root / "runtime" / "indexes" / "retrieval.db"
    if not ids or not db.is_file():
        return ""
    try:
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute(
                "SELECT m.slice_id, f.title FROM slice_meta m JOIN slices_fts f ON f.slice_id = m.slice_id "
                f"WHERE m.active = 1 AND m.slice_id IN ({','.join('?' * len(ids))}) "
                "ORDER BY m.project = ? DESC, m.captured_at DESC, m.slice_id LIMIT ?",
                (*ids, str(fm.get("project") or ""), RELATED_MAX),
            ).fetchall()
    except sqlite3.Error:
        return ""
    from paulsha_hippo.hooks._shortlist_common import _summary_of

    lines = []
    for sid, title in rows:
        try:
            text = read_note(memory_root, _resolve_id(memory_root, sid))  # 索引路徑可能指向搬移前的舊 root
        except (ShowError, OSError, ValueError):
            continue
        lines.append(f"- [{title}] — {_summary_of(text, title)} — {sid}")
    if not lines:
        return ""
    return "\n".join(["---", "相關筆記（背景不足時，用同一個 show 指令換成下列 slice_id 續讀）：", *lines]) + "\n"


def _cites(fm: dict) -> str:
    items = fm.get("cites") if isinstance(fm.get("cites"), list) else []
    return ", ".join(
        f"{c.get('path')}:{c.get('line')}" for c in items if isinstance(c, dict) and c.get("path")
    )


def render_agent_view(fm: dict, body: str, *, fallback_title: str) -> str:
    """精簡 header（人類語意欄位＋六鍵 provenance 中的 commit/commit_source）＋原文 body。"""
    prov = fm.get("provenance") if isinstance(fm.get("provenance"), dict) else {}
    commit = str(prov.get("commit") or "_unknown")
    if prov.get("commit_source"):
        commit = f"{commit}({prov['commit_source']})"
    header = [
        f"# {fm.get('title') or fm.get('atom_title') or fallback_title}",
        " | ".join(
            [
                f"slice_id: {fm.get('slice_id', '')}",
                f"project: {fm.get('project', '')}",
                f"captured_at: {fm.get('captured_at', '')}",
                f"artifact_kind: {fm.get('artifact_kind', '')}",
                f"supersedes: {fm.get('supersedes') or []}",
                f"commit: {commit}",
            ]
        ),
    ]
    cites = _cites(fm)
    if cites:
        header.append(f"cites: {cites}")
    header.append("---")
    return "\n".join(header) + "\n" + body
