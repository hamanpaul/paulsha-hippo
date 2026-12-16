import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from paulsha_hippo.outcome_store import OutcomeStore

FIXTURE = Path(__file__).parent / "fixtures" / "outcomes" / "historical.jsonl"


def _write(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _row(outcome_id="outcome-0123456789abcdefabcd", status="shipped", **extra):
    row = json.loads(FIXTURE.read_text().splitlines()[0])
    row["outcome_id"] = outcome_id
    row["repo"] = "hamanpaul/demo"
    row["outcome"] = status
    row.update(extra)
    return row


def test_replay_is_idempotent_and_conflicts_in_both_orders(tmp_path):
    file = tmp_path / "export.jsonl"
    root = tmp_path / "memory"
    digest = _write(file, [_row()])
    store = OutcomeStore(root)
    first = store.import_file(file, expected_sha256=digest, repo="hamanpaul/demo")
    again = store.replay(file, expected_sha256=digest, repo="hamanpaul/demo", start_line=1, end_line=1)
    assert first["valid"] == 1 and again["inserted"] == 0
    assert len(store.show()["valid"]) == 1

    # A distinct, valid canonical record with the same business locator invalidates both.
    changed = _row()
    changed["work_id"] = "work-changed"
    digest2 = _write(file, [changed])
    store.import_file(file, expected_sha256=digest2, repo="hamanpaul/demo")
    result = store.show()
    assert result["conflicts"] == 1
    assert len(result["valid"]) == 0

    reverse = OutcomeStore(tmp_path / "reverse-memory")
    original_file, changed_file = tmp_path / "original.jsonl", tmp_path / "changed.jsonl"
    original_digest = _write(original_file, [_row()])
    altered = _row(); altered["work_id"] = "work-changed"
    changed_digest = _write(changed_file, [altered])
    reverse.import_file(changed_file, expected_sha256=changed_digest, repo="hamanpaul/demo")
    reverse.import_file(original_file, expected_sha256=original_digest, repo="hamanpaul/demo")
    assert reverse.show()["conflicts"] == 1
    assert reverse.show()["effective"] == []


def test_key_reordering_is_duplicate_not_conflict(tmp_path):
    file = tmp_path / "export.jsonl"
    row = _row()
    digest = _write(file, [row])
    store = OutcomeStore(tmp_path / "memory")
    store.import_file(file, expected_sha256=digest, repo="hamanpaul/demo")
    digest2 = _write(file, [dict(reversed(list(row.items())))])
    result = store.import_file(file, expected_sha256=digest2, repo="hamanpaul/demo")
    assert result["inserted"] == 0
    assert store.show()["conflicts"] == 0


def test_quarantine_and_database_commit_rollback(tmp_path, monkeypatch):
    file = tmp_path / "bad.jsonl"
    file.write_text('{"no":"secret-data"}\n')
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    store = OutcomeStore(tmp_path / "memory")
    with pytest.raises(RuntimeError):
        store.import_file(file, expected_sha256=digest, repo="hamanpaul/demo", before_commit=lambda: (_ for _ in ()).throw(RuntimeError("interrupt")))
    assert store.show()["quarantined"] == 0
    result = store.import_file(file, expected_sha256=digest, repo="hamanpaul/demo")
    assert result["quarantined"] == 1
    assert "secret-data" not in json.dumps(store.show())


def test_valid_interruption_rolls_back_source_event_and_checkpoint(tmp_path):
    file = tmp_path / "ok.jsonl"
    digest = _write(file, [_row()])
    store = OutcomeStore(tmp_path / "memory")
    with pytest.raises(RuntimeError):
        store.import_file(file, expected_sha256=digest, repo="hamanpaul/demo", before_commit=lambda: (_ for _ in ()).throw(RuntimeError("interrupt")))
    assert not store.db_path.exists() or store.show()["sources"] == []
    result = store.import_file(file, expected_sha256=digest, repo="hamanpaul/demo")
    assert result["inserted"] == 1
    assert store.show()["checkpoints"][0]["last_contiguous_line"] == 1


def test_snapshot_mismatch_does_not_create_database_and_checkpoint_is_contiguous(tmp_path):
    file = tmp_path / "two.jsonl"
    digest = _write(file, [_row(), _row("outcome-abcdef0123456789abcd", "abandoned")])
    root = tmp_path / "memory"
    store = OutcomeStore(root)
    with pytest.raises(ValueError, match="snapshot"):
        store.import_file(file, expected_sha256="0"*64, repo="hamanpaul/demo")
    assert not store.db_path.exists()
    store.replay(file, expected_sha256=digest, repo="hamanpaul/demo", start_line=2, end_line=2)
    assert store.show()["checkpoints"][0]["last_contiguous_line"] == 0
    store.replay(file, expected_sha256=digest, repo="hamanpaul/demo", start_line=1, end_line=1)
    assert store.show()["checkpoints"][0]["last_contiguous_line"] == 2


def test_replay_range_and_readonly_show(tmp_path):
    file = tmp_path / "export.jsonl"
    digest = _write(file, [_row(), _row("outcome-abcdef0123456789abcd", "abandoned")])
    store = OutcomeStore(tmp_path / "memory")
    result = store.replay(file, expected_sha256=digest, repo="hamanpaul/demo", start_line=2, end_line=2)
    assert result["valid"] == 1
    shown = store.show()
    assert len(shown["valid"]) == 1 and shown["quarantined"] == 0
    with sqlite3.connect(store.db_path) as conn:
        names = {row[0] for row in conn.execute("select name from sqlite_master where type='table'")}
    assert {"sources", "events", "quarantine", "checkpoints"} <= names


def test_cli_import_replay_show_complete_fixture(tmp_path):
    import os
    import subprocess
    import sys

    fixture = FIXTURE.parent / "contract.jsonl"
    digest = hashlib.sha256(fixture.read_bytes()).hexdigest()
    root = tmp_path / "memory"
    common = [sys.executable, "-m", "paulsha_hippo.cli"]
    imported = subprocess.run(common + ["outcome", "import", "--file", str(fixture), "--sha256", digest, "--repo", "sandbox/hippo", "--memory-root", str(root)], capture_output=True, text=True)
    assert imported.returncode == 0, imported.stderr
    assert json.loads(imported.stdout)["valid"] == 2
    assert json.loads(imported.stdout)["duplicates"] == 1
    replayed = subprocess.run(common + ["outcome", "replay", "--file", str(fixture), "--sha256", digest, "--repo", "sandbox/hippo", "--memory-root", str(root), "--from-line", "1", "--to-line", "3"], capture_output=True, text=True)
    assert replayed.returncode == 0, replayed.stderr
    shown = subprocess.run(common + ["outcome", "show", "--memory-root", str(root)], capture_output=True, text=True)
    assert shown.returncode == 0, shown.stderr
    report = json.loads(shown.stdout)
    assert len(report["sources"]) == 2
    assert report["conflicts"] == 0
    assert len(report["effective"]) == 2
    assert any(b["status"] == "partial" and b["execution_outcome"] == "shipped" for b in report["bindings"])
    db_path = root / "runtime/ledger/outcome-binding.sqlite3"
    with sqlite3.connect(db_path) as db:
        contents = b"".join(str(row).encode() for row in db.iterdump())
    assert b"synthetic-source-not-to-persist" not in contents
    assert b"opaque-weak-session-no-strong-binding" not in contents
    for artifact in (db_path, Path(str(db_path)+"-wal"), Path(str(db_path)+"-shm")):
        if artifact.exists():
            raw=artifact.read_bytes()
            assert b"opaque-weak-session-no-strong-binding" not in raw
            assert b"synthetic-source-not-to-persist" not in raw
    assert "opaque-weak-session-no-strong-binding" not in shown.stdout

    rejected = subprocess.run(common + ["outcome","replay","--file",str(fixture),"--sha256",digest,"--repo","sandbox/hippo","--memory-root",str(root),"--id","outcome-9c5707f458343eadd0b4","--from-line","1","--to-line","1"],capture_output=True,text=True)
    assert rejected.returncode == 2


def test_two_concurrent_imports_are_idempotent(tmp_path):
    import subprocess
    import sys

    file = tmp_path / "export.jsonl"
    digest = _write(file, [_row()])
    store = OutcomeStore(tmp_path / "memory")
    command = [sys.executable,"-m","paulsha_hippo.cli","outcome","import","--file",str(file),
               "--sha256",digest,"--repo","hamanpaul/demo","--memory-root",str(tmp_path / "memory")]
    procs = [subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for _ in range(2)]
    outputs = [p.communicate(timeout=30) for p in procs]
    assert all(p.returncode == 0 for p in procs), outputs
    results = [json.loads(out[0]) for out in outputs]
    assert sum(result["inserted"] for result in results) == 1
    assert len(store.show()["sources"]) == 1


def test_rolled_back_successor_requires_explicit_replay(tmp_path):
    root = tmp_path / "memory"
    predecessor = _row("outcome-11111111111111111111", "shipped")
    successor = _row("outcome-22222222222222222222", "rolled_back", supersedes_outcome_id=predecessor["outcome_id"])
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    da, db = _write(a, [predecessor]), _write(b, [successor])
    store = OutcomeStore(root)
    store.import_file(b, expected_sha256=db, repo="hamanpaul/demo")
    assert store.show()["effective"] == []
    store.import_file(a, expected_sha256=da, repo="hamanpaul/demo")
    assert [x["outcome_id"] for x in store.show()["effective"]] == [predecessor["outcome_id"]]
    assert any(p["outcome_id"] == successor["outcome_id"] for p in store.show()["pending"])
    store.replay(b, expected_sha256=db, repo="hamanpaul/demo", outcome_id=successor["outcome_id"])
    assert [x["outcome_id"] for x in store.show()["effective"]] == [successor["outcome_id"]]

    # Opposite import order reaches the same final projection without a needless replay.
    other = OutcomeStore(tmp_path / "other-memory")
    other.import_file(a, expected_sha256=da, repo="hamanpaul/demo")
    other.import_file(b, expected_sha256=db, repo="hamanpaul/demo")
    assert [x["outcome_id"] for x in other.show()["effective"]] == [successor["outcome_id"]]


def test_fork_is_reported_on_import_and_show_and_blocks_chain(tmp_path):
    root = tmp_path / "memory"
    a = _row("outcome-11111111111111111111", "shipped")
    b = _row("outcome-22222222222222222222", "rolled_back", supersedes_outcome_id=a["outcome_id"])
    c = _row("outcome-33333333333333333333", "rolled_back", supersedes_outcome_id=a["outcome_id"])
    store = OutcomeStore(root)
    fa, fb, fc = tmp_path / "a.jsonl", tmp_path / "b.jsonl", tmp_path / "c.jsonl"
    da, db, dc = _write(fa,[a]), _write(fb,[b]), _write(fc,[c])
    store.import_file(fa, expected_sha256=da, repo="hamanpaul/demo")
    store.import_file(fb, expected_sha256=db, repo="hamanpaul/demo")
    result = store.import_file(fc, expected_sha256=dc, repo="hamanpaul/demo")
    shown = store.show()
    assert result["conflicts"] >= 1
    assert shown["conflicts"] >= 1
    assert any(c["type"] == "fork" for c in shown["conflict_details"])
    assert shown["effective"] == []
    assert any(h["event_type"] == "conflict_fork" and h["outcome_id"] == a["outcome_id"] for h in shown["history"])


def test_worktree_root_only_change_conflicts_without_persisting_root(tmp_path):
    source = FIXTURE.parent / "contract.jsonl"
    row = json.loads(source.read_text().splitlines()[0])
    first = tmp_path / "root-a.jsonl"
    second = tmp_path / "root-b.jsonl"
    first.write_text(json.dumps(row)+"\n")
    changed = dict(row)
    changed["execution_provenance"] = dict(row["execution_provenance"], worktree_root="/synthetic/other-root")
    second.write_text(json.dumps(changed)+"\n")
    store = OutcomeStore(tmp_path / "memory")
    for file in (first, second):
        store.import_file(file, expected_sha256=hashlib.sha256(file.read_bytes()).hexdigest(), repo="sandbox/hippo")
    shown = store.show()
    assert shown["conflicts"] == 1
    assert shown["effective"] == []
    with sqlite3.connect(store.db_path) as db:
        data = "".join(str(x) for x in db.iterdump())
    assert "/synthetic/other-root" not in data


def test_evidence_supplement_is_digest_only_idempotent_and_append_only(tmp_path):
    file = tmp_path / "export.jsonl"
    digest = _write(file, [_row()])
    store = OutcomeStore(tmp_path / "memory")
    store.import_file(file, expected_sha256=digest, repo="hamanpaul/demo")
    evidence = {"session_id":"opaque-weak-session-no-strong-binding", "task_id":"synthetic-private-evidence-sentinel"}
    store.replay(file, expected_sha256=digest, repo="hamanpaul/demo", outcome_id=_row()["outcome_id"], evidence_supplements={_row()["outcome_id"]:evidence})
    count = len(store.show()["history"])
    store.replay(file, expected_sha256=digest, repo="hamanpaul/demo", outcome_id=_row()["outcome_id"], evidence_supplements={_row()["outcome_id"]:evidence})
    shown = store.show()
    assert len(shown["history"]) == count
    assert "synthetic-private-evidence-sentinel" not in json.dumps(shown)
    assert shown["bindings"][-1]["status"] == "partial"


def test_replay_reports_only_selected_batch_and_rejects_both_selectors(tmp_path):
    file = tmp_path / "export.jsonl"
    digest = _write(file, [_row(), _row("outcome-abcdef0123456789abcd", "abandoned")])
    store = OutcomeStore(tmp_path / "memory")
    result = store.replay(file, expected_sha256=digest, repo="hamanpaul/demo", start_line=2, end_line=2)
    assert result["total_input"] == 1
    assert result["valid"] == 1
    with pytest.raises(ValueError):
        store.replay(file, expected_sha256=digest, repo="hamanpaul/demo", outcome_id=_row()["outcome_id"], start_line=1, end_line=1)

def test_evidence_supplement_arrays_are_sorted_deduplicated_and_digest_only(tmp_path):
    file=tmp_path/"evidence.jsonl"; digest=_write(file,[_row()]); store=OutcomeStore(tmp_path/"memory")
    store.import_file(file,expected_sha256=digest,repo="hamanpaul/demo")
    a={"session_id":"opaque-weak-session-no-strong-binding","task_id":"a-private-sentinel"}
    b={"job_id":"job-1","note":"b-private-sentinel"}; oid=_row()["outcome_id"]
    store.replay(file,expected_sha256=digest,repo="hamanpaul/demo",outcome_id=oid,evidence_supplements={oid:[a,b]})
    count=len(store.show()["history"])
    store.replay(file,expected_sha256=digest,repo="hamanpaul/demo",outcome_id=oid,evidence_supplements={oid:[b,a,a]})
    shown=store.show(); encoded=json.dumps(shown)
    assert len(shown["history"])==count
    assert "private-sentinel" not in encoded and len(shown["history"][-1]["payload"]["evidence_sha256"])==2

def test_pending_chain_cannot_resolve_through_unreplayed_predecessor(tmp_path):
    a=_row("outcome-11111111111111111111","shipped")
    b=_row("outcome-22222222222222222222","rolled_back",supersedes_outcome_id=a["outcome_id"])
    c=_row("outcome-33333333333333333333","shipped",supersedes_outcome_id=b["outcome_id"])
    fa,fb,fc=[tmp_path/f"{name}.jsonl" for name in "abc"]
    da,db,dc=_write(fa,[a]),_write(fb,[b]),_write(fc,[c]); store=OutcomeStore(tmp_path/"memory")
    store.import_file(fb,expected_sha256=db,repo="hamanpaul/demo")
    store.import_file(fa,expected_sha256=da,repo="hamanpaul/demo")
    store.import_file(fc,expected_sha256=dc,repo="hamanpaul/demo")
    assert {x["outcome_id"] for x in store.show()["effective"]}=={a["outcome_id"]}
    store.replay(fb,expected_sha256=db,repo="hamanpaul/demo",outcome_id=b["outcome_id"])
    assert {x["outcome_id"] for x in store.show()["effective"]}=={b["outcome_id"]}
    store.replay(fc,expected_sha256=dc,repo="hamanpaul/demo",outcome_id=c["outcome_id"])
    assert {x["outcome_id"] for x in store.show()["effective"]}=={c["outcome_id"]}

@pytest.mark.parametrize("order", [("b","c","a"),("a","b","c"),("c","b","a")])
def test_three_file_lineage_waits_for_each_unresolved_ancestor_and_replay(tmp_path, order):
    fixture_root=FIXTURE.parent
    paths={name:fixture_root/f"chain-{name}.jsonl" for name in "abc"}
    digests={name:hashlib.sha256(path.read_bytes()).hexdigest() for name,path in paths.items()}
    a,b,c=(json.loads(paths[name].read_text()) for name in "abc")
    store=OutcomeStore(tmp_path/"memory")
    for name in order:
        store.import_file(paths[name],expected_sha256=digests[name],repo="sandbox/hippo")
        shown=store.show()
        effective={x["outcome_id"] for x in shown["effective"]}
        if name == "b":
            if "a" in order[:order.index("b")]:
                assert effective == {b["outcome_id"]}
            else:
                assert effective == set()
                assert b["outcome_id"] in {p["outcome_id"] for p in shown["pending"]}
        if name == "c" and "b" not in order[:order.index("c")]:
            assert c["outcome_id"] in {p["outcome_id"] for p in shown["pending"]}
    if order != ("a","b","c"):
        # Arrival of the missing root does not silently resolve B or C.
        assert {x["outcome_id"] for x in store.show()["effective"]}=={a["outcome_id"]}
        assert {p["outcome_id"] for p in store.show()["pending"]} >= {b["outcome_id"],c["outcome_id"]}
        store.replay(paths["a"],expected_sha256=digests["a"],repo="sandbox/hippo",outcome_id=a["outcome_id"])
        assert {x["outcome_id"] for x in store.show()["effective"]}=={a["outcome_id"]}
        store.replay(paths["b"],expected_sha256=digests["b"],repo="sandbox/hippo",outcome_id=b["outcome_id"])
        assert {x["outcome_id"] for x in store.show()["effective"]}=={b["outcome_id"]}
        assert any(p["outcome_id"]==c["outcome_id"] for p in store.show()["pending"])
        store.replay(paths["c"],expected_sha256=digests["c"],repo="sandbox/hippo",outcome_id=c["outcome_id"])
    assert {x["outcome_id"] for x in store.show()["effective"]}=={c["outcome_id"]}

def test_content_conflict_blocks_all_descendants_in_either_import_order(tmp_path):
    for reverse in (False,True):
        root=tmp_path/("reverse" if reverse else "forward")
        a=_row("outcome-11111111111111111111","shipped")
        altered=dict(a); altered["work_id"]="different-content"
        b=_row("outcome-22222222222222222222","rolled_back",supersedes_outcome_id=a["outcome_id"])
        files=[]
        for i,row in enumerate(([b,altered,a] if reverse else [a,b,altered])):
            path=tmp_path/f"{root.name}-{i}.jsonl"; digest=_write(path,[row]); files.append((path,digest,row))
        store=OutcomeStore(root)
        for path,digest,row in files:
            store.import_file(path,expected_sha256=digest,repo="hamanpaul/demo")
        shown=store.show()
        assert shown["effective"]==[]
        assert {x["outcome_id"] for x in shown["valid"]}.isdisjoint({a["outcome_id"],b["outcome_id"]})

def test_cli_imports_every_v1_fixture(tmp_path):
    import subprocess,sys
    command=[sys.executable,"-m","paulsha_hippo.cli"]
    expected={"contract.jsonl":2,"historical.jsonl":2,"states.jsonl":2,"invalid.jsonl":0}
    for name,valid in expected.items():
        fixture=FIXTURE.parent/name; digest=hashlib.sha256(fixture.read_bytes()).hexdigest()
        proc=subprocess.run(command+["outcome","import","--file",str(fixture),"--sha256",digest,"--repo","sandbox/hippo","--memory-root",str(tmp_path/name)],capture_output=True,text=True)
        assert proc.returncode==0,proc.stderr
        assert json.loads(proc.stdout)["valid"]==valid


def test_self_reference_and_cycle_never_become_effective(tmp_path):
    store = OutcomeStore(tmp_path / "memory")
    self_row = _row("outcome-11111111111111111111", "rolled_back", supersedes_outcome_id="outcome-11111111111111111111")
    file = tmp_path / "self.jsonl"
    digest = _write(file,[self_row])
    store.import_file(file, expected_sha256=digest, repo="hamanpaul/demo")
    assert store.show()["effective"] == []
    a = _row("outcome-22222222222222222222", "shipped", supersedes_outcome_id="outcome-33333333333333333333")
    b = _row("outcome-33333333333333333333", "rolled_back", supersedes_outcome_id=a["outcome_id"])
    fa, fb = tmp_path / "ca.jsonl", tmp_path / "cb.jsonl"
    da, db = _write(fa,[a]), _write(fb,[b])
    store.import_file(fa, expected_sha256=da, repo="hamanpaul/demo")
    store.import_file(fb, expected_sha256=db, repo="hamanpaul/demo")
    store.replay(fa, expected_sha256=da, repo="hamanpaul/demo", outcome_id=a["outcome_id"])
    assert store.show()["effective"] == []

def test_conflicting_supplements_fail_closed_and_keep_all_digests(tmp_path):
    file=tmp_path/"evidence.jsonl"; digest=_write(file,[_row()]); store=OutcomeStore(tmp_path/"memory")
    oid=_row()["outcome_id"]
    store.import_file(file,expected_sha256=digest,repo="hamanpaul/demo")
    evidence=[{"work_id":"work-1","private":"do-not-store-a"},{"work_id":"wrong","private":"do-not-store-b"}]
    store.replay(file,expected_sha256=digest,repo="hamanpaul/demo",outcome_id=oid,evidence_supplements={oid:evidence})
    shown=store.show(); proposal=shown["bindings"][-1]
    assert proposal["status"]=="unbound"
    assert "conflicting_evidence_supplements" in proposal["reason_codes"]
    assert proposal["candidate_count"]==0 and proposal["missing_fields"]==[]
    assert len(proposal["evidence_sha256"])==2
    assert "do-not-store" not in json.dumps(shown)

def test_cross_repo_projection_and_usage_ledgers_are_untouched(tmp_path):
    root=tmp_path/"memory"; usage=root/"runtime"/"ledger"/"usage.jsonl"; lifecycle=root/"runtime"/"ledger"/"lifecycle.jsonl"
    usage.parent.mkdir(parents=True); usage.write_text('{"unchanged":1}')
    lifecycle.write_text('{"unchanged":2}')
    before=(hashlib.sha256(usage.read_bytes()).hexdigest(),hashlib.sha256(lifecycle.read_bytes()).hexdigest())
    a_file=tmp_path/"repo-a.jsonl"; b_file=tmp_path/"repo-b.jsonl"
    a=_row("outcome-11111111111111111111","shipped")
    pending=_row("outcome-22222222222222222222","rolled_back",supersedes_outcome_id=a["outcome_id"])
    b=_row("outcome-22222222222222222222","shipped"); b["repo"]="other/demo"
    da=_write(a_file,[a]); dp=_write(tmp_path/"pending.jsonl",[pending]); db=_write(b_file,[b])
    store=OutcomeStore(root)
    store.import_file(tmp_path/"pending.jsonl",expected_sha256=dp,repo="hamanpaul/demo")
    assert {x["outcome_id"] for x in store.show(repo="hamanpaul/demo")["effective"]} == set()
    store.import_file(a_file,expected_sha256=da,repo="hamanpaul/demo")
    assert {x["outcome_id"] for x in store.show(repo="hamanpaul/demo")["effective"]} == {a["outcome_id"]}
    store.import_file(b_file,expected_sha256=db,repo="other/demo")
    all_effective=store.show()["effective"]
    repo_a_effective=store.show(repo="hamanpaul/demo")["effective"]
    repo_b_effective=store.show(repo="other/demo")["effective"]
    assert {(x["repo"],x["outcome_id"]) for x in all_effective}=={(x["repo"],x["outcome_id"]) for x in repo_a_effective+repo_b_effective}
    assert {x["repo"] for x in all_effective}=={"hamanpaul/demo","other/demo"}
    assert before==(hashlib.sha256(usage.read_bytes()).hexdigest(),hashlib.sha256(lifecycle.read_bytes()).hexdigest())

def test_fork_conflict_is_order_independent_and_batch_counters_are_local(tmp_path):
    fixtures=Path(__file__).parent/"fixtures"/"outcomes"
    rows=[json.loads(line) for line in (fixtures/"fork.jsonl").read_text().splitlines()]
    projections=[]
    for index, ordered in enumerate((rows, list(reversed(rows)))):
        store=OutcomeStore(tmp_path/f"fork-{index}")
        for row in ordered:
            path=tmp_path/f"fork-{index}-{row['outcome_id']}.jsonl"; digest=_write(path,[row])
            store.import_file(path,expected_sha256=digest,repo="sandbox/hippo")
        shown=store.show()
        assert shown["effective"] == []
        projections.append(sorted((c["type"],c.get("predecessor_key")) for c in shown["conflict_details"]))
    assert projections[0] == projections[1]
    conflict_rows=[json.loads(line) for line in (fixtures/"conflict.jsonl").read_text().splitlines()]
    store=OutcomeStore(tmp_path/"counter")
    conflict_file=tmp_path/"conflict.jsonl"; conflict_digest=_write(conflict_file, conflict_rows)
    assert store.import_file(conflict_file,expected_sha256=conflict_digest,repo="sandbox/hippo")["conflicts"] >= 1
    unrelated=_row("outcome-66666666666666666666","shipped")
    unrelated["repo"]="sandbox/hippo"
    unrelated_file=tmp_path/"unrelated.jsonl"; unrelated_digest=_write(unrelated_file,[unrelated])
    report=store.import_file(unrelated_file,expected_sha256=unrelated_digest,repo="sandbox/hippo")
    assert report["valid"] == 1 and report["conflicts"] == 0

@pytest.mark.parametrize("fault", ["fork", "content"])
def test_lineage_fault_propagates_through_pending_intermediate_in_any_order(tmp_path, fault):
    a=_row("outcome-11111111111111111111","shipped")
    b=_row("outcome-22222222222222222222","rolled_back",supersedes_outcome_id=a["outcome_id"])
    c=_row("outcome-33333333333333333333","rolled_back",supersedes_outcome_id=b["outcome_id"])
    if fault=="fork":
        tails=[_row("outcome-44444444444444444444","rolled_back",supersedes_outcome_id=c["outcome_id"]),
               _row("outcome-55555555555555555555","rolled_back",supersedes_outcome_id=c["outcome_id"])]
    else:
        altered=dict(c); altered["work_id"]="conflicting-work"; tails=[altered]
    projections=[]
    for index, ordered in enumerate(([b,c,a,*tails],[a,b,c,*tails])):
        store=OutcomeStore(tmp_path/f"{fault}-{index}")
        for pos,row in enumerate(ordered):
            path=tmp_path/f"{fault}-{index}-{pos}.jsonl"; digest=_write(path,[row])
            store.import_file(path,expected_sha256=digest,repo="hamanpaul/demo")
        shown=store.show()
        projections.append(({x["outcome_id"] for x in shown["effective"]},{x["outcome_id"] for x in shown["valid"]}))
    assert projections[0]==projections[1]==(set(),set())

def test_cli_cycle_fixture_import_has_no_effective_outcomes(tmp_path):
    import subprocess,sys
    fixture=FIXTURE.parent/"cycle.jsonl"; digest=hashlib.sha256(fixture.read_bytes()).hexdigest()
    proc=subprocess.run([sys.executable,"-m","paulsha_hippo.cli","outcome","import","--file",str(fixture),"--sha256",digest,"--repo","sandbox/hippo","--memory-root",str(tmp_path)],capture_output=True,text=True)
    assert proc.returncode==0,proc.stderr
    shown=subprocess.run([sys.executable,"-m","paulsha_hippo.cli","outcome","show","--memory-root",str(tmp_path)],capture_output=True,text=True)
    assert shown.returncode==0,shown.stderr
    assert json.loads(shown.stdout)["effective"]==[]

def test_rolled_back_requires_predecessor(tmp_path):
    bad=_row("outcome-44444444444444444444","rolled_back")
    file=tmp_path/"bad-rollback.jsonl"; digest=_write(file,[bad]); store=OutcomeStore(tmp_path/"memory")
    result=store.import_file(file,expected_sha256=digest,repo="hamanpaul/demo")
    assert result["valid"]==0 and store.show()["effective"]==[]

def test_locked_producer_fixture_cli_import_and_exact_resend(tmp_path):
    import subprocess,sys
    fixture=Path(__file__).parent/"fixtures"/"outcomes"/"locked-producer.jsonl"
    raw=fixture.read_bytes(); digest=hashlib.sha256(raw).hexdigest()
    assert digest == "1c76599dfd3e005980d3d5ccac9b5e40b36e1c0566dc81831a22628e31e4a45b"
    memory=tmp_path/"locked-memory"
    command=[sys.executable,"-m","paulsha_hippo.cli","outcome","import","--file",str(fixture),"--sha256",digest,"--repo","sandbox/hippo","--memory-root",str(memory)]
    first=subprocess.run(command,capture_output=True,text=True)
    second=subprocess.run(command,capture_output=True,text=True)
    assert first.returncode == 0 and second.returncode == 0
    first_report=json.loads(first.stdout); second_report=json.loads(second.stdout)
    assert first_report["total_input"] == 3 and first_report["valid"] == 2 and first_report["duplicates"] == 1
    assert second_report["duplicates"] == 3
    shown=OutcomeStore(memory).show(repo="sandbox/hippo")
    assert len(shown["sources"]) == 2
