from __future__ import annotations
import os
from pathlib import Path
import subprocess
from typing import Optional

_DEFAULT_TIMEOUT = 2


def _run_git(args: list[str], cwd: str | Path | None = None, timeout: int = _DEFAULT_TIMEOUT) -> Optional[str]:
    try:
        proc = subprocess.run(["git", *args], cwd=(None if cwd is None else str(cwd)), capture_output=True, text=True, timeout=timeout)
        if proc.returncode == 0:
            return proc.stdout.strip()
        return None
    except Exception:
        return None


def git_toplevel(cwd: str | Path | None) -> Optional[str]:
    """Return repository top-level path for cwd, or None on failure.

    Best-effort, bounded by a short timeout and never raises.
    """
    # Guard against falsy inputs: do not probe current working directory
    if not cwd:
        return None
    try:
        return _run_git(["rev-parse", "--show-toplevel"], cwd=cwd)
    except Exception:
        return None


def worktree_owner(path: str | Path | None) -> Optional[str]:
    """`<repo>-worktrees/<x>`（不論是否還在）所屬的 `<repo>`；不符慣例或 repo 不存在回 None。"""
    owner, mark, _rest = str(path or "").partition("-worktrees/")
    return owner if mark and os.path.exists(os.path.join(owner, ".git")) else None


def _local_path(url: str | None, base: str) -> Optional[str]:
    """origin 若是本機路徑（含相對於 repo 者）回傳絕對路徑；URL／scp 形回 None。

    `a/b` 也可能是 GitHub 簡寫（見 `normalize_remote`），該目錄確實存在才視為本機。
    """
    path = (url or "").removeprefix("file://")
    if not path or os.path.isabs(path):
        return path or None
    joined = os.path.normpath(os.path.join(base, path))
    return joined if path.startswith(("./", "../")) or os.path.isdir(joined) else None


def git_remote(toplevel: str | Path | None) -> Optional[str]:
    """Return origin remote URL for the given repository top-level, or None.

    從本機 clone／worktree 再 clone 出來的 repo，origin 是本機路徑而非專案身分；
    沿路徑續查到真正的 remote，查不到才回原值。
    """
    first = None
    seen: set[str] = set()
    current = str(toplevel) if toplevel else None
    while current and current not in seen:
        seen.add(current)
        url = _run_git(["remote", "get-url", "origin"], cwd=current)
        first = first or url
        local = _local_path(url, current)
        if url and not local:
            return url
        current = local if local and os.path.isdir(local) else worktree_owner(local)
    return first


def sibling_repo_count(toplevel: str | Path | None) -> int:
    """Count immediate sibling directories of the given toplevel that are git repos.

    Returns 0 on any failure.
    """
    # Guard against falsy inputs: avoid probing parent of current dir
    if not toplevel:
        return 0
    try:
        p = Path(toplevel)
        # If the provided path doesn't exist or isn't a directory, treat as failure
        if not p.exists() or not p.is_dir():
            return 0
        parent = p.parent
        count = 0
        if not parent.exists():
            return 0
        for child in parent.iterdir():
            if not child.is_dir():
                continue
            # Prefer fast, local check: count children that have a .git entry (dir or file)
            git_marker = child / ".git"
            if git_marker.exists():
                count += 1
        return count
    except Exception:
        return 0


def git_main_toplevel(toplevel: str | Path | None) -> Optional[str]:
    """把（可能是 linked worktree 的）toplevel 歸併為主 repo root。

    linked worktree → 主 checkout root；一般 checkout → 自身；
    rev-parse 失敗 → 回退輸入值；falsy 輸入 → None。best-effort、never raises。
    """
    if not toplevel:
        return None
    try:
        common = _run_git(["rev-parse", "--git-common-dir"], cwd=toplevel)
        if not common:
            return str(toplevel)
        common_path = Path(os.path.normpath(str(Path(toplevel, common))))
        if common_path.name == ".git":
            return str(common_path.parent)
        return str(toplevel)
    except Exception:
        return str(toplevel)


def git_head(toplevel: str | Path | None) -> Optional[str]:
    """Return HEAD sha for toplevel, or None（best-effort、never raises）。"""
    if not toplevel:
        return None
    return _run_git(["rev-parse", "HEAD"], cwd=toplevel)


def git_rev_before(toplevel: str | Path | None, iso_ts: str | None) -> Optional[str]:
    """`rev-list -1 --before=<ts> HEAD`：近似值（分支可能不同），呼叫端須標 backfill-approx。"""
    if not toplevel or not iso_ts:
        return None
    return _run_git(["rev-list", "-1", f"--before={iso_ts}", "HEAD"], cwd=toplevel) or None


def git_commit_exists(toplevel: str | Path | None, sha: str | None) -> Optional[bool]:
    """`git cat-file -e <sha>^{commit}`：commit 存在→True；不存在→False；

    toplevel/sha 缺、toplevel 無法解析成 git repo（含存在但非 git checkout 的目錄——
    如 stale/misconfigured projects.yaml root）、git 不可用或逾時 → None（unknown，
    best-effort、never raises）。「repo 不可解析」與「repo 可解析但 commit 確定不存在」
    是兩種不同的失敗模式，不可回同一個 False。
    """
    if not toplevel or not sha:
        return None
    if git_toplevel(toplevel) is None:
        return None
    try:
        proc = subprocess.run(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
            cwd=str(toplevel),
            capture_output=True,
            text=True,
            timeout=_DEFAULT_TIMEOUT,
        )
    except Exception:
        return None
    return proc.returncode == 0
