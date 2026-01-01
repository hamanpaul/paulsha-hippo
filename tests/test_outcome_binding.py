from copy import deepcopy
import hashlib
from pathlib import Path

from paulsha_hippo.outcome_binding import bind_outcome
from paulsha_hippo.outcome_import import ValidatedOutcome

def verifier(_source, evidence):
    # This fixture is locked independently of caller-supplied evidence.
    return evidence == strong_evidence()


def source():
    record = {
        "schema": "cortex/engineering-outcome/v1", "schema_version": 1,
        "outcome_id": "outcome-0123456789abcdefabcd", "emitted_at": "2026-12-15T12:10:00Z",
        "repo": "hamanpaul/demo", "work_id": "work-1",
        "workflow_run_id": "workflow-0123456789abcdefabcd",
        "jobs": [{"job_id": "job-1", "card": None, "persona": "builder", "workflow_phase": "build"}],
        "candidate": {"commit": "a" * 40}, "verification": {"result": "pass"},
        "review": {"result": "pass"}, "outcome": "shipped", "reason_code": None,
        "execution_provenance": {"worktree_root": None, "time_window": {"started_at": "2026-12-15T11:00:00Z", "observed_at": "2026-12-15T12:00:00Z"}, "session_refs": ["same-name"], "correlation_confidence": "weak"},
        "slice_id": "note-1", "supersedes_outcome_id": None,
    }
    canonical = __import__("hashlib").sha256(__import__("json").dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return ValidatedOutcome(1, "a" * 64, canonical, record["schema"], 1, record["repo"], record["outcome_id"], record, "1.0.17", "f"*64, canonical)


def strong_evidence():
    return {
        "repo": "hamanpaul/demo", "outcome_id": "outcome-0123456789abcdefabcd", "canonical_sha256": source().canonical_sha256, "work_id": "work-1", "run_id": "workflow-0123456789abcdefabcd", "job_id": "job-1",
        "attempt": 1, "task_id": "task-1", "tool": "codex", "session_id": "same-name",
        "manifest": {"authorized": True, "repo": "hamanpaul/demo", "note_id": "note-1", "content_hash": "c" * 64},
        "content_hash": "c" * 64, "observed_at": "2026-12-15T12:00:00Z",
        "adoption": {"returned_at": "2026-12-15T12:01:00Z", "applied_at": "2026-12-15T12:02:00Z", "action_id": "act-1", "verified_at": "2026-12-15T12:03:00Z", "verification": "passed"},
        "manifest_version": 1, "proof": True, "candidate_count": 1,
    }


def test_weak_never_binds():
    weak = bind_outcome(source(), {"session_id": "same-name"})
    assert weak["status"] == "partial"
    assert "weak_evidence" in weak["reason_codes"]
    cases = [
        {"session_id": "same-name", "task_id": "task-1"},
        {"session_id": "same-name", "slice_id": "note-1"},
        {"session_id": "same-name", "run_id": "workflow-0123456789abcdefabcd", "job_id": "job-1"},
        {**strong_evidence(), "repo": "other/project"},
        {**strong_evidence(), "content_hash": "d" * 64},
        {"trust_source": "self-reported", **{k: v for k, v in strong_evidence().items() if k != "trust_source"}},
    ]
    for evidence in cases:
        assert bind_outcome(source(), evidence)["status"] != "bound"


def test_complete_synthetic_chain_can_bind_but_is_marked_synthetic():
    proposal = bind_outcome(source(), strong_evidence(), fixture_verifier=verifier)
    assert proposal["schema"] == "hippo/outcome-binding/v1"
    assert proposal["status"] == "bound"
    assert proposal["synthetic"] is True
    assert proposal["decision"] == "no_op"
    assert proposal["action_id"] == "act-1"


def test_failed_or_rejected_outcomes_do_not_bind():
    for status, review, verification in (("failed", "pass", "pass"), ("shipped", "rejected", "pass"), ("shipped", "pass", "fail")):
        item = source()
        rec = deepcopy(item.record)
        rec["outcome"] = status
        rec["review"]["result"] = review
        rec["verification"]["result"] = verification
        import hashlib, json
        digest = hashlib.sha256(json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        item = ValidatedOutcome(item.line_number, item.input_sha256, digest, item.schema, item.schema_version, item.repo, item.outcome_id, rec, "1.0.17", "f"*64, digest)
        assert bind_outcome(item, strong_evidence(), fixture_verifier=verifier)["status"] != "bound"

def test_real_import_projection_is_partial_and_only_injected_verifier_binds(tmp_path):
    from paulsha_hippo.outcome_import import iter_outcomes
    path = Path(__file__).parent / "fixtures/outcomes/contract.jsonl"
    raw = path.read_bytes()
    imported = list(iter_outcomes(path, expected_sha256=hashlib.sha256(raw).hexdigest(), repo="sandbox/hippo"))[0]
    assert imported.record["execution_provenance"].get("worktree_root") is None
    proposal = bind_outcome(imported, {})
    assert proposal["status"] == "partial"
    assert proposal["reason_codes"] != ["source_digest_invalid"]
    assert bind_outcome(source(), strong_evidence())["status"] != "bound"

def test_real_import_full_digest_changes_with_unprojected_root(tmp_path):
    from paulsha_hippo.outcome_import import iter_outcomes
    import json
    base = source().record
    first = deepcopy(base); second = deepcopy(base)
    first["execution_provenance"]["worktree_root"] = "/tmp/a"
    second["execution_provenance"]["worktree_root"] = "/tmp/b"
    path = tmp_path / "two.jsonl"
    path.write_text(json.dumps(first)+"\n"+json.dumps(second)+"\n")
    rows = list(iter_outcomes(path, expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), repo="hamanpaul/demo"))
    assert rows[0].canonical_sha256 != rows[1].canonical_sha256
    assert bind_outcome(rows[0], {})["status"] == "partial"

def test_binding_guards_and_conflict_precedence():
    assert bind_outcome(None, {})["status"] == "unbound"
    assert bind_outcome({"review":None}, {})["status"] == "unbound"
    forged = strong_evidence()
    assert bind_outcome(source(), forged)["status"] != "bound"
    conflict = {"work_id": "other-work", "candidate_count": 3}
    proposal = bind_outcome(source(), conflict, fixture_verifier=verifier)
    assert proposal["status"] == "unbound"
    proposal = bind_outcome(source(), {"session_id": "same-name"})
    assert proposal["status"] == "partial"
    assert proposal["candidate_count"] == 1
    assert "attempt" in proposal["missing_fields"]
    for invalid in ({**strong_evidence(), "delivery_mode":"inline"},
                    {**strong_evidence(), "read_only":True},
                    {**strong_evidence(), "manifest":{"authorized":True,"repo":"other/project","note_id":"n","content_hash":"c"*64}},
                    {**strong_evidence(), "adoption":{"returned_at":"2026-12-15T12:11:00Z","applied_at":"2026-12-15T12:12:00Z","verified_at":"2026-12-15T12:13:00Z","action_id":"a","verification":"passed"}}):
        assert bind_outcome(source(), invalid)["status"] == "unbound"

def test_injected_verifier_rejects_any_evidence_mutation():
    evidence = strong_evidence()
    evidence["attempt"] = 2
    proposal = bind_outcome(source(), evidence, fixture_verifier=verifier)
    assert proposal["status"] != "bound"

def test_iterated_producer_object_binds_only_against_locked_independent_fixture():
    import hashlib
    from pathlib import Path
    from paulsha_hippo.outcome_import import iter_outcomes
    path = Path(__file__).parent / "fixtures/outcomes/contract.jsonl"
    raw = path.read_bytes()
    row = list(iter_outcomes(path, expected_sha256=hashlib.sha256(raw).hexdigest(), repo="sandbox/hippo"))[0]
    expected = {
        "repo":"sandbox/hippo", "outcome_id":"outcome-9c5707f458343eadd0b4",
        "canonical_sha256":"3ed0de99a2bf0503c56556deafeefb487578daa850b061a7632df1ccea1f0e7a",
        "work_id":"work-1", "run_id":"workflow-4e65d3fbe8ad6535681b", "job_id":"j-1",
        "attempt":1, "task_id":"task-locked", "tool":"codex", "session_id":"opaque-weak-session-no-strong-binding",
        "manifest":{"authorized":True,"repo":"sandbox/hippo","note_id":"note-locked","content_hash":"c"*64},
        "content_hash":"c"*64, "observed_at":"2026-11-01T07:59:00Z",
            "adoption":{"returned_at":"2026-11-01T08:00:00Z","applied_at":"2026-11-01T08:01:00Z","action_id":"action-locked","verified_at":"2026-11-01T08:02:00Z","verification":"passed"},
        "manifest_version":1, "proof":True, "candidate_count":1,
    }
    def locked_verifier(actual_source, actual_evidence):
        return (actual_source.get("outcome_id") == "outcome-9c5707f458343eadd0b4"
                and actual_source.get("workflow_run_id") == "workflow-4e65d3fbe8ad6535681b"
                and actual_source.get("work_id") == "work-1"
                and actual_evidence == expected)
    assert bind_outcome(row, expected)["status"] != "bound"
    proposal = bind_outcome(row, expected, fixture_verifier=locked_verifier)
    assert proposal["status"] == "bound"
    assert proposal["synthetic"] is True
    assert proposal["note_id"] == "note-locked"
    changed = {**expected, "attempt":2}
    assert bind_outcome(row, changed, fixture_verifier=locked_verifier)["status"] != "bound"

def test_real_projection_tampering_is_rejected():
    import hashlib
    from pathlib import Path
    from paulsha_hippo.outcome_import import iter_outcomes
    path=Path(__file__).parent/"fixtures/outcomes/contract.jsonl"; raw=path.read_bytes()
    row=list(iter_outcomes(path,expected_sha256=hashlib.sha256(raw).hexdigest(),repo="sandbox/hippo"))[0]
    row.record["work_id"]="tampered"
    result=bind_outcome(row,{})
    assert result["status"]=="unbound" and "source_digest_invalid" in result["reason_codes"]

def test_repair_timestamp_precedence_and_evidence_sanitization():
    valid=strong_evidence()
    bad={**valid,"adoption":{**valid["adoption"],"returned_at":"2026-12-15T12:03:00Z","applied_at":"2026-12-15T12:02:00Z"}}
    bad.pop("attempt")
    assert bind_outcome(source(),bad,fixture_verifier=lambda *_: True)["status"]=="unbound"
    for mutation in (
        {"manifest_version":True},
        {"manifest":{"authorized":True,"repo":"hamanpaul/demo","note_id":"   ","content_hash":"c"*64}},
        {"adoption":{**valid["adoption"],"action_id":"   "}},
        {"candidate_count":"secret-count"},
    ):
        changed={**valid,**mutation}
        proposal=bind_outcome(source(),changed,fixture_verifier=lambda *_: True)
        assert proposal["status"]!="bound"
        assert type(proposal["candidate_count"]) is int and proposal["candidate_count"]>=0

def test_synthetic_evidence_required_fields_and_ambiguity_fail_closed():
    valid=strong_evidence()
    for key in ("attempt","tool","job_id","task_id","session_id","manifest_version","proof","repo","work_id","run_id","outcome_id","canonical_sha256","content_hash"):
        changed=dict(valid); changed.pop(key)
        assert bind_outcome(source(),changed,fixture_verifier=lambda *_: True)["status"]!="bound", key
    assert bind_outcome(source(),{**valid,"candidate_count":2},fixture_verifier=lambda *_: True)["status"]=="partial"
    conflict=bind_outcome(source(),{**valid,"candidate_count":2,"work_id":"wrong"},fixture_verifier=lambda *_: True)
    assert conflict["status"]=="unbound"

def test_accepting_verifier_still_requires_every_attribution_field():
    valid=strong_evidence()
    omissions=("attempt","tool","job_id","task_id","session_id","manifest_version","proof","repo","work_id","run_id","outcome_id","canonical_sha256","content_hash","observed_at","candidate_count")
    for key in omissions:
        changed=dict(valid); changed.pop(key)
        assert bind_outcome(source(),changed,fixture_verifier=lambda *_: True)["status"]!="bound", key
    for parent,key in (("manifest","authorized"),("manifest","note_id"),("manifest","content_hash"),
                       ("adoption","returned_at"),("adoption","applied_at"),("adoption","verified_at"),
                       ("adoption","verification"),("adoption","action_id")):
        changed=deepcopy(valid); changed[parent].pop(key)
        assert bind_outcome(source(),changed,fixture_verifier=lambda *_: True)["status"]!="bound", (parent,key)

def test_candidate_ambiguity_and_timestamp_boundaries():
    valid=strong_evidence()
    assert bind_outcome(source(),{**valid,"candidate_count":2},fixture_verifier=lambda *_: True)["status"]=="partial"
    for adoption in (
        {**valid["adoption"],"returned_at":"2026-12-15T12:03:00Z","applied_at":"2026-12-15T12:02:00Z"},
        {**valid["adoption"],"verified_at":"2026-12-15T12:11:00Z"},
    ):
        assert bind_outcome(source(),{**valid,"adoption":adoption,"attempt":None},fixture_verifier=lambda *_: True)["status"]=="unbound"
    assert bind_outcome(source(),{**valid,"observed_at":"2026-12-15T10:59:00Z"},fixture_verifier=lambda *_: True)["status"]=="unbound"
    assert bind_outcome(source(),{**valid,"adoption":{**valid["adoption"],"applied_at":"2026-12-15T12:00:00Z"}},fixture_verifier=None)["status"]=="unbound"
    assert bind_outcome(source(),{**valid,"observed_at":"2026-12-15T12:01:00Z","adoption":{"returned_at":"2026-12-15T12:00:00Z"}},fixture_verifier=None)["status"]=="unbound"
    assert bind_outcome(source(),{**valid,"adoption":{**valid["adoption"],"verification":"failed"}},fixture_verifier=lambda *_: True)["status"]=="unbound"
    omitted_applied={"returned_at":"2026-12-15T12:03:00Z","verified_at":"2026-12-15T12:03:00Z","action_id":"act-1","verification":"passed"}
    assert bind_outcome(source(),{**valid,"adoption":omitted_applied},fixture_verifier=lambda *_: True)["reason_codes"] == ["invalid_evidence_order"]

def test_accepting_verifier_required_field_mutations_cannot_bind():
    valid=strong_evidence()
    mutations=(
        {"repo":"other/repo"},{"work_id":"other-work"},{"run_id":"workflow-"+"0"*20},
        {"outcome_id":"outcome-"+"0"*20},{"canonical_sha256":"0"*64},{"job_id":"missing-job"},
        {"session_id":"missing-session"},{"content_hash":"0"*64},
        {"manifest":{"authorized":False,"repo":"hamanpaul/demo","note_id":"note-locked","content_hash":"c"*64}},
        {"adoption":{**valid["adoption"],"verification":"failed"}},
    )
    for mutation in mutations:
        changed={**valid,**mutation}
        assert bind_outcome(source(),changed,fixture_verifier=lambda *_: True)["status"]!="bound", mutation
