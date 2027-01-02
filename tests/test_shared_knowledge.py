"""跨電腦共用筆記（議題 222）：單向複製、混合索引與各讀取端。"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from paulsha_hippo import cli, decision_model, paths, task_memory_provider, task_memory_rerank, usage_read
from paulsha_hippo import shared_knowledge as SK
from paulsha_hippo.hooks import _shortlist_common as SC
from paulsha_hippo.importer.config import ProjectConfig, ProjectsConfig
from paulsha_hippo.moc import runner
from paulsha_hippo.moc import search as S
from paulsha_hippo.moc import shared_index as SI
from paulsha_hippo.wakeup import builder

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


@pytest.mark.parametrize("name", ["HIPPO_MEMORY_ROOT", "HIPPO_AGENTS_ROOT", "PSC_AGENTS_ROOT"])
def test_memory_root_from_environment_is_ignored(env, tmp_path, monkeypatch, name):
    """用環境變數指向複本時，不得把正式共用資料夾當成自己的；設定檔沒寫 memory_root 時也一樣。"""
    config = paths.atomizer_config_path()
    config.write_text(re.sub(r"(?m)^memory_root:.*$", "", config.read_text(encoding="utf-8")), encoding="utf-8")
    copy = tmp_path / "copy" / "memory"
    copy.mkdir(parents=True)
    monkeypatch.setenv(name, str(copy if name.endswith("MEMORY_ROOT") else copy.parent))
    assert paths.memory_root() == copy
    assert SK.locate(copy) == (None, "")


def test_default_memory_root_is_accepted(env, tmp_path, monkeypatch):
    config = paths.atomizer_config_path()
    config.write_text(re.sub(r"(?m)^memory_root:.*$", "", config.read_text(encoding="utf-8")), encoding="utf-8")
    monkeypatch.setattr(paths, "home_root", lambda: tmp_path / "home")
    default = tmp_path / "home" / ".agents" / "memory"
    default.mkdir(parents=True)
    assert SK.shared_root(default) == env[1].resolve()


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


def test_export_never_writes_through_a_symlink(env, tmp_path):
    """子資料夾裡的暫存檔或副本若是 symlink，不得改到它指向的檔案。"""
    memory, shared = env
    local_note(memory)
    own = shared / "host-a"
    own.mkdir()
    victims = [tmp_path / "victim-tmp.md", tmp_path / "victim-copy.md"]
    for victim in victims:
        victim.write_text("original", encoding="utf-8")
    (own / f".{LOCAL}.md.tmp").symlink_to(victims[0])
    (own / f"{LOCAL}.md").symlink_to(victims[1])
    _stats, warnings = refresh(memory)
    assert warnings == [] and [v.read_text(encoding="utf-8") for v in victims] == ["original"] * 2
    assert [p.name for p in own.iterdir()] == [f"{LOCAL}.md"] and not (own / f"{LOCAL}.md").is_symlink()


@pytest.mark.parametrize("swap", ["file", "folder"])
def test_note_swapped_for_a_symlink_after_indexing_is_not_offered(env, tmp_path, swap):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    refresh(memory)
    assert sorted(find(memory)) == [LOCAL, OTHER]
    outside = tmp_path / "outside"
    (shared / "host-b").rename(outside)
    if swap == "folder":
        (shared / "host-b").symlink_to(outside)
    else:
        (shared / "host-b").mkdir()
        (shared / "host-b" / f"{OTHER}.md").symlink_to(outside / f"{OTHER}.md")
    assert find(memory) == [LOCAL]


def test_own_folder_must_not_be_a_symlink(env):
    """指向別台子資料夾時，清理會刪掉別台的檔案。"""
    memory, shared = env
    other_note(shared)
    (shared / "host-a").symlink_to(shared / "host-b")
    before = snapshot(shared / "host-b")
    local_note(memory)
    _stats, warnings = refresh(memory)
    assert len(warnings) == 1 and snapshot(shared / "host-b") == before


@pytest.mark.parametrize("case", ["unknown-user", "relative", "no-permission"])
def test_unusable_path_keeps_local_results(env, tmp_path, monkeypatch, case):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    refresh(memory)
    if case == "no-permission":
        if os.geteuid() == 0:
            pytest.skip("root 不受權限限制")
        shared.parent.chmod(0)
    elif case == "relative":
        monkeypatch.chdir(tmp_path)  # 相對路徑在這裡剛好存在，換個工作目錄就找不到
        configure(shared_knowledge="vault/shared")
    else:
        configure(shared_knowledge="~no-such-user-for-test/shared")
    try:
        assert find(memory) == [LOCAL]
        root, warning = SK.locate(memory)
        assert root is None and warning.startswith("shared_knowledge disabled")
    finally:
        shared.parent.chmod(0o755)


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
    stats = SI.export_notes(memory, shared)
    assert stats == {"exported": 1, "written": 1, "removed": 0}
    assert [p.name for p in (shared / "host-a").iterdir()] == [f"{LOCAL}.md"]
    assert (shared / "host-a" / f"{LOCAL}.md").read_bytes() == kept.read_bytes()


def test_export_leaves_unchanged_files_alone(env):
    memory, shared = env
    local_note(memory)
    S.build_index(memory, link_weights={})
    SI.export_notes(memory, shared)
    before = snapshot(shared / "host-a")
    assert SI.export_notes(memory, shared)["written"] == 0
    assert snapshot(shared / "host-a") == before


def test_export_updates_changed_note(env):
    memory, shared = env
    local_note(memory)
    S.build_index(memory, link_weights={})
    SI.export_notes(memory, shared)
    changed = local_note(memory, body="改寫後的內容")
    assert SI.export_notes(memory, shared)["written"] == 1
    assert (shared / "host-a" / f"{LOCAL}.md").read_bytes() == changed.read_bytes()


def test_export_removes_withdrawn_notes_only(env):
    memory, shared = env
    local_note(memory)
    own = shared / "host-a"
    other_note(shared, "sl-00000000000000a9", host="host-a")
    (own / "README.md").write_text("使用者自己放的說明", encoding="utf-8")
    S.build_index(memory, link_weights={})
    assert SI.export_notes(memory, shared)["removed"] == 1
    assert sorted(p.name for p in own.iterdir()) == ["README.md", f"{LOCAL}.md"]


def test_export_never_touches_other_hosts(env):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    other_note(shared, LOCAL, body="別台的同 id 內容")
    before = snapshot(shared / "host-b")
    S.build_index(memory, link_weights={})
    SI.export_notes(memory, shared)
    assert snapshot(shared / "host-b") == before


# --- 混合索引與搜尋 ---

def find(memory: Path, query="SerialWrap", project="proj", limit=10, shared=True, **kwargs) -> list[str]:
    hits = S.search(memory, query, project=project, limit=limit, include_decayed=False, shared=shared, **kwargs)
    return [hit["slice_id"] for hit in hits]


def refresh(memory: Path, weights=None):
    """本機建索引後同步，等同 dream 的最後一步。"""
    S.build_index(memory, link_weights=weights or {})
    return SI.sync(memory)


def test_shared_note_is_found_across_project_names(env):
    memory, shared = env
    local_note(memory, project="widget")
    other_note(shared, project="git.example/Team/Widget")
    stats, warnings = refresh(memory)
    assert warnings == [] and stats["notes"] == 1 and stats["projects"] == 1
    for name in ("widget", "Widget", "git.example/Team/Widget"):
        assert sorted(find(memory, project=name)) == [LOCAL, OTHER]
    assert find(memory, project="widget", shared=False) == [LOCAL]


def test_search_without_project_stays_local(env):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    refresh(memory)
    assert find(memory, project=None) == [LOCAL]


def test_unshared_project_ranks_identically(env):
    memory, shared = env
    for i in range(6):
        local_note(memory, f"sl-{i:016x}", project="alone", body="UART 執行層 " + "補充 " * i)
    other_note(shared)
    refresh(memory, {"sl-0000000000000003": 4})
    results = [S.search(memory, "UART", project="alone", limit=6, include_decayed=False, shared=flag)
               for flag in (True, False)]
    assert len(results[0]) == 6 and results[0] == results[1]


def test_local_ranking_inputs_are_copied(env):
    """本機筆記的關聯權重與淡出狀態沿用本機索引。"""
    memory, shared = env
    local_note(memory)
    local_note(memory, "sl-00000000000000a2")
    local_note(memory, "sl-00000000000000a3")
    decay(memory, "sl-00000000000000a3")
    other_note(shared, title="別的主題", body="沒有命中")
    refresh(memory, {"sl-00000000000000a2": 5})
    assert find(memory) == ["sl-00000000000000a2", LOCAL]


def test_shared_note_weight_is_its_related_count(env):
    memory, shared = env
    other_note(shared, "sl-00000000000000b1")
    other_note(shared, "sl-00000000000000b2", related=5)
    refresh(memory)
    assert find(memory) == ["sl-00000000000000b2", "sl-00000000000000b1"]


def test_bad_shared_files_are_skipped(env, tmp_path):
    memory, shared = env
    folder = shared / "host-b"
    other_note(shared)
    (folder / "sl-00000000000000c1.md").write_text("", encoding="utf-8")            # 只同步到一半
    (folder / "sl-00000000000000c2.md").write_bytes(b"\xff\xfe\x00")
    other_note(shared, "sl-00000000000000c3", name="sl-00000000000000c4.md")          # id 與檔名不同
    other_note(shared, "sl-00000000000000c5", extra="tags: [1]\n")
    other_note(shared, "sl-00000000000000c6", project='""')
    (folder / "sl-00000000000000c7.md").symlink_to(note(tmp_path, "sl-00000000000000c7"))
    other_note(shared, "sl-00000000000000c8", name="sl-00000000000000c8 1.md")       # 同步衝突副本
    (folder / "README.md").write_text("說明", encoding="utf-8")
    stats, warnings = refresh(memory)
    assert find(memory) == [OTHER]
    assert stats["notes"] == 1 and stats["skipped"] == 6 and warnings == []


def test_own_folder_is_not_read_back(env):
    memory, shared = env
    local_note(memory)
    other_note(shared, "sl-00000000000000a9", host="host-a")
    refresh(memory)
    assert find(memory) == [LOCAL]


def test_duplicate_id_prefers_local_then_first_host(env):
    memory, shared = env
    local_note(memory)
    other_note(shared, LOCAL)
    other_note(shared, OTHER, host="host-c")
    other_note(shared, OTHER, host="host-b")
    stats, warnings = refresh(memory)
    hits = S.search(memory, "SerialWrap", project="proj", limit=10, include_decayed=False, shared=True)
    paths_by_id = {hit["slice_id"]: hit["path"] for hit in hits}
    assert len(hits) == 2 and warnings == [] and stats["skipped"] == 2
    assert "/knowledge/" in paths_by_id[LOCAL] and "/host-b/" in paths_by_id[OTHER]


def test_withdrawn_file_is_skipped_and_limit_still_filled(env):
    memory, shared = env
    local_note(memory)
    best = other_note(shared, related=9)
    other_note(shared, "sl-00000000000000b2")
    refresh(memory)
    assert find(memory, limit=2)[0] == OTHER
    best.unlink()
    assert sorted(find(memory, limit=2)) == [LOCAL, "sl-00000000000000b2"]


@pytest.mark.parametrize("case", ["corrupt", "older", "missing", "setting-removed"])
def test_falls_back_to_local_index(env, case):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    refresh(memory)
    assert OTHER in find(memory)
    mixed = SI.index_path(memory)
    if case == "corrupt":
        mixed.write_bytes(b"not a database" * 100)
    elif case == "older":
        newer = mixed.stat().st_mtime_ns + 1_000_000_000
        os.utime(S.index_path(memory), ns=(newer, newer))
    elif case == "missing":
        mixed.unlink()
    else:
        configure(shared_knowledge='""')
    assert find(memory) == [LOCAL]


def test_damage_found_during_query_falls_back(env):
    """索引開得起來、查詢途中才發現損壞時，仍要回本機結果。"""
    memory, shared = env
    local_note(memory)
    other_note(shared)
    refresh(memory)
    with closing(sqlite3.connect(SI.index_path(memory))) as conn:
        conn.execute("UPDATE slices_fts_data SET block = x'5a5a5a5a' WHERE id > 10")
        conn.commit()
    assert SI.query_target(memory, "proj") is not None
    assert find(memory) == [LOCAL]


def test_local_index_is_untouched(env):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    S.build_index(memory, link_weights={})
    before = S.index_path(memory).read_bytes()
    SI.sync(memory)
    assert S.index_path(memory).read_bytes() == before


def test_failed_export_warns_but_still_receives(env, monkeypatch):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    monkeypatch.setattr(SI, "export_notes", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    _stats, warnings = refresh(memory)
    assert len(warnings) == 1 and "disk full" in warnings[0]
    assert sorted(find(memory)) == [LOCAL, OTHER]


# --- 接到 dream ---

def test_run_moc_exports_and_reports(env):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    result = runner.run_moc(memory, NOW)
    assert result["warnings"] == []
    assert result["shared"] == {"exported": 1, "written": 1, "removed": 0, "notes": 1, "skipped": 0, "projects": 1}
    assert sorted(find(memory)) == [LOCAL, OTHER]


def test_run_moc_without_setting_is_unchanged(tmp_path):
    local_note(tmp_path)
    result = runner.run_moc(tmp_path, NOW)
    assert "shared" not in result and not SI.index_path(tmp_path).exists()


def test_failed_local_index_keeps_exported_copies(env, monkeypatch):
    memory, shared = env
    local_note(memory)
    runner.run_moc(memory, NOW)
    before = snapshot(shared / "host-a")
    monkeypatch.setattr(S, "build_index", lambda *a, **k: (_ for _ in ()).throw(S.SearchIndexError("broken")))
    assert "shared" not in runner.run_moc(memory, NOW)
    assert len(before) == 1 and snapshot(shared / "host-a") == before


def test_other_hosts_bad_files_do_not_warn(env):
    memory, shared = env
    local_note(memory)
    note(shared / "host-b", "sl-00000000000000c1", name="sl-00000000000000c2.md")
    result = runner.run_moc(memory, NOW)
    assert result["warnings"] == [] and result["shared"]["skipped"] == 1


def test_missing_folder_is_reported_by_dream(env):
    memory, shared = env
    local_note(memory)
    shared.rmdir()
    result = runner.run_moc(memory, NOW)
    assert any("shared_knowledge" in w for w in result["warnings"]) and "shared" not in result


# --- 讀取端 ---

PROMPT = "SerialWrap 執行 注意事項"


@pytest.fixture
def project(monkeypatch):
    monkeypatch.setattr(SC, "resolve_project", lambda cwd, memory_root: "proj")


def shortlist(memory: Path, session="s1", **kwargs) -> str:
    return SC.build_shortlist_and_record(memory, "claude-code", session, cwd="/x", prompt=PROMPT, **kwargs)


def reads(memory: Path) -> list[dict]:
    ledger = memory / "runtime" / "ledger" / "memory_usage.jsonl"
    return [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()] if ledger.exists() else []


def test_shortlist_offers_shared_note(env, project):
    memory, shared = env
    path = other_note(shared, body="先釋放序列埠再燒錄。")
    refresh(memory)
    out = shortlist(memory)
    assert OTHER in out and str(path) in out and "先釋放序列埠再燒錄" in out


def test_bounded_delivery_stays_local(env, project, monkeypatch):
    memory, shared = env
    monkeypatch.setenv("HIPPO_BOUNDED_DELIVERY_TIMEOUT_SECONDS", "5")
    local_note(memory)
    other_note(shared, related=9)
    refresh(memory)
    delivery = {"encode": SC.encode_claude_envelope, "wire_limit": 4096}
    shortlist(memory, _delivery=delivery)
    assert delivery["state"]["candidate_ids"] == [LOCAL]


def test_search_command_uses_shared_only_with_project(env, capsys):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    refresh(memory)

    def ids(*extra):
        assert cli.main(["search", "SerialWrap", "--memory-root", str(memory), *extra]) == 0
        return sorted(hit["slice_id"] for hit in json.loads(capsys.readouterr().out)["results"])

    assert ids("--project", "proj") == [LOCAL, OTHER]
    assert ids() == [LOCAL]


def show(memory: Path, ref: str, *extra) -> int:
    return cli.main(["show", "--memory-root", str(memory), "--agent", *extra, ref])


def test_show_reads_shared_note_and_records_read(env, project, capsys):
    memory, shared = env
    path = other_note(shared, body="先釋放序列埠再燒錄。")
    refresh(memory)
    shortlist(memory)
    assert show(memory, OTHER, "--tool", "claude-code", "--session-id", "s1") == 0
    assert "先釋放序列埠再燒錄" in capsys.readouterr().out
    event, = reads(memory)
    assert (event["sl_id"], event["path"], event["offered"]) == (OTHER, str(path), True)


def test_show_accepts_shared_path_but_not_other_files(env, tmp_path, capsys):
    memory, shared = env
    path = other_note(shared, body="可以讀")
    outside = note(tmp_path / "outside", OTHER, name=f"{OTHER}.md", body="不可以讀")
    link = shared / "host-b" / "sl-00000000000000b2.md"
    link.symlink_to(outside)
    assert show(memory, str(path)) == 0 and "可以讀" in capsys.readouterr().out
    path.unlink()
    for ref in (str(outside), str(link), "sl-00000000000000b2", "../host-b/x", OTHER):
        assert show(memory, ref) == 1
        assert "不可以讀" not in capsys.readouterr().out


def test_show_prefers_local_note(env, capsys):
    memory, shared = env
    local_note(memory, body="本機內容")
    other_note(shared, LOCAL, body="別台內容")
    refresh(memory)
    assert show(memory, LOCAL) == 0
    out = capsys.readouterr().out
    assert "本機內容" in out and "別台內容" not in out


def test_show_without_setting_does_not_look_elsewhere(env):
    memory, shared = env
    other_note(shared)
    configure(shared_knowledge='""')
    assert show(memory, OTHER) == 1


def test_post_tool_read_of_shared_file_is_recorded(env, tmp_path):
    memory, shared = env
    path = other_note(shared)
    usage_read.record_file_read(memory, "claude-code", "s1", str(path))
    usage_read.record_file_read(memory, "claude-code", "s1", str(note(tmp_path / "outside", OTHER, name=f"{OTHER}.md")))
    (shared / "host-b" / "README.md").write_text("說明", encoding="utf-8")
    usage_read.record_file_read(memory, "claude-code", "s1", str(shared / "host-b" / "README.md"))
    assert [(event["sl_id"], event["path"]) for event in reads(memory)] == [(OTHER, str(path))]


def test_rerank_request_contains_shared_notes_except_denied(env, project, monkeypatch):
    memory, shared = env
    for i in range(5):
        other_note(shared, f"sl-{i:016x}", title=f"SerialWrap 筆記 {i}", body=PROMPT + " 補充" * i
                   + (" 禁送詞甲" if i == 4 else ""))
    refresh(memory)
    deny = paths.hippo_config_root() / "deny.txt"
    deny.write_text("禁送詞甲\n", encoding="utf-8")
    settings = paths.hippo_config_root() / "decision-model.env"
    settings.write_text("HIPPO_DECISION_MODEL_URL=https://decision.example.test/v1\nHIPPO_DECISION_MODEL=model-x\n"
                        "HIPPO_DECISION_MODEL_TOKEN=" + "synthetic" + "-value\nHIPPO_DECISION_MODEL_PROJECTS=*\n"
                        f"HIPPO_DECISION_MODEL_DENY_TERMS={deny}\n", encoding="utf-8")
    settings.chmod(0o600)
    sent = []

    def transport(url, headers, payload, timeout=None):
        sent.append(payload["state"]["candidate_passage"]["title"])
        return 200, {"answers": {"relevant": {"noul": 0.9 if sent[-1].endswith("3") else 0.1}},
                     "usage": {"input_tokens": 1}}, {}

    monkeypatch.setattr(decision_model, "_transport", transport)
    out = shortlist(memory)
    assert sorted(sent) == [f"SerialWrap 筆記 {i}" for i in range(4)]
    assert out.index("sl-0000000000000003") == min(out.index(f"sl-{i:016x}") for i in range(5) if f"sl-{i:016x}" in out)


def test_task_memory_refuses_shared_path(env):
    memory, shared = env
    hit = {"path": str(other_note(shared)), "slice_id": OTHER}
    with pytest.raises(task_memory_provider.TaskMemoryProviderError) as error:
        task_memory_provider._read_note(memory, hit)
    assert error.value.code == "scope-mismatch"
    assert task_memory_provider._read_note(memory, hit, shared_root=shared)["summary"] == "SerialWrap 用法"


def task_request(mode="note_fetch", repo="git.example/Team/Proj") -> dict:
    return {"schema_version": "1", "task_id": "claim/job@1", "intent": "SerialWrap 燒錄", "project": repo,
            "delivery": {"mode": mode, "capabilities": {mode: True},
                         "host_scope": {"repo": repo, "allowed_evidence_sources": ["hippo"]}}}


def task_provider(memory: Path, slug="proj", repo="git.example/Team/Proj",
                  environ=None) -> task_memory_provider.TaskMemoryProvider:
    projects = ProjectsConfig(projects=(ProjectConfig(slug=slug, remotes=(repo,)),))
    return task_memory_provider.TaskMemoryProvider(memory_root=memory, projects=projects, environ=environ or {})


def note_ids(payload: dict) -> list[str]:
    return sorted(item["note_id"] for item in payload["candidates"])


def test_task_memory_provides_and_fetches_shared_note(env):
    memory, shared = env
    local_note(memory)
    other_note(shared, body="先釋放序列埠再燒錄。")
    other_note(shared, "sl-00000000000000c1", project="git.example/Team/Else")
    refresh(memory)
    request = task_request()
    provider = task_provider(memory)
    payload = provider.provide(request)
    assert note_ids(payload) == [LOCAL, OTHER]
    assert {item["project"] for item in payload["candidates"]} == {request["project"]}
    fetched = provider.fetch({"envelope": request, "manifest": payload["delivery"]["manifest"], "note_id": OTHER})
    assert "先釋放序列埠再燒錄" in fetched["content"]


@pytest.mark.parametrize("case", ["disabled", "index-missing"])
def test_task_memory_without_usable_sharing_stays_local(env, monkeypatch, case):
    memory, shared = env
    local_note(memory)
    other_note(shared)
    refresh(memory)
    if case == "disabled":
        monkeypatch.setattr(SK, "shared_root", lambda memory_root: None)
    else:
        SI.index_path(memory).unlink()
    assert note_ids(task_provider(memory).provide(task_request())) == [LOCAL]


@pytest.mark.parametrize("damage", ["too-large", "not-utf8", "other-owner"])
def test_task_memory_skips_only_the_unusable_shared_note(env, damage):
    memory, shared = env
    local_note(memory)
    good = "sl-00000000000000c1"
    other_note(shared, good, project="proj")
    bad = other_note(shared, project="git.other/Else/Proj" if damage == "other-owner" else "git.example/Team/Proj")
    refresh(memory)
    if damage == "too-large":
        bad.write_text(bad.read_text(encoding="utf-8") + "x" * 300_000, encoding="utf-8")
    elif damage == "not-utf8":
        bad.write_bytes(b"\xff\xfe")
    assert note_ids(task_provider(memory).provide(task_request())) == [LOCAL, good]


def test_task_memory_still_fails_for_a_broken_local_note(env):
    memory, shared = env
    path = local_note(memory)
    other_note(shared)
    refresh(memory)
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(task_memory_provider.TaskMemoryProviderError):
        task_provider(memory).provide(task_request())


@pytest.mark.parametrize("mode, expected", [("", [LOCAL]), ("ab", [LOCAL]), ("shadow", [LOCAL]),
                                            ("off", [LOCAL, OTHER])])
def test_task_memory_rerank_scope_stays_local(env, mode, expected):
    """正在套用或比較重排的專案只用本機筆記，前後的結果才能比較。"""
    memory, shared = env
    slug = sorted(task_memory_rerank.SHADOW_PROJECT_SLUGS)[0]
    repo = sorted(task_memory_rerank.SHADOW_REPOS)[0]
    local_note(memory, project=slug)
    other_note(shared, project=slug)
    refresh(memory)
    provider = task_provider(memory, slug, repo, {"HIPPO_TASK_MEMORY_RERANK": mode} if mode else {})
    assert note_ids(provider.provide(task_request(repo=repo))) == expected


def test_orientation_appears_for_shared_only_project(env):
    memory, shared = env
    other_note(shared)
    other_note(shared, "sl-00000000000000b2")
    refresh(memory)
    text = builder.build_orientation(memory, "proj")
    assert "約 2 筆 knowledge" in text and "show" in text
    assert builder.build_orientation(memory, "unrelated") == ""


def test_orientation_is_unchanged_when_local_notes_exist(env):
    memory, shared = env
    local_note(memory)
    before = builder.build_orientation(memory, "proj")
    other_note(shared)
    refresh(memory)
    assert "約 1 筆 knowledge" in before and builder.build_orientation(memory, "proj") == before
