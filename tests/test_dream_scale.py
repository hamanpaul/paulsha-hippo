"""dream 維護成本與採用訊號的回歸測試：重複掃描、無效補寫、機器協定 prompt。"""
from __future__ import annotations

import json
import os
import shlex
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from paulsha_hippo import cli
from paulsha_hippo.atomizer import pipeline
from paulsha_hippo.atomizer.publication import PublicationItem, PublicationTransaction, recover_incomplete
from paulsha_hippo.atomizer.slice_frontmatter import Slice
from paulsha_hippo.hooks import _shortlist_common as SC
from paulsha_hippo.ledger import lifecycle, processing
from paulsha_hippo.moc import fm_cache, frontmatter_io, linker, search
from paulsha_hippo.retrieval import is_machine_prompt

SID = "sl-aaaaaaaaaaaaaaaa"


def _note(root: Path, sid: str = SID, *, title: str = "SerialWrap", extra: str = "", body: str = "UART 執行層\n",
          age: int = 60) -> Path:
    path = root / "knowledge" / "proj" / f"n--{sid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nmemory_layer: knowledge\nslice_id: {sid}\nproject: proj\ntitle: {title}\n"
                    f"captured_at: '2026-06-29T00:00:00Z'\nchecksum: {sid}\n{extra}---\n{body}", encoding="utf-8")
    return path


def _count_parses(monkeypatch) -> list[str]:
    calls: list[str] = []
    real = frontmatter_io.load_yaml
    monkeypatch.setattr(frontmatter_io, "load_yaml", lambda block: calls.append(block) or real(block))
    return calls


@pytest.fixture
def not_racy(monkeypatch):
    monkeypatch.setattr(fm_cache, "_RACY_NS", 0)


def test_cache_is_inert_outside_a_dream_run(tmp_path):
    assert fm_cache.get(_note(tmp_path)) is None
    assert not fm_cache.cache_path(tmp_path).exists()


def test_cache_parses_once_and_sees_every_rewrite(tmp_path, monkeypatch, not_racy):
    path = _note(tmp_path)
    calls = _count_parses(monkeypatch)
    with fm_cache.active(tmp_path):
        assert [fm_cache.get(path)["title"] for _ in range(3)] == ["SerialWrap"] * 3
    with fm_cache.active(tmp_path):  # 跨輪仍有效
        fm_cache.get(path)
        assert len(calls) == 1
        # 同長度改寫並把 mtime 還原：只有 ctime 看得出來
        st = path.stat()
        path.write_text(path.read_text(encoding="utf-8").replace("SerialWrap", "SerialWarp"), encoding="utf-8")
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert fm_cache.get(path)["title"] == "SerialWarp"


def test_cache_does_not_store_files_still_inside_the_racy_window(tmp_path, monkeypatch):
    path = _note(tmp_path)
    calls = _count_parses(monkeypatch)
    with fm_cache.active(tmp_path):
        fm_cache.get(path)
        fm_cache.get(path)
    assert len(calls) == 2


@pytest.mark.parametrize("text", [
    "no frontmatter\n", "---\nslice_id: x\n", "--- \nslice_id: x\n---\nb\n", "---\nslice_id: x\n--- \nb\n---\nc\n",
    "---\n[bad\n---\nb\n", "---\n- list\n---\nb\n", "---\nslice_id: x\n---",
    "---\ntags: [2026-01-01]\n---\nb\n",
])
def test_irregular_files_are_left_to_each_callers_own_parser(tmp_path, not_racy, text):
    path = tmp_path / "x.md"
    path.write_bytes(text.encode())
    with fm_cache.active(tmp_path):
        assert not fm_cache.get(path)


def test_corrupt_cache_file_is_rebuilt(tmp_path, not_racy):
    path = _note(tmp_path)
    fm_cache.cache_path(tmp_path).parent.mkdir(parents=True)
    fm_cache.cache_path(tmp_path).write_bytes(b"not a database" * 100)
    with fm_cache.active(tmp_path):
        assert fm_cache.get(path)["slice_id"] == SID


def test_index_is_identical_with_and_without_cache(tmp_path, not_racy):
    _note(tmp_path)
    _note(tmp_path, "sl-bbbbbbbbbbbbbbbb", title="Other", extra="tags: [a, b]\n", body="---\n內文含分隔線\n")

    def rows():
        search.build_index(tmp_path, link_weights={})
        return search.search(tmp_path, "UART 內文含分隔線 other", project="proj", limit=9, include_decayed=True)

    plain = rows()
    with fm_cache.active(tmp_path):
        assert rows() == plain == rows()
    assert len(plain) == 2


