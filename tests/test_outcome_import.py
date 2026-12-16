import hashlib
import json
from pathlib import Path

import pytest

from paulsha_hippo.outcome_import import ImportIssue, iter_outcomes

FIXTURES = Path(__file__).parent / "fixtures" / "outcomes"


def record(outcome_id="outcome-0123456789abcdefabcd", outcome="shipped"):
    return {
        "schema": "cortex/engineering-outcome/v1",
        "schema_version": 1,
        "outcome_id": outcome_id,
        "emitted_at": "2026-12-15T12:00:00Z",
        "repo": "hamanpaul/demo",
        "work_id": "work-1",
        "workflow_run_id": "workflow-0123456789abcdefabcd",
        "jobs": [{"job_id": "job-1", "card": None, "persona": "builder", "workflow_phase": "build"}],
        "candidate": {"commit": "a" * 40},
        "verification": {"result": "pass"},
        "review": {"result": "pass"},
        "outcome": outcome,
        "reason_code": None,
        "execution_provenance": {
            "worktree_root": None,
            "time_window": {"started_at": "2026-12-15T11:00:00Z", "observed_at": "2026-12-15T12:00:00Z"},
            "session_refs": ["synthetic-session"],
            "correlation_confidence": "weak",
        },
        "slice_id": None,
        "supersedes_outcome_id": None,
    }


def _run(tmp_path, raw, *, repo="hamanpaul/demo", expected=None):
    path = tmp_path / "input.jsonl"
    path.write_bytes(raw)
    digest = expected or hashlib.sha256(raw).hexdigest()
    return list(iter_outcomes(path, expected_sha256=digest, repo=repo))


def test_shipped_and_abandoned_historical_shapes():
    rows = [json.loads(line) for line in (FIXTURES / "historical.jsonl").read_text().splitlines()]
    raw = (FIXTURES / "historical.jsonl").read_bytes()
    got = list(iter_outcomes(FIXTURES / "historical.jsonl", expected_sha256=hashlib.sha256(raw).hexdigest(), repo="sandbox/hippo"))
    assert len(got) == len(rows) == 2
    assert [item.record["outcome"] for item in got] == ["shipped", "abandoned"]


def test_v1_state_and_invalid_fixture_matrix():
    for name, repo, expected in (("states.jsonl","sandbox/hippo",["failed","rejected","rolled_back"]),
                                 ("invalid.jsonl","sandbox/hippo",["duplicate_key","unsupported_schema","sensitive_field"])):
        path=FIXTURES/name; raw=path.read_bytes()
        rows=list(iter_outcomes(path,expected_sha256=hashlib.sha256(raw).hexdigest(),repo=repo))
        if name=="states.jsonl":
            assert [x.record["outcome"] for x in rows]==expected
        else:
            assert [x.reason_code for x in rows]==expected
            assert "synthetic-secret" not in repr(rows)
    assert all(item.policy_version and len(item.effective_policy_hash)==64 for item in iter_outcomes(
        FIXTURES/"historical.jsonl",expected_sha256=hashlib.sha256((FIXTURES/"historical.jsonl").read_bytes()).hexdigest(),repo="sandbox/hippo"))
    projected = next(iter_outcomes(FIXTURES/"historical.jsonl", expected_sha256=hashlib.sha256((FIXTURES/"historical.jsonl").read_bytes()).hexdigest(), repo="sandbox/hippo"))
    assert len(projected.projection_sha256) == 64


def test_reject_invalid_record(tmp_path):
    valid = record()
    duplicate_key = b'{"schema":"x","schema":"y"}\n'
    cases = [
        (duplicate_key, "duplicate_key"),
        (json.dumps({**valid, "repo": "other/project"}).encode() + b"\n", "repo_mismatch"),
        (json.dumps({**valid, "schema": "future/v9"}).encode() + b"\n", "unsupported_schema"),
        (json.dumps({**valid, "private_token": "synthetic-secret"}).encode() + b"\n", "sensitive_field"),
        (json.dumps({**valid, "work_id": "ghp_" + "a" * 36}).encode() + b"\n", "sensitive_value"),
        (json.dumps({**valid, "outcome": {"status": "shipped"}}).encode() + b"\n", "unsupported_schema"),
        (b"x" * (1024 * 1024 + 1) + b"\n", "line_too_large"),
    ]
    for raw, reason in cases:
        outcomes = _run(tmp_path, raw)
        assert len(outcomes) == 1
        assert isinstance(outcomes[0], ImportIssue)
        assert outcomes[0].reason_code == reason
        assert "synthetic-secret" not in repr(outcomes[0])


