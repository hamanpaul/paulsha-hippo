"""Offline, snapshot-bound importer for engineering outcome JSONL exports."""
from __future__ import annotations
import hashlib, json, math, os, re, stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

SCHEMA = "cortex/engineering-outcome/v1"
MAX_LINE_BYTES = 1024 * 1024
_ID = re.compile(r"outcome-[0-9a-f]{20}\Z")
_RUN = re.compile(r"workflow-[0-9a-f]{20}\Z")
_ALLOWED_TOP = frozenset({"schema", "schema_version", "outcome_id", "emitted_at", "repo", "work_id", "workflow_run_id", "jobs", "candidate", "verification", "review", "outcome", "execution_provenance", "slice_id", "supersedes_outcome_id", "reason_code"})
_SENSITIVE = re.compile(r"(secret|token|password|credential|authorization|private|prompt|transcript|content|raw|email)", re.I)

@dataclass(frozen=True)
class ImportIssue:
    line_number: int
    input_sha256: str
    reason_code: str
    retry_ref: str

@dataclass(frozen=True)
class ValidatedOutcome:
    line_number: int
    input_sha256: str
    canonical_sha256: str
    schema: str
    schema_version: int
    repo: str
    outcome_id: str
    record: dict
    policy_version: str = ""
    effective_policy_hash: str = ""
    projection_sha256: str = ""

def _pairs_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result: raise ValueError("duplicate_key")
        result[key] = value
    return result

def _reject_constant(_value):
    raise ValueError("non_finite_number")

