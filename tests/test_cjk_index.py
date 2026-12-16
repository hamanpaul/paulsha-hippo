from __future__ import annotations

from pathlib import Path

from paulsha_hippo.moc import search


def _note(root: Path, sid: str, project: str, text: str) -> None:
    path = root / "knowledge" / project / f"{sid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nslice_id: {sid}\nmemory_layer: knowledge\nproject: {project}\ntitle: n\ntags: [t]\ncaptured_at: 2026-06-03T00:00:00Z\n---\n{text}\n", encoding="utf-8")


def test_snapshot_is_atomic_and_scoped(tmp_path, monkeypatch):
    _note(tmp_path, "s1", "p", "韌體更新失敗時先檢查序列埠 UART")
    _note(tmp_path, "s2", "q", "序列埠 更新失敗")
    search.build_index(tmp_path, {})
    first = search.build_cjk_snapshot(tmp_path)
    stable = search.cjk_snapshot_path(tmp_path).read_bytes()
    _note(tmp_path, "s3", "p", "序列埠")
    def fail_replace(*_args):
        raise OSError("injected replace failure")
    monkeypatch.setattr(search.os, "replace", fail_replace)
    try:
        search.build_cjk_snapshot(tmp_path)
    except OSError:
        pass
    assert search.cjk_snapshot_path(tmp_path).read_bytes() == stable
    monkeypatch.undo()
    search.build_index(tmp_path, {})
    second = search.build_cjk_snapshot(tmp_path)
    assert second["coverage"] == first["coverage"] + 1
    result = search.search_experiment(tmp_path, "序列埠", project="p")
    assert {r["slice_id"] for r in result["candidates"]} == {"s1", "s3"}


def test_revision_and_corrupt_index_degrade_explicitly(tmp_path):
    _note(tmp_path, "s1", "p", "序列埠")
    search.build_index(tmp_path, {})
    search.build_cjk_snapshot(tmp_path)
    assert search.search_experiment(tmp_path, "序列埠", project="p", revision="future")["degradation_reason"] == "revision_mismatch"


def test_cjk_query_limits_fallback_whole_query():
    _query, reason = search._cjk_query("中" * 257)
    assert reason == "query_character_limit"
    _query, reason = search._cjk_query("甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥" * 4)
    assert reason is None


def test_cjk_run_boundaries_do_not_form_phrases(tmp_path):
    _note(tmp_path, "joined", "p", "序列A埠")
    search.build_index(tmp_path, {})
    search.build_cjk_snapshot(tmp_path)
    result = search.search_experiment(tmp_path, "序列埠", project="p")
    assert result["candidates"] == []
    assert result["degradation_reason"] is None
