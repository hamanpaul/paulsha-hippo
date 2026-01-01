"""Deterministic, synthetic/offline A/A-prime/B retrieval trial helpers.

Input is JSON-compatible mappings. No corpus, clock, ledger, or network is read here.
"""
from __future__ import annotations

import hashlib
import json
import datetime as dt
from collections import defaultdict
from typing import Any

LABELS = {"applicable", "irrelevant", "harmful", "insufficient"}
ARMS = ("A", "A-prime", "B")


def pack_deliveries(rows: list[dict[str, Any]], *, allowed_root: str,
                   header: str = "", hint: str = "", wire_limit: int = 4096) -> dict[str, Any]:
    """Apply #182's actual bounded packer and return its delivered IDs and drop audit."""
    from .retrieval import pack_shortlist_detailed

    report = pack_shortlist_detailed(
        rows[:3], header=header, hint=hint, redact=lambda text: text,
        encode=lambda text: text.encode("utf-8"), wire_limit=wire_limit,
        allowed_root=allowed_root,
    )
    return {"delivered": list(report.accepted_ids), "drop_reasons": dict(report.drop_reasons),
            "wire_bytes": len(report.wire_bytes), "context": report.rendered_context}


def replay_task(memory_root: Any, task: dict[str, Any], documents: dict[str, dict[str, Any]],
                a_candidates: list[str], *, boosts: dict[str, float] | None = None,
                boost_mode: str = "boosted", allowed_root: str,
                header: str = "", hint: str = "") -> dict[str, Any]:
    """Replay frozen A plus real A-prime/B retrieval and #182 packing on one index snapshot."""
    from .moc.search import CJK_REVISION, search_experiment

    query = str(task["query"])
    project = task.get("project")
    b_result = search_experiment(memory_root, query, project=project, revision=CJK_REVISION,
                                 boosts=boosts, boost_mode=boost_mode)
    # A-prime and B must see the same isolated snapshot and score controls.
    aprime_rows = b_result["original"]
    arms = {"A": list(a_candidates)[:12],
            "A-prime": [str(row["slice_id"]) for row in aprime_rows[:12]],
            "B": [str(row["slice_id"]) for row in b_result["candidates"][:12]]}
    result: dict[str, Any] = {"task_id": str(task["task_id"]), "degradation_reason": b_result.get("degradation_reason"),
                              "boost_mode": boost_mode, "arms": {}}
    for name, ids in arms.items():
        rows = [{**documents[sid], "slice_id": sid} for sid in ids if sid in documents]
        packed = pack_deliveries(rows, allowed_root=allowed_root, header=header, hint=hint)
        result["arms"][name] = {"candidates": ids, "delivered": packed["delivered"],
                                "drop_reasons": packed["drop_reasons"], "wire_bytes": packed["wire_bytes"]}
    return result


