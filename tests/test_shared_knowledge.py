"""跨電腦共用筆記（議題 222）：單向複製、混合索引與各讀取端。"""
from __future__ import annotations

from pathlib import Path

import pytest

from paulsha_hippo import paths
from paulsha_hippo import shared_knowledge as SK

NOW = "2026-06-03T00:00:00Z"


def configure(**values):
    """把頂層鍵附加到測試專用的設定檔。"""
    path = paths.atomizer_config_path()
    path.write_text(path.read_text(encoding="utf-8")
                    + "".join(f"\n{key}: {value}\n" for key, value in values.items()), encoding="utf-8")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """兩台電腦：本機 host-a 的記憶庫與共用資料夾；別台以子資料夾 host-b 表示。"""
    memory, shared = tmp_path / "memory", tmp_path / "vault" / "shared"
    (memory / "knowledge").mkdir(parents=True)
    shared.mkdir(parents=True)
    monkeypatch.setattr(SK, "host_name", lambda: "host-a")
    monkeypatch.delenv("HIPPO_MEMORY_ROOT", raising=False)
    monkeypatch.delenv("PSC_MEMORY_ROOT", raising=False)
    configure(memory_root=memory, shared_knowledge=shared)
    return memory, shared


# --- 設定判定 ---

def test_disabled_by_default(tmp_path):
    configure(memory_root=tmp_path)
    assert SK.locate(tmp_path) == (None, "")


def test_enabled_through_symlinked_memory_root(env, tmp_path):
    memory, shared = env
    alias = tmp_path / "alias"
    alias.symlink_to(memory)
    assert SK.locate(alias) == (shared.resolve(), "")
    assert SK.shared_root(alias) == shared.resolve()


def test_other_memory_root_is_ignored(env, tmp_path, monkeypatch):
    """用環境變數指向複本時，不得把正式共用資料夾當成自己的。"""
    copy = tmp_path / "copy"
    copy.mkdir()
    monkeypatch.setenv("HIPPO_MEMORY_ROOT", str(copy))
    assert SK.locate(copy) == (None, "")


def test_missing_folder_warns(env):
    memory, shared = env
    shared.rmdir()
    root, warning = SK.locate(memory)
    assert root is None and "shared_knowledge" in warning


@pytest.mark.parametrize("case", ["shared-in-memory", "memory-in-shared", "shared-in-knowledge", "own-is-knowledge"])
def test_overlap_is_refused(env, tmp_path, case):
    memory, shared = env
    outside = tmp_path / "elsewhere" / "knowledge"
    if case == "shared-in-memory":
        target = memory / "shared"
        target.mkdir()
    elif case == "memory-in-shared":
        target = tmp_path
    else:
        (memory / "knowledge").rmdir()
        outside.mkdir(parents=True)
        (memory / "knowledge").symlink_to(outside)
        target = shared
        if case == "shared-in-knowledge":
            target = outside / "shared"
            target.mkdir()
        else:
            (shared / "host-a").symlink_to(outside)
    configure(shared_knowledge=target)
    root, warning = SK.locate(memory)
    assert root is None and warning


@pytest.mark.parametrize("name", ["", ".", "..", "a/b"])
def test_unusable_host_name_is_refused(env, monkeypatch, name):
    monkeypatch.setattr(SK, "host_name", lambda: name)
    root, warning = SK.locate(env[0])
    assert root is None and warning


def test_atomizer_config_accepts_the_key(env):
    from paulsha_hippo.atomizer import config

    assert config.load_config()
