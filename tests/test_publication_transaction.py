from __future__ import annotations

import json

import pytest

from paulsha_hippo.atomizer import pipeline, publication, slice_frontmatter
from paulsha_hippo.atomizer.llm_output import SliceProposal
from paulsha_hippo.atomizer.publication import PublicationItem, PublicationTransaction, recover_incomplete
from paulsha_hippo.ledger import processing, relations
from paulsha_hippo.moc import census, search


def test_publication_commits_targets_edges_and_processing_once(tmp_path):
    target = tmp_path / "knowledge" / "p" / "a.md"
    tx = PublicationTransaction(tmp_path, publication_id="pub-1", session_key="claude:s1", now="2026-07-22T00:00:00Z", config_hash="c")
    tx.prepare(
        [PublicationItem("sl-a", target, b"---\nslice_id: sl-a\n---\nbody\n")],
        [{"type": "distilled_from", "from": "slice:sl-a", "to": "session:claude:s1"}],
        processing_extra={"accepted_slices": 1},
    )
    tx.commit()
    assert target.exists()
    assert processing.state_of(tmp_path, "claude:s1") == "promoted"
    assert len(processing.read_events(tmp_path)) == 1
    tx.commit()
    assert len(processing.read_events(tmp_path)) == 1


def test_recovery_finishes_materialized_prepare_without_duplicate_edges(tmp_path):
    target = tmp_path / "knowledge" / "p" / "a.md"
    tx = PublicationTransaction(tmp_path, publication_id="pub-2", session_key="codex:s2", now="2026-07-22T00:00:00Z", config_hash="c")
    data = b"---\nslice_id: sl-b\n---\nbody\n"
    tx.prepare([PublicationItem("sl-b", target, data)], [], processing_extra={"accepted_slices": 1})
    tx.materialize()
    result = recover_incomplete(tmp_path)
    assert result["recovered"] == ["pub-2"]
    assert processing.state_of(tmp_path, "codex:s2") == "promoted"
    assert recover_incomplete(tmp_path) == {"recovered": [], "rolled_back": []}


def test_recovery_rolls_back_partial_target_and_leaves_no_eligible_atom(tmp_path):
    target = tmp_path / "knowledge" / "p" / "a.md"
    tx = PublicationTransaction(tmp_path, publication_id="pub-3", session_key="agy:s3", now="2026-07-22T00:00:00Z", config_hash="c")
    tx.prepare(
        [PublicationItem("sl-c", target, b"new")],
        [],
    )
    target.parent.mkdir(parents=True)
    target.write_bytes(b"other")
    result = recover_incomplete(tmp_path)
    assert result["rolled_back"] == ["pub-3"]
    assert target.read_bytes() == b"other"
    assert processing.state_of(tmp_path, "agy:s3") is None


def test_pending_publication_is_hidden_from_index_until_commit_marker(tmp_path):
    target = tmp_path / "knowledge" / "p" / "pending.md"
    target.parent.mkdir(parents=True)
    target.write_text(
        "---\n"
        "slice_id: sl-pending\n"
        "memory_layer: knowledge\n"
        "project: p\n"
        "title: Durable concept\n"
        "tags: [concept]\n"
        "publication_id: pub-pending\n"
        "---\n"
        "A durable semantic concept body.\n",
        encoding="utf-8",
    )
    coverage = search.build_index(tmp_path, link_weights={})
    assert coverage["pool_excluded"] == {"publication-pending": 1}
    result = census.reconcile_index(tmp_path, coverage)
    assert result.ok, result.problems
    assert result.indexed_ids == set()

    journal = tmp_path / "runtime" / "ledger" / "publication.jsonl"
    journal.parent.mkdir(parents=True)
    with journal.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"event": "publish_commit", "publication_id": "pub-pending"}) + "\n")
    coverage = search.build_index(tmp_path, link_weights={})
    assert coverage["eligible"] == 1
    assert search.search(tmp_path, "durable", project=None, limit=5, include_decayed=True)[0]["slice_id"] == "sl-pending"


def test_recovery_repairs_processing_after_durable_commit_marker(tmp_path):
    target = tmp_path / "knowledge" / "p" / "repair.md"
    tx = PublicationTransaction(
        tmp_path,
        publication_id="pub-repair",
        session_key="codex:s4",
        now="2026-07-22T00:00:00Z",
        config_hash="c",
    )
    tx.prepare(
        [PublicationItem("sl-repair", target, b"---\nslice_id: sl-repair\n---\nbody\n")],
        [],
        processing_extra={"accepted_slices": 1},
    )
    tx.materialize()
    processing.append_state(
        tmp_path,
        session_key="codex:s4",
        state="split",
        now="2026-07-22T00:00:00Z",
        config_hash="c",
    )
    journal = tmp_path / "runtime" / "ledger" / "publication.jsonl"
    journal.parent.mkdir(parents=True, exist_ok=True)
    with journal.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"event": "publish_commit", "publication_id": "pub-repair"}) + "\n")
    result = recover_incomplete(tmp_path)
    assert result["repaired"] == ["pub-repair"]
    assert processing.state_of(tmp_path, "codex:s4") == "promoted"


