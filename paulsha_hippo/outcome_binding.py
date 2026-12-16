"""Fail-closed outcome-to-memory evidence binding."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _time(value):
    if not isinstance(value, str):
        raise ValueError
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError
    return parsed


def _proposal(record, evidence, *, status, reasons, note_id=None, action_id=None, synthetic=False, evidence_sha256=(), trust_source=None, fingerprint=None, candidate_count=0, missing_fields=()):
    source = record.record if hasattr(record, "record") else record
    if not isinstance(source, dict):
        source = {}
    locator = {
        "schema": source.get("schema"), "repo": source.get("repo"),
        "outcome_id": source.get("outcome_id"),
        "canonical_sha256": getattr(record, "canonical_sha256", _digest(source)),
    }
    proposal = {
        "schema": "hippo/outcome-binding/v1",
        "binding_id": _digest({"source": locator, "evidence": sorted(set(evidence_sha256)), "status": status, "trust_source": trust_source, "fingerprint": fingerprint}),
        "source": locator, "status": status,
        "evidence_sha256": sorted(set(evidence_sha256)),
        "adoption": {"returned_at": None, "applied_at": None, "verified_at": None},
        "execution_outcome": source.get("outcome"),
        "reason_codes": sorted(set(reasons)), "supersedes_outcome_id": source.get("supersedes_outcome_id"),
        "decision": "no_op", "synthetic": bool(synthetic),
        "note_id": note_id, "action_id": action_id,
        "trust_source": trust_source, "config_fingerprint": fingerprint,
        "candidate_count": candidate_count, "missing_fields": sorted(set(missing_fields)),
    }
    if status == "bound":
        adoption = evidence["adoption"]
        proposal["adoption"] = {k: adoption[k] for k in ("returned_at", "applied_at", "verified_at")}
    return proposal


def bind_outcome(record, evidence, *, fixture_verifier=None):
    """Produce an attribution proposal; only injected synthetic verifier evidence can bind."""
    source = record.record if hasattr(record, "record") else record
    if not isinstance(source, dict) or not isinstance(evidence, dict):
        return _proposal(record, {}, status="unbound", reasons=["invalid_input"])
    if (not isinstance(source.get("review"), dict) or not isinstance(source.get("verification"), dict)
            or not isinstance(source.get("execution_provenance"), dict)
            or not isinstance(source.get("jobs"), list)):
        return _proposal(record, {}, status="unbound", reasons=["invalid_input"])
    try:
        actual_source_sha = _digest(source)
        evidence_sha = [_digest(evidence)] if evidence else []
    except (TypeError, ValueError):
        return _proposal(record, {}, status="unbound", reasons=["invalid_input"])
    validated = hasattr(record, "canonical_sha256")
    source_sha = getattr(record, "canonical_sha256", None) if validated else actual_source_sha
    if validated and (not isinstance(getattr(record, "projection_sha256", None), str)
                      or getattr(record, "projection_sha256", None) != actual_source_sha):
        return _proposal(record, evidence, status="unbound", reasons=["source_digest_invalid"], evidence_sha256=evidence_sha)
    if source.get("schema") != "cortex/engineering-outcome/v1" or type(source.get("schema_version")) is not int or source.get("schema_version") != 1:
        return _proposal(record, evidence, status="unbound", reasons=["unsupported_schema"], evidence_sha256=evidence_sha)
    try:
        from .policy.loader import load_policy
        policy = load_policy(override_path=None)
        fingerprint = policy.effective_policy_hash
    except Exception:
        return _proposal(record, evidence, status="unbound", reasons=["policy_unavailable"], evidence_sha256=evidence_sha)
    trust_source = None
    if validated and (not isinstance(source_sha, str) or len(source_sha) != 64 or any(c not in "0123456789abcdef" for c in source_sha)):
        return _proposal(record, evidence, status="unbound", reasons=["source_digest_invalid"], evidence_sha256=evidence_sha, trust_source=trust_source, fingerprint=fingerprint)
    if not isinstance(source.get("repo"), str) or evidence.get("repo") not in (None, source.get("repo")):
        return _proposal(record, evidence, status="unbound", reasons=["project_mismatch"], evidence_sha256=evidence_sha, trust_source=trust_source, fingerprint=fingerprint)
    if source.get("outcome") != "shipped":
        return _proposal(record, evidence, status="unbound", reasons=["outcome_not_shipped"], evidence_sha256=evidence_sha, trust_source=trust_source, fingerprint=fingerprint)
    if source.get("review", {}).get("result") != "pass" or source.get("verification", {}).get("result") != "pass":
        return _proposal(record, evidence, status="unbound", reasons=["source_review_or_verification_failed"], evidence_sha256=evidence_sha, trust_source=trust_source, fingerprint=fingerprint)
    explicit_conflicts = []
    if "work_id" in evidence and evidence.get("work_id") != source.get("work_id"):
        explicit_conflicts.append("work_mismatch")
    if "run_id" in evidence and evidence.get("run_id") != source.get("workflow_run_id"):
        explicit_conflicts.append("source_digest_mismatch")
    if "outcome_id" in evidence and evidence.get("outcome_id") != source.get("outcome_id"):
        explicit_conflicts.append("source_digest_mismatch")
    if "canonical_sha256" in evidence and evidence.get("canonical_sha256") != source_sha:
        explicit_conflicts.append("source_digest_mismatch")
    if "session_id" in evidence and evidence.get("session_id") not in source.get("execution_provenance", {}).get("session_refs", []):
        explicit_conflicts.append("session_mismatch")
    if "job_id" in evidence and not any(isinstance(job, dict) and job.get("job_id") == evidence["job_id"] for job in source.get("jobs", [])):
        explicit_conflicts.append("job_mismatch")
    manifest = evidence.get("manifest")
    if isinstance(manifest, dict):
        if manifest.get("repo") not in (None, source.get("repo")): explicit_conflicts.append("project_mismatch")
        if evidence.get("content_hash") is not None and manifest.get("content_hash") not in (None, evidence.get("content_hash")): explicit_conflicts.append("manifest_invalid")
    if evidence.get("delivery_mode") == "inline" or evidence.get("read_only") is True:
        explicit_conflicts.append("delivery_not_actionable")
    adoption = evidence.get("adoption")
    if isinstance(adoption, dict) and adoption.get("verification") in ("failed", "fail", "rejected"):
        explicit_conflicts.append("adoption_verification_failed")
    try:
        emitted = _time(source.get("emitted_at"))
        window = source.get("execution_provenance", {}).get("time_window", {})
        observed = _time(evidence["observed_at"]) if "observed_at" in evidence else None
        if observed is not None:
            started = _time(window["started_at"])
            if observed < started or observed > emitted:
                explicit_conflicts.append("invalid_evidence_order")
        supplied = []
        for key in ("returned_at", "applied_at", "verified_at"):
            if isinstance(adoption, dict) and key in adoption:
                supplied.append((key, _time(adoption[key])))
        if supplied and any(value > emitted for _, value in supplied):
            explicit_conflicts.append("invalid_evidence_order")
        if observed is not None and supplied and observed > supplied[0][1]:
            explicit_conflicts.append("invalid_evidence_order")
        for (left_key, left), (right_key, right) in zip(supplied, supplied[1:]):
            if (left >= right if (left_key, right_key) == ("returned_at", "applied_at") else left > right):
                explicit_conflicts.append("invalid_evidence_order")
    except (ValueError, TypeError, KeyError):
        explicit_conflicts.append("invalid_evidence_time")
    if explicit_conflicts:
        return _proposal(record, evidence, status="unbound", reasons=explicit_conflicts, evidence_sha256=evidence_sha, trust_source=trust_source, fingerprint=fingerprint)
    verifier_ok = False
    if fixture_verifier is not None:
        try:
            verifier_ok = fixture_verifier(source, evidence) is True
        except Exception:
            verifier_ok = False
    if verifier_ok:
        trust_source = "injected-fixture-verifier"
    if not verifier_ok:
        if evidence.get("session_id") or evidence.get("task_id") or evidence.get("slice_id") or source.get("execution_provenance", {}).get("session_refs"):
            required_fields = {"repo", "run_id", "job_id", "attempt", "task_id", "tool", "session_id", "outcome_id", "canonical_sha256", "work_id", "manifest", "content_hash", "observed_at", "adoption"}
            supplied = required_fields.intersection(evidence)
            return _proposal(record, evidence, status="partial", reasons=["weak_evidence"], evidence_sha256=evidence_sha, trust_source=trust_source, fingerprint=fingerprint, candidate_count=max(1, evidence.get("candidate_count", 1)) if type(evidence.get("candidate_count", 1)) is int else 1, missing_fields=required_fields-supplied)
        return _proposal(record, evidence, status="unbound", reasons=["no_trusted_evidence"], evidence_sha256=evidence_sha, trust_source=trust_source, fingerprint=fingerprint)
    required = {"repo", "run_id", "job_id", "attempt", "task_id", "tool", "session_id", "outcome_id", "canonical_sha256", "work_id", "manifest", "content_hash", "observed_at", "adoption"}
    reasons = []
    if required - evidence.keys():
        reasons.append("missing_attribution_evidence")
    if type(evidence.get("manifest_version")) is not int or evidence.get("manifest_version") != 1 or evidence.get("proof") is not True:
        reasons.append("proof_or_version_missing")
    if evidence.get("repo") != source.get("repo"):
        reasons.append("project_mismatch")
    if evidence.get("run_id") != source.get("workflow_run_id") or evidence.get("outcome_id") != source.get("outcome_id") or evidence.get("canonical_sha256") != source_sha:
        reasons.append("source_digest_mismatch")
    if evidence.get("work_id") != source.get("work_id"):
        reasons.append("work_mismatch")
    for name in ("task_id", "tool", "session_id", "content_hash"):
        if not isinstance(evidence.get(name), str) or not evidence[name].strip():
            reasons.append("invalid_" + name)
    if evidence.get("session_id") not in source.get("execution_provenance", {}).get("session_refs", []):
        reasons.append("session_mismatch")
    if evidence.get("delivery_mode") == "inline" or evidence.get("read_only") is True:
        reasons.append("delivery_not_actionable")
    jobs = source.get("jobs", [])
    if not isinstance(evidence.get("job_id"), str) or not any(isinstance(job, dict) and job.get("job_id") == evidence["job_id"] for job in jobs):
        reasons.append("job_mismatch")
    if type(evidence.get("attempt")) is not int or evidence["attempt"] < 1:
        reasons.append("attempt_missing")
    manifest = evidence.get("manifest")
    if not isinstance(manifest, dict) or manifest.get("authorized") is not True or manifest.get("repo") != source.get("repo") or not isinstance(manifest.get("note_id"), str) or not manifest.get("note_id", "").strip() or manifest.get("content_hash") != evidence.get("content_hash"):
        reasons.append("manifest_invalid")
    adoption = evidence.get("adoption")
    if not isinstance(adoption, dict) or not {"returned_at", "applied_at", "action_id", "verified_at", "verification"} <= adoption.keys() or adoption.get("verification") != "passed" or not isinstance(adoption.get("action_id"), str) or not adoption.get("action_id", "").strip():
        reasons.append("adoption_or_verification_missing")
    if type(evidence.get("candidate_count")) is not int or evidence.get("candidate_count") != 1:
        reasons.append("ambiguous_candidates")
    try:
        if isinstance(adoption, dict) and all(k in adoption for k in ("returned_at", "applied_at", "verified_at")) and "observed_at" in evidence:
            ordered = [_time(evidence["observed_at"]), _time(adoption["returned_at"]), _time(adoption["applied_at"]), _time(adoption["verified_at"])]
            window = source.get("execution_provenance", {}).get("time_window", {})
            emitted = _time(source.get("emitted_at"))
            if not (ordered[0] <= ordered[1] < ordered[2] <= ordered[3]) or ordered[0] < _time(window["started_at"]) or ordered[0] > emitted or any(t > emitted for t in ordered[1:]):
                reasons.append("invalid_evidence_order")
    except (ValueError, TypeError, KeyError):
        reasons.append("invalid_evidence_time")
    if reasons:
        conflict_reasons = {"project_mismatch", "source_digest_mismatch", "work_mismatch", "session_mismatch", "job_mismatch", "manifest_invalid", "invalid_evidence_time", "invalid_evidence_order", "delivery_not_actionable"}
        conflict_reasons.add("work_mismatch")
        status = "unbound" if conflict_reasons.intersection(reasons) else "partial"
        candidates=evidence.get("candidate_count", 0)
        if type(candidates) is not int or candidates < 0: candidates=0
        return _proposal(record, evidence, status=status, reasons=reasons, synthetic=True, evidence_sha256=evidence_sha, trust_source=trust_source, fingerprint=fingerprint, candidate_count=candidates, missing_fields=required-evidence.keys())
    return _proposal(record, evidence, status="bound", reasons=["synthetic_evidence"], note_id=manifest["note_id"], action_id=adoption["action_id"], synthetic=True, evidence_sha256=evidence_sha, trust_source=trust_source, fingerprint=fingerprint)