def cost_table(index_bytes: int, build_seconds: float, query_seconds: list[float]) -> dict[str, Any]:
    """Keep timing outside deterministic replay hashes; report stable p50/p95 summaries."""
    ordered = sorted(float(value) for value in query_seconds)
    if any(value < 0 for value in ordered) or build_seconds < 0 or index_bytes < 0:
        raise ValueError("cost values must be non-negative")
    def percentile(q: float) -> float | None:
        if not ordered:
            return None
        return ordered[min(len(ordered) - 1, max(0, int((len(ordered) - 1) * q)))]
    return {"index_bytes": index_bytes, "build_seconds": float(build_seconds),
            "query_count": len(ordered), "p50_seconds": percentile(.50), "p95_seconds": percentile(.95)}


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _utc(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo else None


def freeze_trial(snapshot: list[dict[str, Any]], tasks: list[dict[str, Any]],
                 arms: dict[str, dict[str, Any]], *,
                 independent_positives: dict[str, list[str]] | None = None,
                 note_versions: dict[str, str] | None = None) -> dict[str, Any]:
    """Freeze deduped blind union and a separate blinded annotation key.

    Each arm maps task_id to {candidates:[slice_id...], delivered:[slice_id...]}.
    Snapshot records require authorized=true, captured_at, project, source_id.
    Candidate order is preserved in arm reports; labels cannot see arm/rank/score.
    """
    if set(arms) != set(ARMS):
        raise ValueError("arms must contain exactly A, A-prime, B")
    records = {str(row["slice_id"]): row for row in snapshot}
    frozen_tasks = []
    blind_rows = []
    task_blinds: dict[str, dict[str, str]] = {}
    for task in sorted(tasks, key=lambda row: str(row["task_id"])):
        tid = str(task["task_id"])
        cutoff = _utc(task.get("as_of"))
        eligible = {sid for sid, row in records.items()
                    if row.get("authorized") is True and row.get("active") is True
                    and _utc(row.get("captured_at")) is not None and cutoff is not None
                    and _utc(row.get("captured_at")) <= cutoff
                    and row.get("project") is not None and row.get("project") == task.get("project")
                    and row.get("source_id") and row.get("source_id") != task.get("source_id")
                    and sid != tid and not row.get("derived_from")}
        raw_arm = {}
        union: set[str] = set()
        for arm in ARMS:
            payload = arms[arm].get(tid, {})
            attempted_delivery = [str(sid) for sid in payload.get("delivered", [])]
            cross_project = sum(1 for sid in attempted_delivery
                               if sid in records and records[sid].get("project") != task.get("project"))
            candidates = list(dict.fromkeys(str(sid) for sid in payload.get("candidates", []) if str(sid) in eligible))[:12]
            delivered = list(dict.fromkeys(sid for sid in attempted_delivery if sid in candidates))[:3]
            raw_arm[arm] = {"candidates": candidates[:12], "delivered": delivered[:3],
                            "cross_project_deliveries": cross_project}
            union.update(candidates)
        for sid in (independent_positives or {}).get(tid, []):
            sid = str(sid)
            if sid in eligible:
                union.add(sid)
        blind_ids = {}
        for sid in sorted(union):
            version = (note_versions or {}).get(sid, "")
            blind = "n-" + hashlib.sha256(f"{tid}\0{sid}\0{version}".encode()).hexdigest()[:16]
            blind_ids[sid] = blind
            blind_rows.append({"task_id": tid, "blind_id": blind})
        task_blinds[tid] = blind_ids
        per_arm = {arm: {"candidates": [blind_ids[sid] for sid in payload["candidates"] if sid in blind_ids],
                         "delivered": [blind_ids[sid] for sid in payload["delivered"] if sid in blind_ids],
                         "cross_project_deliveries": payload["cross_project_deliveries"]}
                   for arm, payload in raw_arm.items()}
        frozen_tasks.append({"task_id": tid, "solvable": bool(task.get("solvable")),
                             "language": task.get("language", "unknown"),
                             "generic_overlap": bool(task.get("generic_overlap", False)),
                             "arms": per_arm,
                             "blind_candidates": [blind_ids[sid] for sid in sorted(union)]})
    core = {"format": "hippo-retrieval-trial-v1", "tasks": frozen_tasks,
            "blind_table": sorted(blind_rows, key=lambda row: (row["task_id"], row["blind_id"]))}
    key = [{"task_id": task_id, "blind_id": blind_id, "slice_id": sid}
           for task_id, rows in task_blinds.items() for sid, blind_id in rows.items()]
    core["unblinded_key"] = key
    return {**core, "snapshot_sha256": _digest(snapshot), "frozen_sha256": _digest({k:v for k,v in core.items() if k != "unblinded_key"})}


def score_trial(frozen: dict[str, Any], labels: dict[str, str], policy: dict[str, Any]) -> dict[str, Any]:
    """Score delivered rows with aggregate precision/noise; incomplete evidence is undecided."""
    if frozen.get("format") != "hippo-retrieval-trial-v1":
        raise ValueError("unsupported frozen trial format")
    known = {row["blind_id"] for row in frozen["blind_table"]}
    if set(labels) - known or any(value not in LABELS for value in labels.values()):
        raise ValueError("labels contain unknown ids or invalid verdict")
    expected = {"A": 0, "A-prime": 0, "B": 0}
    totals = {arm: {"sent": 0, "applicable": 0, "noise": 0, "hit3": 0,
                    "known_pool": 0, "applicable_pool": 0, "cross_project": 0} for arm in ARMS}
    tasks_out = []
    for task in frozen["tasks"]:
        all_blinds = task["blind_candidates"]
        task_labels = {blind: labels.get(blind) for blind in all_blinds}
        complete = all(value is not None and value != "insufficient" for value in task_labels.values())
        per = {}
        for arm in ARMS:
            delivered = task["arms"][arm]["delivered"]
            totals[arm]["cross_project"] += task["arms"][arm].get("cross_project_deliveries", 0)
            verdicts = [labels.get(blind_id) for blind_id in delivered]
            totals[arm]["sent"] += len(delivered)
            totals[arm]["applicable"] += sum(v == "applicable" for v in verdicts)
            totals[arm]["noise"] += sum(v in {"irrelevant", "harmful"} for v in verdicts)
            hit = any(v == "applicable" for v in verdicts)
            totals[arm]["hit3"] += int(hit and task["solvable"])
            totals[arm]["known_pool"] += int(task["solvable"] and complete)
            totals[arm]["applicable_pool"] += sum(labels.get(b) == "applicable" for b in all_blinds)
            per[arm] = {"hit3": hit if task["solvable"] else None,
                        "delivered_labels": verdicts,
                        "cross_project_deliveries": task["arms"][arm].get("cross_project_deliveries", 0),
                        "pool_recall": (sum(labels.get(b) == "applicable" for b in task["arms"][arm]["candidates"]) /
                                        max(1, sum(labels.get(b) == "applicable" for b in all_blinds)))
                        if complete and task["solvable"] and sum(labels.get(b) == "applicable" for b in all_blinds) else None}
        tasks_out.append({"task_id": task["task_id"], "solvable": task["solvable"], "language": task["language"],
                          "generic_overlap": task.get("generic_overlap", False),
                          "arms": per, "labels_complete": complete})
    aggregate = {}
    for arm, row in totals.items():
        aggregate[arm] = {**row,
                          "precision_at_3": row["applicable"] / row["sent"] if row["sent"] else None,
                          "noise_at_3": row["noise"] / row["sent"] if row["sent"] else None}
    min_solvable = int(policy.get("required_solvable", 100))
    min_unsolvable = int(policy.get("required_unsolvable", 40))
    solvable = sum(bool(t["solvable"]) for t in frozen["tasks"])
    unsolvable = len(frozen["tasks"]) - solvable
    evidence_complete = (solvable >= min_solvable and unsolvable >= min_unsolvable and
                         all(labels.get(row["blind_id"]) not in (None, "insufficient") for row in frozen["blind_table"]))
    # Preserve unknown labels as incomplete evidence even on an empty candidate pool.
    evidence_complete = evidence_complete and all(t["labels_complete"] for t in tasks_out)
    pooled_recall = {}
    for arm in ARMS:
        values = [row["arms"][arm]["pool_recall"] for row in tasks_out
                  if row["arms"][arm]["pool_recall"] is not None]
        pooled_recall[arm] = sum(values) / len(values) if values else None
    # R4 gates are computed only when the holdout and all labels are complete.
    hit = {arm: sum(int(t["arms"][arm]["hit3"] is True) for t in tasks_out if t["solvable"]) for arm in ARMS}
    latin = {arm: sum(int(t["arms"][arm]["hit3"] is True) for t in tasks_out
                      if t["solvable"] and t["language"] == "latin") for arm in ARMS}
    outside_top12 = 0
    for original, replay, task in zip(frozen["tasks"], tasks_out, frozen["tasks"]):
        original_top = set(original["arms"]["A-prime"]["candidates"])
        outside_top12 += sum(labels.get(blind) == "applicable" and blind not in original_top
                             for blind in original["arms"]["B"]["delivered"])
    def attempted(task: dict[str, Any], arm: str) -> bool:
        row = task["arms"][arm]
        return bool(row["delivered_labels"] or row["cross_project_deliveries"])
    correct_abstain = {arm: sum(not t["solvable"] and not attempted(t, arm) for t in tasks_out) for arm in ARMS}
    false_sends = {arm: sum(not t["solvable"] and attempted(t, arm) for t in tasks_out) for arm in ARMS}
    harmful = {arm: sum(v == "harmful" for t in tasks_out for v in t["arms"][arm]["delivered_labels"]) for arm in ARMS}
    cross_project = {arm: row["cross_project"] for arm, row in totals.items()}
    all_empty = any(row["sent"] == 0 for row in totals.values())
    language_counts = {name: sum(t["solvable"] and t["language"] == name for t in tasks_out)
                       for name in ("zh", "mixed", "latin")}
    generic_unsolvable = sum(not t["solvable"] and t.get("generic_overlap") for t in tasks_out)
    strata_ok = (language_counts["zh"] >= int(policy.get("required_zh", 40)) and
                 language_counts["mixed"] >= int(policy.get("required_mixed", 40)) and
                 language_counts["latin"] >= int(policy.get("required_latin", 20)) and
                 generic_unsolvable >= int(policy.get("required_generic_unsolvable", 20)))
    thresholds = {"hit3_net_gain": hit["B"] - hit["A-prime"],
                  "outside_original_top12_positive_in_b_top3": outside_top12 >= 1,
                  "latin_non_regression": latin["B"] >= latin["A-prime"],
                  "noise_non_increase": (aggregate["B"]["noise_at_3"] is not None and aggregate["A-prime"]["noise_at_3"] is not None and aggregate["B"]["noise_at_3"] <= aggregate["A-prime"]["noise_at_3"]),
                  "correct_abstention_non_decrease": correct_abstain["B"] >= correct_abstain["A-prime"],
                  "zero_harmful_delivery": harmful["B"] == 0,
                  "zero_cross_project_delivery": cross_project["B"] == 0}
    evidence_complete = evidence_complete and strata_ok
    verdict = "undetermined" if not evidence_complete or all_empty else (
        "pass" if thresholds["hit3_net_gain"] >= int(policy.get("minimum_hit_gain", 5)) and all(
            thresholds[k] for k in ("outside_original_top12_positive_in_b_top3", "latin_non_regression", "noise_non_increase", "correct_abstention_non_decrease", "zero_harmful_delivery", "zero_cross_project_delivery")) else "fail")
    for row in tasks_out:
        if row["solvable"]:
            b_value, a_value = row["arms"]["B"]["hit3"], row["arms"]["A-prime"]["hit3"]
            row["outcome"] = "tie" if b_value == a_value else "win" if b_value else "loss"
        else:
            b_send = attempted(row, "B")
            a_send = attempted(row, "A-prime")
            row["outcome"] = "tie" if b_send == a_send else "win" if not b_send else "loss"
    return {"format": frozen["format"], "frozen_sha256": frozen["frozen_sha256"],
            "tasks": tasks_out, "aggregate": aggregate,
            "pool_recall_at_12": pooled_recall, "thresholds": thresholds,
            "decision": verdict,
            "evidence": {"solvable": solvable, "unsolvable": unsolvable,
                         "language_solvable": language_counts, "generic_overlap_unsolvable": generic_unsolvable,
                         "required_solvable": min_solvable, "required_unsolvable": min_unsolvable,
                         "strata_complete": strata_ok, "correct_abstention": correct_abstain,
                         "false_sends": false_sends, "harmful_deliveries": harmful,
                         "cross_project_deliveries": cross_project}}