def test_publication_survives_llm_produced_int_tag_and_passes_moc_index(tmp_path):
    # Issue #101 生產實證：cg 蒸餾 70-slice 大 session 產出未引號 issue 編號
    # tag（264，YAML int）。經 slice_frontmatter 正規化＋真實 publication 路徑
    # （PublicationTransaction prepare/commit）落地後，MOC index
    # （search.build_index / census.reconcile_index）的嚴格 list[str] tags
    # 驗證不得再判 invalid_frontmatter 排除整個 slice——原本會導致 dream
    # 每輪誤判 partial（sticky diagnostic 第五例）。
    proposal = SliceProposal(
        title="issue tracker note",
        artifact_kind="report",
        project="p",
        tags=(264, "router"),
        body="A durable note referencing issue 264.",
        source_fragment_indices=(0,),
        relations=(),
    )
    session_meta = {
        "source_agent": "claude",
        "source_session": "s-int-tag",
        "captured_at": "2026-07-30T00:00:00Z",
        "provenance": {"repo": "r", "commit": "c", "path": "p"},
    }
    built = slice_frontmatter.build_from_proposal(proposal, session_meta)
    assert built.frontmatter["tags"] == ["264", "router"]
    rendered = slice_frontmatter.render(built).encode("utf-8")

    target = tmp_path / "knowledge" / "p" / f"note--{built.slice_id}.md"
    tx = PublicationTransaction(
        tmp_path,
        publication_id="pub-int-tag",
        session_key="claude:s-int-tag",
        now="2026-07-30T00:00:00Z",
        config_hash="c",
    )
    tx.prepare(
        [PublicationItem(built.slice_id, target, rendered)],
        [],
        processing_extra={"accepted_slices": 1},
    )
    tx.commit()
    assert target.exists()

    coverage = search.build_index(tmp_path, link_weights={})
    assert coverage["invalid_frontmatter"] == 0
    assert coverage["eligible"] == 1
    assert coverage["indexed"] == 1
    assert not any("invalid tags" in w for w in coverage["warnings"]), coverage["warnings"]
    hits = search.search(tmp_path, "durable", project=None, limit=5, include_decayed=True)
    assert [h["slice_id"] for h in hits] == [built.slice_id]

    result = census.reconcile_index(tmp_path, coverage)
    assert result.ok, result.problems
    assert result.indexed_ids == {built.slice_id}


def _slice(title: str, body: str, session: str):
    return slice_frontmatter.build_from_proposal(
        SliceProposal(
            title=title,
            artifact_kind="report",
            project="p",
            tags=("router",),
            body=body,
            source_fragment_indices=(0,),
            relations=(),
        ),
        {
            "source_agent": "claude",
            "source_session": session,
            "captured_at": "2026-07-30T00:00:00Z",
            "provenance": {"repo": "r", "commit": "c", "path": "p"},
        },
    )


def _publish(root, slices, *, session_key="claude:s1", config_hash="c"):
    return pipeline._publish_session(
        root,
        session_key=session_key,
        accepted_writes=[(slice_, []) for slice_ in slices],
        title_to_slice_id={},
        now="2026-07-30T00:00:00Z",
        config_hash=config_hash,
        warnings=[],
    )


def _notes(root):
    return {path.name: path.read_bytes() for path in (root / "knowledge").rglob("*.md")}


def test_failed_commit_keeps_the_reused_note_and_removes_the_new_one(tmp_path, monkeypatch):
    old = _slice("Router timeout", "The router times out after 30 seconds.", "s1")
    new = _slice("Router retry", "The router retries three times.", "s1")
    _publish(tmp_path, [old])
    before = _notes(tmp_path)

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(relations, "append_edges", disk_full)
        with pytest.raises(OSError):
            _publish(tmp_path, [old, new])
    assert _notes(tmp_path) == before

    # 重試同一個發布：兩則都在，沿用的那則內容不變。
    _publish(tmp_path, [old, new])
    after = _notes(tmp_path)
    assert len(after) == 2
    assert before.items() <= after.items()