def test_snapshot_digest_mismatch_is_batch_failure(tmp_path):
    raw = json.dumps(record()).encode() + b"\n"
    with pytest.raises(ValueError, match="snapshot"):
        _run(tmp_path, raw, expected="0" * 64)


def test_file_replaced_during_read_is_batch_failure(tmp_path, monkeypatch):
    import paulsha_hippo.outcome_import as importer
    raw = json.dumps(record()).encode() + b"\n"
    path = tmp_path / "input.jsonl"
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    original_read=importer.os.read
    changed=False
    def mutate_during_read(fd,size):
        nonlocal changed
        result=original_read(fd,size)
        if not changed:
            changed=True
            with path.open("ab") as stream: stream.write(b" ")
        return result
    monkeypatch.setattr(importer.os,"read",mutate_during_read)
    with pytest.raises(ValueError, match="snapshot"):
        list(iter_outcomes(path, expected_sha256=digest, repo="hamanpaul/demo"))


def test_snapshot_file_type_and_total_size_guards(tmp_path):
    target=tmp_path/"regular.jsonl"; raw=json.dumps(record()).encode()+b"\n"; target.write_bytes(raw)
    link=tmp_path/"link.jsonl"; link.symlink_to(target)
    with pytest.raises(OSError):
        list(iter_outcomes(link,expected_sha256=hashlib.sha256(raw).hexdigest(),repo="hamanpaul/demo"))
    fifo=tmp_path/"pipe.jsonl"; __import__("os").mkfifo(fifo)
    with pytest.raises(ValueError,match="regular file"):
        list(iter_outcomes(fifo,expected_sha256="0"*64,repo="hamanpaul/demo"))
    oversized=tmp_path/"oversized.jsonl"
    with oversized.open("wb") as stream: stream.truncate(64*1024*1024+1)
    with pytest.raises(ValueError,match="size limit"):
        list(iter_outcomes(oversized,expected_sha256="0"*64,repo="hamanpaul/demo"))


@pytest.mark.parametrize("schema_version",[True,"1",1.0])
def test_non_integer_schema_versions_are_quarantined(tmp_path,schema_version):
    row=record(); row["schema_version"]=schema_version
    result=_run(tmp_path,json.dumps(row).encode()+b"\n")
    assert isinstance(result[0],ImportIssue)


def test_nested_duplicate_keys_and_nonfinite_values_are_quarantined(tmp_path):
    row=json.dumps(record()).replace('"candidate": {"commit": "' + "a"*40 + '"}', '"candidate":{"x":1,"x":2}')
    result=_run(tmp_path,row.encode()+b"\n")
    assert result[0].reason_code=="duplicate_key"
    result=_run(tmp_path,b'{"schema_version":NaN}\n')
    assert result[0].reason_code=="non_finite_number"

def test_projection_strips_worktree_root_and_quarantines_log_secrets(tmp_path):
    row=record(); row["execution_provenance"]["worktree_root"]="/synthetic/private/root"
    raw=json.dumps(row).encode()+b"\n"
    parsed=_run(tmp_path,raw)[0]
    assert "worktree_root" not in parsed.record["execution_provenance"]
    assert "/synthetic/private/root" not in repr(parsed)
    row["execution_provenance"]["session_refs"]=["ghp_"+"s"*36]
    leaked=json.dumps(row).encode()+b"\n"
    issue=_run(tmp_path,leaked)[0]
    assert isinstance(issue,ImportIssue) and issue.reason_code=="sensitive_value"
    assert "ghp_" not in repr(issue)