def test_linker_rewrites_only_when_links_change(tmp_path):
    path = _note(tmp_path)
    linker.materialize_links(tmp_path)
    assert frontmatter_io.read(path.read_text(encoding="utf-8"))[0]["aliases"] == ["SerialWrap"]
    before = path.stat()
    linker.materialize_links(tmp_path)
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_recovery_does_not_reappend_promoted_after_a_later_state(tmp_path):
    """session 發布後又被 park 是正常轉移；補寫舊時間戳的 promoted 不會勝出，只會讓 ledger 每輪變大。"""
    tx = PublicationTransaction(tmp_path, publication_id="p1", session_key="codex:s", now="2026-07-01T00:00:00Z",
                                config_hash="c")
    tx.prepare([PublicationItem("sl-a", tmp_path / "knowledge" / "a.md", b"x")], [])
    tx.commit()
    processing.append_state(tmp_path, session_key="codex:s", state="parked", now="2026-07-02T00:00:00Z",
                            config_hash="c", failure_category="backend_unavailable")
    before = len(processing.read_events(tmp_path))
    assert recover_incomplete(tmp_path) == {"recovered": [], "rolled_back": []}
    assert len(processing.read_events(tmp_path)) == before
    assert processing.state_of(tmp_path, "codex:s") == "parked"


def test_ledgers_are_not_reread_per_session(tmp_path, monkeypatch):
    for index in range(20):
        tx = PublicationTransaction(tmp_path, publication_id=f"p{index}", session_key=f"codex:s{index}",
                                    now="2026-07-01T00:00:00Z", config_hash="c")
        tx.prepare([PublicationItem(f"sl-{index}", tmp_path / "knowledge" / f"{index}.md", b"x")], [])
        tx.commit()
    reads: list[int] = []
    real = processing.iter_events
    monkeypatch.setattr(processing, "iter_events", lambda root: reads.append(1) or real(root))
    recover_incomplete(tmp_path)
    assert len(reads) == 1


def test_fold_events_matches_sorted_reference(tmp_path):
    states = [("a", "2026-01-03"), ("b", "2026-01-01"), ("a", "2026-01-02"), ("b", "2026-01-01"), ("c", "2026-01-02")]
    for index, (key, ts) in enumerate(states):
        processing.append_state(tmp_path, session_key=key, state="split", now=ts, config_hash=str(index))
    events = processing.read_events(tmp_path)
    expected: dict = {}
    for event, _ in sorted(((e, i) for i, e in enumerate(events)), key=lambda x: (x[0]["ts"], x[1])):
        expected[event["session_key"]] = event
    assert list(processing.fold_events(tmp_path).items()) == list(expected.items())


def _incoming(captured_at: str) -> Slice:
    fm = {"slice_id": "sl-new", "project": "proj", "atom_title": "SerialWrap", "checksum": "new",
          "captured_at": captured_at, "supersedes": []}
    return Slice(frontmatter=fm, body="b") if "relations" not in Slice.__dataclass_fields__ else Slice(
        **{**{name: None for name in Slice.__dataclass_fields__}, "frontmatter": fm, "body": "b"})


def test_third_version_supersedes_the_chain_head(tmp_path):
    """A ← B 之後的 C 要接在 B 後面；否則同主題滿兩版起就永遠平行累積。"""
    _note(tmp_path, "sl-a")
    _note(tmp_path, "sl-b", extra="supersedes: [sl-a]\n")
    (result,) = pipeline._attach_unambiguous_supersedes(tmp_path, [_incoming("2026-07-01T00:00:00Z")])
    assert result.frontmatter["supersedes"] == ["sl-b"]


def test_unrelated_same_title_notes_stay_parallel(tmp_path):
    _note(tmp_path, "sl-a")
    _note(tmp_path, "sl-b")
    (result,) = pipeline._attach_unambiguous_supersedes(tmp_path, [_incoming("2026-07-01T00:00:00Z")])
    assert result.frontmatter["supersedes"] == []


MACHINE = ["Respond with OK only.", "Reply OK", "Execute exactly one workflow card. End with one JSON object only; x",
           'Return only this JSON object and do not call tools: {"a":1}',
           "Return only the exact question-pack JSON required to resolve this",
           "Write exactly two plain factual sentences and nothing else."]
HUMAN = ["SerialWrap 執行", "為什麼 worker 收到 `Respond with OK only.` 還會注入 SerialWrap 記憶？",
         "Return only the failing tests for SerialWrap", "Reply to the SerialWrap reviewer"]


def test_machine_protocol_prompts_get_no_automatic_offer(tmp_path, monkeypatch):
    monkeypatch.setattr(SC, "resolve_project", lambda cwd, memory_root: "proj")
    _note(tmp_path)
    search.build_index(tmp_path, link_weights={})
    for prompt in MACHINE:
        assert is_machine_prompt(prompt)
        assert SC.build_shortlist_and_record(tmp_path, "codex", "m", "/x", prompt + " SerialWrap") == ""
    assert not (tmp_path / "runtime" / "ledger" / "offered.jsonl").exists()
    for index, prompt in enumerate(HUMAN):
        assert SID in SC.build_shortlist_and_record(tmp_path, "codex", f"h{index}", "/x", prompt)
    # 顯式 recall 不受影響
    assert SID in SC.build_shortlist_and_record(tmp_path, "codex", "r", "/x", MACHINE[2] + " SerialWrap",
                                                bypass_early_stop=True)


