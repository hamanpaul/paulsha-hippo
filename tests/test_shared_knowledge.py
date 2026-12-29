"""跨電腦共用筆記（議題 222）：單向複製、混合索引與各讀取端。"""
from __future__ import annotations

from pathlib import Path

import pytest

from paulsha_hippo import paths
from paulsha_hippo import shared_knowledge as SK
from paulsha_hippo.moc import search as S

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


# --- 複製出去 ---

LOCAL = "sl-00000000000000a1"
OTHER = "sl-00000000000000b1"


def note(folder: Path, sid: str, *, project="proj", title="SerialWrap 用法", body="抽象 UART 執行層",
         name=None, related=0, captured="2026-06-01T00:00:00Z", extra="") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name or f"note--{sid}.md")
    links = "".join(f'  - "[[x--sl-{i:016x}]]"\n' for i in range(related))
    path.write_text(
        f"---\nmemory_layer: knowledge\nslice_id: {sid}\nproject: {project}\ntitle: {title}\n"
        f"captured_at: '{captured}'\n{'related:' + chr(10) + links if related else ''}{extra}---\n{body}\n",
        encoding="utf-8")
    return path


def local_note(memory: Path, sid=LOCAL, **kwargs) -> Path:
    return note(memory / "knowledge" / "proj", sid, **kwargs)


def other_note(shared: Path, sid=OTHER, host="host-b", **kwargs) -> Path:
    kwargs.setdefault("project", "git.example/Team/Proj")
    return note(shared / host, sid, **{"name": f"{sid}.md", **kwargs})


def snapshot(folder: Path) -> dict:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}


def decay(memory: Path, sid: str) -> None:
    from paulsha_hippo.ledger import lifecycle

    ledger = memory / "runtime" / "ledger"
    ledger.mkdir(parents=True, exist_ok=True)
    lifecycle.append_event(ledger / "lifecycle.jsonl", sid, "decayed", "janitor", "ttl_expired", "janitor", ts=NOW)


def test_export_copies_only_recommendable_notes(env):
    memory, shared = env
    kept = local_note(memory)
    local_note(memory, "sl-00000000000000a2", title="已淡出")
    decay(memory, "sl-00000000000000a2")
    S.build_index(memory, link_weights={})
    stats = SK.export_notes(memory, shared)
    assert stats == {"exported": 1, "written": 1, "removed": 0}
    assert [p.name for p in (shared / "host-a").iterdir()] == [f"{LOCAL}.md"]
    assert (shared / "host-a" / f"{LOCAL}.md").read_bytes() == kept.read_bytes()


def test_export_leaves_unchanged_files_alone(env):
    memory, shared = env
    local_note(memory)
    S.build_index(memory, link_weights={})
    SK.export_notes(memory, shared)
    before = snapshot(shared / "host-a")
    assert SK.export_notes(memory, shared)["written"] == 0
    assert snapshot(shared / "host-a") == before


def test_export_updates_changed_note(env):
    memory, shared = env
    local_note(memory)
    S.build_index(memory, link_weights={})
    SK.export_notes(memory, shared)
    changed = local_note(memory, body="改寫後的內容")
    assert SK.export_notes(memory, shared)["written"] == 1
    assert (shared / "host-a" / f"{LOCAL}.md").read_bytes() == changed.read_bytes()


def test_export_removes_withdrawn_notes_only(env):
    memory, shared = env
    local_note(memory)
    own = shared / "host-a"
    other_note(shared, "sl-00000000000000a9", host="host-a")
    (own / "README.md").write_text("使用者自己放的說明", encoding="utf-8")
    S.build_index(memory, link_weights={})
    assert SK.export_notes(memory, shared)["removed"] == 1
    assert sorted(p.name for p in own.iterdir()) == ["README.md", f"{LOCAL}.md"]


def test_export_never_touches_other_hosts(env):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    other_note(shared, LOCAL, body="別台的同 id 內容")
    before = snapshot(shared / "host-b")
    S.build_index(memory, link_weights={})
    SK.export_notes(memory, shared)
    assert snapshot(shared / "host-b") == before