def test_retry_after_a_failed_commit_and_recovery_writes_the_notes(tmp_path, monkeypatch):
    # 前一次的 publish_materialized 紀錄還在，但檔案已隨失敗刪除，重試時必須重新寫出。
    note = _slice("Router retry", "The router retries three times.", "s1")

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(relations, "append_edges", disk_full)
        with pytest.raises(OSError):
            _publish(tmp_path, [note])
    recover_incomplete(tmp_path)

    _publish(tmp_path, [note])
    assert processing.state_of(tmp_path, "claude:s1") == "promoted"
    assert list(_notes(tmp_path)) == [f"{note.slice_id}.md"]


def test_republishing_a_committed_set_never_removes_its_notes(tmp_path, monkeypatch):
    # 內容完全相同時 publication_id 也相同，既有筆記的 publication_id 因此等於這次的值。
    note = _slice("Router timeout", "The router times out after 30 seconds.", "s1")
    _publish(tmp_path, [note])
    before = _notes(tmp_path)

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(relations, "append_edges", disk_full)
    _publish(tmp_path, [note])
    assert recover_incomplete(tmp_path)["rolled_back"] == []
    assert _notes(tmp_path) == before


def test_recovery_after_a_crash_keeps_the_reused_note_and_removes_the_new_one(tmp_path, monkeypatch):
    old = _slice("Router timeout", "The router times out after 30 seconds.", "s1")
    first = _slice("Router retry", "The router retries three times.", "s1")
    second = _slice("Router backoff", "The router backs off exponentially.", "s1")
    _publish(tmp_path, [old])
    before = _notes(tmp_path)

    # 第一則新筆記已就位、第二則還沒搬完時中斷。
    replace = publication.os.replace
    moved = []

    def crash_on_second(source, target):
        if moved:
            raise KeyboardInterrupt
        moved.append(target)
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(publication.os, "replace", crash_on_second)
        with pytest.raises(KeyboardInterrupt):
            _publish(tmp_path, [old, first, second])
    assert len(_notes(tmp_path)) == 2

    result = recover_incomplete(tmp_path)
    assert len(result["rolled_back"]) == 1
    assert _notes(tmp_path) == before


def test_notes_stay_when_the_commit_marker_is_written_but_fsync_fails(tmp_path, monkeypatch):
    # 紀錄已寫進帳本、fsync 才失敗：之後的讀取會視為已提交，筆記不能刪。
    _publish(tmp_path, [_slice("Other", "Another session.", "s0")], session_key="claude:s0")
    note = _slice("Router retry", "The router retries three times.", "s1")
    fsync = publication.os.fsync
    journal = tmp_path / "runtime" / "ledger" / "publication.jsonl"

    def fail_after_marker(fd):
        if journal.read_text(encoding="utf-8").count('"publish_commit"') == 2:
            raise OSError("fsync failed")
        fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(publication.os, "fsync", fail_after_marker)
        with pytest.raises(OSError):
            _publish(tmp_path, [note])
    assert f"{note.slice_id}.md" in _notes(tmp_path)

    recover_incomplete(tmp_path)
    assert processing.state_of(tmp_path, "claude:s1") == "promoted"
    assert f"{note.slice_id}.md" in _notes(tmp_path)


def test_recovery_keeps_notes_it_committed_when_the_state_write_fails(tmp_path, monkeypatch):
    _publish(tmp_path, [_slice("Other", "Another session.", "s0")], session_key="claude:s0")
    note = _slice("Router retry", "The router retries three times.", "s1")

    def crash(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(relations, "append_edges", crash)
        with pytest.raises(KeyboardInterrupt):
            _publish(tmp_path, [note])

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(processing, "append_state", disk_full)
        assert recover_incomplete(tmp_path)["rolled_back"] == []
    assert f"{note.slice_id}.md" in _notes(tmp_path)

    recover_incomplete(tmp_path)
    assert processing.state_of(tmp_path, "claude:s1") == "promoted"
    assert f"{note.slice_id}.md" in _notes(tmp_path)


@pytest.mark.parametrize(
    "extra",
    ["", "captured_at: 2026-13-45\n"],
    ids=["no-publication-id", "unparseable-date"],
)
def test_recovery_keeps_a_reused_note_it_cannot_attribute(tmp_path, extra):
    note = tmp_path / "knowledge" / "p" / "legacy.md"
    note.parent.mkdir(parents=True)
    note.write_text(f"---\nslice_id: sl-legacy\n{extra}---\nbody\n", encoding="utf-8")
    tx = PublicationTransaction(
        tmp_path,
        publication_id="pub-legacy",
        session_key="claude:s1",
        now="2026-07-30T00:00:00Z",
        config_hash="c",
    )
    tx.prepare(
        [
            PublicationItem("sl-legacy", note, note.read_bytes()),
            PublicationItem("sl-new", note.with_name("new.md"), b"new"),
        ],
        [],
    )
    assert recover_incomplete(tmp_path)["rolled_back"] == ["pub-legacy"]
    assert note.exists()