def test_show_repeats_applied_command_only_for_attributed_agent_reads(tmp_path, capsys):
    _note(tmp_path)
    base = ["show", SID, "--memory-root", str(tmp_path)]
    assert cli.main([*base, "--agent", "--tool", "codex", "--session-id", "s"]) == 0
    out = capsys.readouterr().out
    assert "UART 執行層\n---\n" in out and "mark-applied" in out and out.rstrip().endswith(f"{SID}`")
    cli.main([*base, "--agent"])
    assert "mark-applied" not in capsys.readouterr().out


def test_show_uses_index_and_survives_a_stale_one(tmp_path, monkeypatch, capsys):
    path = _note(tmp_path)
    search.build_index(tmp_path, link_weights={})
    walked: list[int] = []
    real = Path.rglob
    monkeypatch.setattr(Path, "rglob", lambda self, pattern: walked.append(1) or real(self, pattern))
    assert cli.main(["show", SID, "--memory-root", str(tmp_path)]) == 0
    assert not walked
    path.rename(path.with_name(f"renamed--{SID}.md"))
    assert cli.main(["show", SID, "--memory-root", str(tmp_path)]) == 0
    assert walked


def test_show_applied_command_quotes_the_slice_id(tmp_path, capsys):
    sid = "sl-a; echo $(id)"
    _note(tmp_path, sid)
    assert cli.main(["show", sid, "--memory-root", str(tmp_path), "--agent", "--tool", "codex",
                     "--session-id", "s"]) == 0
    command = capsys.readouterr().out.rstrip().rsplit("執行：`", 1)[1].removesuffix("`")
    assert shlex.split(command)[-2:] == ["--slice-id", sid]


def test_show_ignores_index_paths_outside_the_current_root(tmp_path, capsys):
    old, new = tmp_path / "old", tmp_path / "new"
    _note(old, body="舊根目錄\n")
    search.build_index(old, link_weights={})
    shutil.copytree(old, new)
    _note(new, body="新根目錄\n")
    assert cli.main(["show", SID, "--memory-root", str(new)]) == 0
    out = capsys.readouterr().out
    assert "新根目錄" in out and "舊根目錄" not in out


def test_note_paths_matches_sorted_rglob(tmp_path):
    for name in ("b/x.md", "a-b/x.md", "a/z.md", "a/b/c.md", "a.md", "a b/q.md", "a/.h.md", "a/skip.txt", "a/B.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x")
    (tmp_path / "dir.md").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "a")
    (tmp_path / "l.md").symlink_to(tmp_path / "a.md")
    assert list(fm_cache.note_paths(tmp_path)) == sorted(tmp_path.rglob("*.md"))
    assert list(fm_cache.note_paths(tmp_path / "missing")) == []


def test_lifecycle_append_skips_reparse_only_while_the_file_is_untouched(tmp_path, monkeypatch):
    path = tmp_path / "lifecycle.jsonl"
    reads: list[int] = []
    real = lifecycle._read_events_from_locked_file
    monkeypatch.setattr(lifecycle, "_read_events_from_locked_file", lambda f: reads.append(1) or real(f))

    def add(rid):
        return lifecycle.append_event(path, rid, "decayed", "t", "r", "a", ts="2026-01-01T00:00:00Z")

    first, second = add("a"), add("b")
    assert len(reads) == 1 and (second["seq"], second["prev_hash"]) == (2, first["event_hash"])
    with path.open("a", encoding="utf-8") as other:  # 其他 writer 寫入後要接在它後面
        other.write(json.dumps({**second, "seq": 3, "event_hash": "other"}) + "\n")
    fourth = add("c")
    assert len(reads) == 2 and (fourth["seq"], fourth["prev_hash"]) == (4, "other")
    with path.open("a", encoding="utf-8") as other:
        other.write("{broken\n")
    with pytest.raises(ValueError):  # 毀損仍會擋下寫入
        add("d")


def test_supersede_scan_keeps_only_title_matches(tmp_path, monkeypatch):
    """整庫只掃一次；標題正規化的次數不隨「新筆記數 × 既存筆記數」成長。"""
    for index in range(30):
        _note(tmp_path, f"sl-{index:02d}", title=f"T{index}")
    calls: list[int] = []
    real = pipeline._existing_names
    monkeypatch.setattr(pipeline, "_existing_names", lambda item: calls.append(1) or real(item))
    incoming = [replace(item, frontmatter={**item.frontmatter, "atom_title": f"T{index}", "slice_id": f"new-{index}"})
                for index, item in enumerate([_incoming("2026-07-01T00:00:00Z")] * 5)]
    results = pipeline._attach_unambiguous_supersedes(tmp_path, incoming)
    assert [r.frontmatter["supersedes"] for r in results] == [[f"sl-{index:02d}"] for index in range(5)]
    assert len(calls) == 30
