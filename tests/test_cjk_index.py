from __future__ import annotations

from pathlib import Path
import sqlite3

from paulsha_hippo.moc import search
from paulsha_hippo import cjk_terms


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


def test_encoder_and_query_use_canonical_compiler_and_stopwords():
    assert search._cjk_terms("漢字 A 測試") == cjk_terms.document_terms("漢字 A 測試")
    query, reason = search._cjk_query("怎麼")
    assert (query, reason) == ("", None)
    phrase, reason = search._cjk_query("序列埠")
    assert reason is None and phrase == '"h5e8f5217 h521757e0"'


def test_corrupt_index_degrades_and_active_filter_is_applied(tmp_path):
    _note(tmp_path, "active", "p", "序列埠 UART")
    _note(tmp_path, "inactive", "p", "序列埠 UART")
    search.build_index(tmp_path, {})
    search.build_cjk_snapshot(tmp_path)
    db = search.cjk_snapshot_path(tmp_path)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE slice_meta SET active=0 WHERE slice_id='inactive'")
    result = search.search_experiment(tmp_path, "序列埠", project="p")
    assert {row["slice_id"] for row in result["candidates"]} == {"active"}
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE cjk_meta")
    degraded = search.search_experiment(tmp_path, "序列埠", project="p")
    assert degraded["degradation_reason"].startswith("derived_index_invalid:")
    assert degraded["fallback"] == "A-prime"


def test_connection_api_has_ranked_routes_and_boost_modes(tmp_path):
    _note(tmp_path, "one", "p", "序列埠 UART")
    _note(tmp_path, "two", "p", "序列埠 UART")
    search.build_index(tmp_path, {"two": 5})
    search.build_cjk_snapshot(tmp_path)
    conn = sqlite3.connect(search.cjk_snapshot_path(tmp_path))
    try:
        plain = search.search_experiment(conn, "序列埠", project="p", boost_mode="unboosted")
        boosted = search.search_experiment(conn, "序列埠", project="p", boost_mode="boosted")
        assert all("rank" in item for item in plain["original"] + plain["derived"])
        assert boosted["original"][0]["slice_id"] == "two"
        assert plain["original"][0]["slice_id"] == "one"
    finally:
        conn.close()


def test_opt_in_index_builder_publishes_isolated_snapshot_from_markdown(tmp_path):
    _note(tmp_path, "isolated", "p", "韌體更新失敗時先檢查序列埠 UART")
    built = search.build_index(tmp_path, {}, cjk_experiment=True)
    assert built["revision"] == "cjk-bigram-v1"
    assert search.cjk_snapshot_path(tmp_path).exists()
    assert not search.index_path(tmp_path).exists()
    result = search.search_experiment(tmp_path, "序列埠", project="p")
    assert result["candidates"][0]["slice_id"] == "isolated"


def test_degradation_uses_matching_snapshot_for_aprime_fallback(tmp_path):
    _note(tmp_path, "snapshot-only", "p", "序列埠 UART")
    search.build_index(tmp_path, {}, cjk_experiment=True)
    search.index_path(tmp_path).unlink(missing_ok=True)
    result = search.search_experiment(tmp_path, "序列埠", project="p", revision="future")
    assert result["degradation_reason"] == "revision_mismatch"
    assert [row["slice_id"] for row in result["candidates"]] == ["snapshot-only"]


def test_fallback_route_parity_for_path_connection_and_boost_modes(tmp_path):
    _note(tmp_path, "a", "p", "序列埠 UART")
    _note(tmp_path, "b", "p", "序列埠 UART")
    search.build_index(tmp_path, {"b": 10})
    search.build_cjk_snapshot(tmp_path)
    path = search.cjk_snapshot_path(tmp_path)
    conn = sqlite3.connect(path)
    try:
        for mode in ("boosted", "unboosted"):
            expected = search.search_experiment(conn, "序列埠", project="p", revision="future",
                                                boost_mode=mode, boosts={"a": 0.25})
            actual = search.search_experiment(path.parent.parent.parent, "序列埠", project="p", revision="future",
                                             boost_mode=mode, boosts={"a": 0.25})
            assert [(r["slice_id"], r["adjusted_score"]) for r in actual["original"]] == [
                (r["slice_id"], r["adjusted_score"]) for r in expected["original"]]
            assert actual["degradation_reason"] == expected["degradation_reason"] == "revision_mismatch"
    finally:
        conn.close()