def _safe_tree(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or _SENSITIVE.search(key): raise ValueError("sensitive_field")
            _safe_tree(item)
    elif isinstance(value, list):
        for item in value: _safe_tree(item)
    elif isinstance(value, float) and not math.isfinite(value): raise ValueError("invalid_type")

def _text(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096: raise ValueError("invalid_type")
    return value

def _validate(obj, requested_repo):
    if not isinstance(obj, dict): raise ValueError("invalid_type")
    _safe_tree(obj)
    if set(obj) - _ALLOWED_TOP: raise ValueError("unsupported_field")
    required = _ALLOWED_TOP - {"slice_id", "supersedes_outcome_id", "reason_code"}
    if required - set(obj): raise ValueError("missing_field")
    if obj["schema"] != SCHEMA or type(obj["schema_version"]) is not int or obj["schema_version"] != 1: raise ValueError("unsupported_schema")
    if not isinstance(obj["outcome_id"], str) or not _ID.fullmatch(obj["outcome_id"]): raise ValueError("invalid_id")
    if not isinstance(obj["workflow_run_id"], str) or not _RUN.fullmatch(obj["workflow_run_id"]): raise ValueError("invalid_id")
    for field in ("emitted_at", "repo", "work_id"): _text(obj[field], field)
    if obj["repo"] != requested_repo: raise ValueError("repo_mismatch")
    if not isinstance(obj["jobs"], list) or any(not isinstance(job, dict) for job in obj["jobs"]): raise ValueError("invalid_type")
    for job in obj["jobs"]:
        if set(job) - {"job_id", "card", "persona", "workflow_phase"} or "job_id" not in job: raise ValueError("unsupported_field")
        _text(job["job_id"], "job_id")
        for field in ("card", "persona", "workflow_phase"):
            if job.get(field) is not None and not isinstance(job.get(field), str): raise ValueError("invalid_type")
    for field in ("candidate", "verification", "review", "execution_provenance"):
        if not isinstance(obj[field], dict): raise ValueError("invalid_type")
    if not isinstance(obj["outcome"], str) or obj["outcome"] not in {"shipped", "abandoned", "failed", "rejected", "rolled_back"}: raise ValueError("unsupported_schema")
    if obj.get("reason_code") is not None: _text(obj["reason_code"], "reason_code")
    provenance = obj["execution_provenance"]
    if set(provenance) != {"worktree_root", "time_window", "session_refs", "correlation_confidence"}: raise ValueError("unsupported_field")
    if provenance["worktree_root"] is not None and not isinstance(provenance["worktree_root"], str): raise ValueError("invalid_type")
    if provenance["correlation_confidence"] != "weak" or not isinstance(provenance["session_refs"], list) or any(not isinstance(x, str) for x in provenance["session_refs"]): raise ValueError("invalid_type")
    window = provenance["time_window"]
    if not isinstance(window, dict) or set(window) != {"started_at", "observed_at"} or any(v is not None and not isinstance(v, str) for v in window.values()): raise ValueError("invalid_type")
    if obj.get("slice_id") is not None: _text(obj["slice_id"], "slice_id")
    if obj.get("supersedes_outcome_id") is not None and (not isinstance(obj["supersedes_outcome_id"], str) or not _ID.fullmatch(obj["supersedes_outcome_id"])): raise ValueError("invalid_id")
    # Keep only the producer's identifiers and bounded, non-sensitive summaries.
    for field in ("candidate", "verification", "review"):
        value = obj[field]
        if any(not isinstance(k, str) or _SENSITIVE.search(k) for k in value): raise ValueError("sensitive_field")
    from .ledger.processing import redact_secret_text
    serialized = json.dumps(obj, ensure_ascii=False, allow_nan=False)
    if redact_secret_text(serialized) != serialized: raise ValueError("sensitive_value")
    return {
        **{k: obj[k] for k in ("schema", "schema_version", "outcome_id", "emitted_at", "repo", "work_id", "workflow_run_id", "outcome", "reason_code", "slice_id", "supersedes_outcome_id") if k in obj},
        "jobs": [{k: job.get(k) for k in ("job_id", "card", "persona", "workflow_phase")} for job in obj["jobs"]],
        "candidate": {k: value for k, value in obj["candidate"].items() if k in {"commit"} and isinstance(value, (str, int, bool, type(None)))},
        "verification": {k: value for k, value in obj["verification"].items() if k in {"result"} and isinstance(value, (str, int, bool, type(None)))},
        "review": {k: value for k, value in obj["review"].items() if k in {"result"} and isinstance(value, (str, int, bool, type(None)))},
        "execution_provenance": {"time_window": {k: window.get(k) for k in ("started_at", "observed_at")}, "session_refs": list(provenance["session_refs"]), "correlation_confidence": "weak"},
    }

def iter_outcomes(source, *, expected_sha256: str, repo: str) -> Iterator[ValidatedOutcome | ImportIssue]:
    """Read one verified regular-file snapshot; malformed rows become opaque issues."""
    path = Path(source)
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256): raise ValueError("invalid expected snapshot digest")
    if not isinstance(repo, str) or not repo.strip(): raise ValueError("invalid authorized repo")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode): raise ValueError("source must be a regular file")
        if before.st_size > 64 * 1024 * 1024: raise ValueError("source snapshot exceeds size limit")
        chunks = []
        while True:
            block = os.read(fd, 1024 * 1024)
            if not block: break
            chunks.append(block)
        after = os.fstat(fd)
        snapshot = b"".join(chunks)
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns): raise ValueError("source snapshot changed")
    finally: os.close(fd)
    if hashlib.sha256(snapshot).hexdigest() != expected_sha256: raise ValueError("source snapshot digest mismatch")
    for number, raw_line in enumerate(snapshot.splitlines(keepends=True), 1):
        raw = raw_line[:-1] if raw_line.endswith(b"\n") else raw_line
        row_digest = hashlib.sha256(raw).hexdigest()
        retry_ref = f"{expected_sha256}:{number}"
        if len(raw_line) > MAX_LINE_BYTES:
            yield ImportIssue(number, row_digest, "line_too_large", retry_ref); continue
        try:
            obj = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=_pairs_no_duplicates, parse_constant=_reject_constant)
            canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
            record = _validate(obj, repo)
            from .policy.loader import load_policy
            policy = load_policy(override_path=None)
            if (not isinstance(policy.policy_version, str) or not policy.policy_version
                    or not re.fullmatch(r"[0-9a-f]{64}", policy.effective_policy_hash or "")):
                raise ValueError("policy_unavailable")
            projection = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
            yield ValidatedOutcome(number, row_digest, hashlib.sha256(canonical).hexdigest(), SCHEMA, 1, repo, record["outcome_id"], record, policy.policy_version, policy.effective_policy_hash, hashlib.sha256(projection).hexdigest())
        except UnicodeDecodeError: reason = "invalid_encoding"
        except ValueError as exc:
            reason = str(exc) if str(exc) in {"duplicate_key", "unsupported_schema", "repo_mismatch", "sensitive_field", "sensitive_value", "unsupported_field", "missing_field", "invalid_type", "invalid_id", "non_finite_number", "policy_unavailable"} else "invalid_record"
        except (TypeError, json.JSONDecodeError): reason = "invalid_json"
        else: continue
        yield ImportIssue(number, row_digest, reason, retry_ref)
