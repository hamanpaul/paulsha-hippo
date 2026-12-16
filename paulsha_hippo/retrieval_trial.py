"""Deterministic, synthetic/offline A/A-prime/B retrieval trial helpers.

Input is JSON-compatible mappings. No corpus, clock, ledger, or network is read here.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Any

LABELS = {"applicable", "irrelevant", "harmful", "insufficient"}
ARMS = ("A", "A-prime", "B")


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def freeze_trial(snapshot: list[dict[str, Any]], tasks: list[dict[str, Any]],
                 arms: dict[str, dict[str, Any]]) -> dict[str, Any]:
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
    for task in sorted(tasks, key=lambda row: str(row["task_id"])):
        tid, cutoff = str(task["task_id"]), str(task.get("as_of", ""))
        eligible = {sid for sid, row in records.items()
                    if row.get("authorized") is True and row.get("active") is True
                    and row.get("captured_at") and row.get("source_id") and task.get("source_id")
                    and cutoff and str(row["captured_at"]) <= cutoff
                    and row.get("project") == task.get("project")
                    and row.get("source_id") != task.get("source_id")}
        raw_arm = {}
        union: set[str] = set()
        for arm in ARMS:
            payload = arms[arm].get(tid, {})
            candidates = [str(sid) for sid in payload.get("candidates", []) if str(sid) in eligible]
            delivered = [str(sid) for sid in payload.get("delivered", []) if str(sid) in candidates]
            raw_arm[arm] = {"candidates": candidates[:12], "delivered": delivered[:3]}
            union.update(candidates)
        blind_ids = {}
        for sid in sorted(union):
            blind = "n-" + hashlib.sha256(f"{tid}\0{sid}".encode()).hexdigest()[:16]
            blind_ids[sid] = blind
            blind_rows.append({"task_id": tid, "blind_id": blind})
        per_arm = {arm: {"candidates": [blind_ids[sid] for sid in payload["candidates"] if sid in blind_ids],
                         "delivered": [blind_ids[sid] for sid in payload["delivered"] if sid in blind_ids]}
                   for arm, payload in raw_arm.items()}
        frozen_tasks.append({"task_id": tid, "solvable": bool(task.get("solvable")),
                             "language": task.get("language", "unknown"),
                             "arms": per_arm,
                             "blind_candidates": [blind_ids[sid] for sid in sorted(union)]})
    core = {"format": "hippo-retrieval-trial-v1", "tasks": frozen_tasks,
            "blind_table": sorted(blind_rows, key=lambda row: (row["task_id"], row["blind_id"]))}
    return {**core, "snapshot_sha256": _digest(snapshot), "frozen_sha256": _digest(core)}


def score_trial(frozen: dict[str, Any], labels: dict[str, str], policy: dict[str, Any]) -> dict[str, Any]:
    """Score delivered rows with aggregate precision/noise; incomplete evidence is undecided."""
    if frozen.get("format") != "hippo-retrieval-trial-v1":
        raise ValueError("unsupported frozen trial format")
    known = {row["blind_id"] for row in frozen["blind_table"]}
    if set(labels) - known or any(value not in LABELS for value in labels.values()):
        raise ValueError("labels contain unknown ids or invalid verdict")
    expected = {"A": 0, "A-prime": 0, "B": 0}
    totals = {arm: {"sent": 0, "applicable": 0, "noise": 0, "hit3": 0,
                    "known_pool": 0, "applicable_pool": 0} for arm in ARMS}
    tasks_out = []
    for task in frozen["tasks"]:
        all_blinds = task["blind_candidates"]
        task_labels = {blind: labels.get(blind) for blind in all_blinds}
        complete = bool(all_blinds) and all(value is not None and value != "insufficient" for value in task_labels.values())
        per = {}
        for arm in ARMS:
            delivered = task["arms"][arm]["delivered"]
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
                        "pool_recall": (sum(labels.get(b) == "applicable" for b in task["arms"][arm]["candidates"]) /
                                        max(1, sum(labels.get(b) == "applicable" for b in all_blinds)))
                        if complete and task["solvable"] else None}
        tasks_out.append({"task_id": task["task_id"], "arms": per, "labels_complete": complete})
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
    return {"format": frozen["format"], "frozen_sha256": frozen["frozen_sha256"],
            "tasks": tasks_out, "aggregate": aggregate,
            "decision": "undetermined" if not evidence_complete else "evaluate_thresholds",
            "evidence": {"solvable": solvable, "unsolvable": unsolvable,
                         "required_solvable": min_solvable, "required_unsolvable": min_unsolvable}}