def test_rrf_ties_use_original_then_derived_rank_then_slice_id(tmp_path):
    _note(tmp_path, "a", "p", "序列埠 UART")
    _note(tmp_path, "b", "p", "序列埠 UART")
    search.build_index(tmp_path, {})
    search.build_cjk_snapshot(tmp_path)
    with sqlite3.connect(search.cjk_snapshot_path(tmp_path)) as conn:
        # Equalize route scores while ensuring the routes are distinct and non-empty.
        first = search.search_experiment(conn, "序列埠", project="p")
        assert first["original"] and first["derived"]
        assert [r["slice_id"] for r in first["candidates"]] == ["a", "b"]
        repeated = search.search_experiment(conn, "序列埠", project="p")
        assert [r["slice_id"] for r in first["candidates"]] == [r["slice_id"] for r in repeated["candidates"]]
        assert first["candidates"][0]["slice_id"] == "a"
    search.build_cjk_snapshot(tmp_path)
    rebuilt = search.search_experiment(tmp_path, "序列埠", project="p")
    assert [r["slice_id"] for r in rebuilt["candidates"]] == ["a", "b"]


def test_rrf_tie_breaks_original_then_derived_then_id():
    rows = lambda ids: [{"slice_id": sid, "rank": rank, "bm25": -0.01 * rank}
                        for sid, rank in ids]
    original = rows([("z", 1), ("y", 2), ("x", 3)])
    derived = rows([("y", 1), ("z", 2), ("x", 3)])
    fused = search._fuse_experiment_routes(original, derived)
    # (1, 2) and (2, 1) have equal RRF; original rank decides before derived rank.
    assert [row["slice_id"] for row in fused] == ["z", "y", "x"]
    tied = search._fuse_experiment_routes(rows([("z", 1), ("a", 1)]),
                                         rows([("z", 1), ("a", 1)]))
    assert [row["slice_id"] for row in tied] == ["a", "z"]


def test_rebuild_preserves_previous_index_for_commit_coverage_replace_failures(tmp_path, monkeypatch):
    _note(tmp_path, "stable", "p", "序列埠 UART")
    search.build_index(tmp_path, {}, cjk_experiment=True)
    target = search.cjk_snapshot_path(tmp_path)
    stable = target.read_bytes()
    original_connect = sqlite3.connect

    class CommitFail:
        def __init__(self, conn): self._conn = conn
        def execute(self, *args, **kwargs): return self._conn.execute(*args, **kwargs)
        def executemany(self, *args, **kwargs): return self._conn.executemany(*args, **kwargs)
        def commit(self): raise OSError("injected commit failure")
        def close(self): return self._conn.close()

    def fail_commit(db, *args, **kwargs):
        conn = original_connect(db, *args, **kwargs)
        return CommitFail(conn) if "retrieval.cjk-experiment.db." in str(db) else conn

    monkeypatch.setattr(search.sqlite3, "connect", fail_commit)
    try:
        search.build_index(tmp_path, {}, cjk_experiment=True)
    except OSError:
        pass
    else:
        raise AssertionError("commit failure should abort publication")
    assert target.read_bytes() == stable
    monkeypatch.setattr(search.sqlite3, "connect", original_connect)

    def fail_coverage(*_args): raise OSError("injected coverage failure")
    monkeypatch.setattr(search, "_persist_coverage_table", fail_coverage)
    try:
        search.build_index(tmp_path, {}, cjk_experiment=True)
    except OSError:
        pass
    else:
        raise AssertionError("coverage failure should abort publication")
    assert target.read_bytes() == stable
    monkeypatch.undo()

    def fail_replace(*_args): raise OSError("injected replace failure")
    monkeypatch.setattr(search.os, "replace", fail_replace)
    try:
        search.build_index(tmp_path, {}, cjk_experiment=True)
    except OSError:
        pass
    else:
        raise AssertionError("replace failure should abort publication")
    assert target.read_bytes() == stable
