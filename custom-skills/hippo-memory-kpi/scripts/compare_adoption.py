#!/usr/bin/env python3
"""Replay a frozen, synthetic adoption/engineering trial without changing inputs."""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

VALID_ARMS = {"control", "treatment", "off", "on"}
VALID_READ_SOURCES = {"hook", "manual_recall", "task_provider"}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _integer(prereg: dict[str, Any], key: str, default: int, minimum: int | None = None,
             maximum: int | None = None) -> int:
    value = prereg.get(key, default)
    _require(isinstance(value, int) and not isinstance(value, bool), f"{key} must be an integer")
    if minimum is not None:
        _require(value >= minimum, f"{key} must be at least {minimum}")
    if maximum is not None:
        _require(value <= maximum, f"{key} must be at most {maximum}")
    return value


def _assignments(rows: list[dict[str, Any]], events: list[dict[str, Any]] | None = None) -> tuple[dict[str, dict[str, Any]], int, list[str]]:
    _require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), "assignments must be an array of objects")
    tasks: dict[str, dict[str, Any]] = {}
    reasons: list[str] = []
    retry_tasks: set[str] = set()
    for row in rows:
        task = str(row.get("task_id") or "")
        _require(bool(task), "every assignment needs task_id")
        arm = str(row.get("arm") or "")
        _require(arm in VALID_ARMS, f"invalid arm for {task}: {arm}")
        if row.get("retry"):
            retry_tasks.add(task)
            continue
        _require(task not in tasks, f"duplicate initial assignment for {task}")
        _require(bool(row.get("cluster_id")), f"assignment {task} needs cluster_id")
        tasks[task] = {**row, "task_id": task, "arm": arm, "stratum": str(row.get("stratum") or "unknown")}
    for task in sorted(retry_tasks):
        _require(task in tasks, f"retry assignment {task} has no initial assignment")
    cluster_arms: dict[str, set[str]] = defaultdict(set)
    for row in tasks.values():
        cluster_arms[str(row["cluster_id"])].add(str(row["arm"]))
    contaminated = [cluster for cluster, arms in cluster_arms.items() if len(arms) > 1]
    if contaminated:
        reasons.append("assignment cluster crosses arms: " + ", ".join(sorted(contaminated)))
    sessions: dict[str, set[str]] = defaultdict(set)
    session_tasks: dict[str, list[str]] = defaultdict(list)
    cluster_tasks: dict[str, list[str]] = defaultdict(list)
    for row in tasks.values():
        if row.get("session_id"):
            session = str(row["session_id"])
            sessions[session].add(str(row["arm"]))
            session_tasks[session].append(str(row["task_id"]))
        cluster_tasks[str(row["cluster_id"])].append(str(row["task_id"]))
    for row in rows:
        task = str(row.get("task_id") or "")
        if row.get("retry") and row.get("session_id"):
            # Retries inherit the initial arm and remain connected to every task
            # observed in their session, even when the retry has no events.
            session = str(row["session_id"])
            sessions[session].add(str(tasks[task]["arm"]))
            session_tasks[session].append(task)
    overlap = [session for session, arms in sessions.items() if len(arms) > 1]
    if overlap:
        reasons.append("assignment session crosses arms: " + ", ".join(sorted(overlap)))
    # Shared sessions and declared clusters define one independent unit.
    parent = {task: task for task in tasks}
    def root(task: str) -> str:
        while parent[task] != task:
            parent[task] = parent[parent[task]]
            task = parent[task]
        return task
    def join(group: list[str]) -> None:
        if group:
            first = root(group[0])
            for item in group[1:]:
                parent[root(item)] = first
    for group in list(cluster_tasks.values()) + list(session_tasks.values()):
        join(group)
    event_sessions: dict[str, list[str]] = defaultdict(list)
    for event in events or []:
        task = str(event.get("task_id") or "")
        if task in tasks and event.get("session_id"):
            session = str(event["session_id"])
            event_sessions[session].append(task)
            sessions[session].add(str(tasks[task]["arm"]))
            session_tasks[session].append(task)
    overlap = [session for session, arms in sessions.items() if len(arms) > 1]
    if overlap:
        reasons.append("assignment/event session crosses arms: " + ", ".join(sorted(overlap)))
    for group in session_tasks.values():
        join(list(dict.fromkeys(group)))
    components: dict[str, list[str]] = defaultdict(list)
    for task in tasks:
        components[root(task)].append(task)
    for members in components.values():
        strata = {str(tasks[task]["stratum"]) for task in members}
        arms = {str(tasks[task]["arm"]) for task in members}
        if len(arms) > 1:
            reasons.append("connected assignment cluster crosses arms: " + ", ".join(sorted(members)))
        if len(strata) > 1:
            reasons.append("assignment cluster crosses strata: " + ", ".join(sorted(members)))
        group_id = "|".join(sorted(members))
        for task in members:
            tasks[task]["cluster_id"] = group_id
    return tasks, len(rows), reasons


def _strict_tasks(tasks: dict[str, dict[str, Any]], events: list[dict[str, Any]]) -> tuple[set[str], dict[str, Counter[str]], list[str]]:
    _require(isinstance(events, list) and all(isinstance(row, dict) for row in events), "events must be an array of objects")
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    counters: dict[str, Counter[str]] = defaultdict(Counter)
    contamination: list[str] = []
    event_session_arms: dict[tuple[str, str], set[str]] = defaultdict(set)
    for event in events:
        task = str(event.get("task_id") or "")
        kind = str(event.get("type") or "")
        if kind in {"cross_arm_contamination", "unauthorized_export", "unauthorized_read",
                    "unauthorized_access", "cross_project_read", "cross_project_access"}:
            contamination.append(f"{kind} on {task or 'unknown task'}")
        if task not in tasks:
            continue
        if event.get("session_id"):
            event_session_arms[("", str(event["session_id"]))].add(str(tasks[task]["arm"]))
        counters[task][kind] += 1
        by_task[task].append(event)
    adopted: set[str] = set()
    for task, rows in by_task.items():
        offers: dict[tuple[str, str, str], list[float]] = defaultdict(list)
        reads: dict[tuple[str, str, str], list[float]] = defaultdict(list)
        applies: dict[tuple[str, str, str], list[float]] = defaultdict(list)
        for row in rows:
            kind = str(row.get("type") or "")
            candidate = str(row.get("candidate_id") or "")
            tool = str(row.get("tool") or "")
            session = str(row.get("session_id") or "")
            if not candidate:
                continue
            stamp = row.get("ts")
            _require(isinstance(stamp, (int, float)) and not isinstance(stamp, bool) and math.isfinite(float(stamp)), "event ts must be a finite number")
            stamp_num = float(stamp)
            if not tool or not session:
                continue
            key = (tool, session, candidate)
            if kind == "offer":
                offers[key].append(stamp_num)
            elif kind == "read" and row.get("source") in VALID_READ_SOURCES:
                reads[key].append(stamp_num)
            elif kind == "applied":
                applies[key].append(stamp_num)
        for key, offer_times in offers.items():
            first_offer = min(offer_times)
            valid_reads = [stamp for stamp in reads.get(key, []) if stamp > first_offer]
            if valid_reads and any(stamp > min(valid_reads) for stamp in applies.get(key, [])):
                adopted.add(task)
                break
        offered_keys = set(offers)
        valid_read_keys = {key for key in offered_keys if any(stamp > min(offers[key]) for stamp in reads.get(key, []))}
        counters[task]["unread_candidates"] = len(offered_keys - valid_read_keys)
    overlap = [session for (_, session), arms in event_session_arms.items() if len(arms) > 1]
    if overlap:
        contamination.append("event session crosses arms: " + ", ".join(sorted(overlap)))
    return adopted, counters, contamination


def _means(values: list[int]) -> float | None:
    return sum(values) / len(values) if values else None


def _arm_counts(arm_tasks: dict[str, list[str]], tasks: dict[str, dict[str, Any]], adopted: set[str], counters: dict[str, Counter[str]], reviews: dict[str, dict[str, Any]], primary: str) -> dict[str, Any]:
    ids = arm_tasks
    strict = sum(task in adopted for task in ids)
    review_present = [task for task in ids if task in reviews and reviews[task].get("verdict") in {"correct", "incorrect", "severe_misuse"}]
    correct = sum(reviews[t].get("verdict") == "correct" for t in review_present)
    missing = sum(bool(counters[t]["tool_unavailable"]) or (primary in {"blind_correct", "presentation"} and (t not in reviews or reviews[t].get("verdict") == "unknown" or reviews[t].get("verdict") not in {"correct", "incorrect", "severe_misuse", "unknown"})) for t in ids)
    independent = {}
    for field in ("acceptance_improved", "manual_approval_required", "manual_approval_obtained",
                  "cost", "rescue_minutes", "wait_minutes", "extra_usage", "repeat_failures"):
        observed = [reviews[t][field] for t in ids if t in reviews]
        independent[field + "_observed_tasks"] = len(observed)
        independent[field + "_total"] = sum(float(value) for value in observed)
        if field in {"acceptance_improved", "manual_approval_required", "manual_approval_obtained"}:
            independent[field + "_tasks"] = sum(bool(value) for value in observed)
    return {
        "assigned_tasks": len(ids), "strict_adopted_tasks": strict,
        "strict_adoption_rate": (strict / len(ids) if ids else None) if ids and tasks[ids[0]]["arm"] in {"control", "treatment"} else None,
        "reviewed_tasks": len(review_present), "blind_correct_tasks": correct,
        "blind_correct_rate_assigned": correct / len(ids) if ids else None,
        "missing_outcome_tasks": missing,
        "no_recommendation_tasks": sum(not counters[t]["offer"] for t in ids),
        "zero_recommendation_tasks": sum(not counters[t]["offer"] for t in ids),
        "tool_unavailable_tasks": sum(bool(counters[t]["tool_unavailable"]) for t in ids),
        "retry_event_count": sum(counters[t]["retry"] for t in ids),
        "review_unknown_tasks": sum(t not in reviews or reviews[t].get("verdict") == "unknown" or reviews[t].get("verdict") not in {"correct", "incorrect", "severe_misuse", "unknown"} for t in ids),
        "severe_misuse_tasks": sum(reviews.get(t, {}).get("verdict") == "severe_misuse" for t in ids),
        "unread_candidate_events": sum(counters[t]["unread_candidates"] for t in ids),
        **independent,
    }


def _cluster_values(tasks: dict[str, dict[str, Any]], values: dict[str, int], arms: set[str]) -> dict[tuple[str, str], list[list[int]]]:
    grouped: dict[tuple[str, str], dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for task, row in tasks.items():
        arm = str(row["arm"])
        if arm in arms:
            grouped[(str(row["stratum"]), arm)][str(row["cluster_id"])].append(values.get(task, 0))
    return {key: [items for _, items in sorted(clusters.items())] for key, clusters in grouped.items()}


def _bootstrap(tasks: dict[str, dict[str, Any]], values: dict[str, int], left: str, right: str, prereg: dict[str, Any]) -> dict[str, Any]:
    strata = sorted({str(row["stratum"]) for row in tasks.values() if row["arm"] in {left, right}})
    paired: dict[str, dict[str, dict[str, list[int]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    paired_tasks: set[str] = set()
    pair_members: dict[tuple[str, str], dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for task, row in tasks.items():
        pair_id = str(row.get("paired_id") or "")
        arm = str(row["arm"])
        if pair_id and arm in {left, right}:
            paired[str(row["stratum"])][pair_id][arm].append(values.get(task, 0))
            pair_members[(str(row["stratum"]), pair_id)][arm].append(task)
    for (stratum, pair_id), members in pair_members.items():
        if members.get(left) and members.get(right):
            paired_tasks.update(members[left] + members[right])
    paired_by_stratum: dict[str, dict[str, dict[str, list[int]]]] = {}
    cluster_pair_roots_by_stratum: dict[str, dict[str, str]] = {}
    for stratum, pairs in paired.items():
        complete = {pid: arms for pid, arms in pairs.items() if arms.get(left) and arms.get(right)}
        # Pair IDs connected through a declared/session cluster are one resampling unit.
        pair_parent = {pid: pid for pid in complete}
        def pair_root(pid: str) -> str:
            while pair_parent[pid] != pid:
                pair_parent[pid] = pair_parent[pair_parent[pid]]
                pid = pair_parent[pid]
            return pid
        cluster_pairs: dict[str, list[str]] = defaultdict(list)
        for (pair_stratum, pid), members in pair_members.items():
            if pair_stratum == stratum and pid in complete:
                for arm_tasks_for_pair in members.values():
                    for task in arm_tasks_for_pair:
                        cluster_pairs[str(tasks[task]["cluster_id"])].append(pid)
        for linked in cluster_pairs.values():
            if linked:
                first = pair_root(linked[0])
                for pid in linked[1:]:
                    pair_parent[pair_root(pid)] = first
        collapsed: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
        cluster_pair_roots: dict[str, str] = {}
        for pid, arms in complete.items():
            unit = pair_root(pid)
            for arm in (left, right):
                collapsed[unit][arm].extend(arms[arm])
            for pair_arm_tasks in pair_members[(stratum, pid)].values():
                for task in pair_arm_tasks:
                    cluster_pair_roots[str(tasks[task]["cluster_id"])] = unit
        paired_by_stratum[stratum] = dict(collapsed)
        cluster_pair_roots_by_stratum[stratum] = cluster_pair_roots
        # Incomplete pairs remain ordinary clusters, preserving ITT.
    # Paired observations are resampled together; all unpaired observations remain grouped by cluster.
    unpaired: dict[str, dict[str, list[list[int]]]] = defaultdict(dict)
    for stratum in strata:
        for arm in (left, right):
            by_cluster: dict[str, list[int]] = defaultdict(list)
            for task, row in tasks.items():
                if str(row["stratum"]) == stratum and str(row["arm"]) == arm and task not in paired_tasks:
                    cluster_id = str(row["cluster_id"])
                    paired_unit = cluster_pair_roots_by_stratum.get(stratum, {}).get(cluster_id)
                    if paired_unit is not None:
                        paired_by_stratum[stratum][paired_unit][arm].append(values.get(task, 0))
                    else:
                        by_cluster[cluster_id].append(values.get(task, 0))
            unpaired[stratum][arm] = [by_cluster[key] for key in sorted(by_cluster)]
    observed_diffs: list[float] = []
    weights: list[int] = []
    for stratum in strata:
        raw = {arm: [] for arm in (left, right)}
        for pid, arms in paired_by_stratum.get(stratum, {}).items():
            for arm in (left, right):
                raw[arm].extend(arms[arm])
        for arm in (left, right):
            raw[arm].extend(item for cluster in unpaired[stratum][arm] for item in cluster)
        if raw[left] and raw[right]:
            observed_diffs.append(_means(raw[right]) - _means(raw[left]))
            weights.append(float(prereg["stratum_weights"][stratum]))
    point = sum(d * w for d, w in zip(observed_diffs, weights)) / sum(weights) if weights else None
    reps = _integer(prereg, "bootstrap_replicates", 10000, 100, 100000)
    seed = _integer(prereg, "seed", 148)
    rng = random.Random(seed)
    draws: list[float] = []
    for _ in range(reps):
        diffs, ws = [], []
        for stratum in strata:
            sample = {arm: [] for arm in (left, right)}
            pairs = paired_by_stratum.get(stratum, {})
            pair_ids = sorted(pairs)
            for _ in pair_ids:
                pair_id = rng.choice(pair_ids) if pair_ids else None
                if pair_id is not None:
                    for arm in (left, right):
                        sample[arm].extend(pairs[pair_id][arm])
            for arm in (left, right):
                clusters = unpaired[stratum][arm]
                for _ in clusters:
                    if clusters:
                        sample[arm].extend(rng.choice(clusters))
            if sample[left] and sample[right]:
                diffs.append(_means(sample[right]) - _means(sample[left]))
                ws.append(float(prereg["stratum_weights"][stratum]))
        if ws:
            draws.append(sum(d * w for d, w in zip(diffs, ws)) / sum(ws))
    draws.sort()
    lo = draws[max(0, math.ceil(.025 * len(draws)) - 1)] if draws else None
    hi = draws[max(0, math.ceil(.975 * len(draws)) - 1)] if draws else None
    cluster_counts = {}
    for stratum in strata:
        paired_n = len(paired_by_stratum.get(stratum, {}))
        cluster_counts[stratum] = {arm: len(unpaired[stratum][arm]) + paired_n for arm in (left, right)}
    min_clusters = _integer(prereg, "minimum_clusters_per_arm_stratum", 30, 1)
    power_needed = _integer(prereg, "power_required_clusters", min_clusters, 1)
    sufficiently_sized = bool(cluster_counts) and all(n >= max(30, min_clusters, power_needed) for row in cluster_counts.values() for n in row.values())
    return {"difference": point, "ci95_percentile": [lo, hi], "replicates": len(draws), "seed": seed, "clusters_by_stratum_arm": cluster_counts, "paired_units_by_stratum": {stratum: len(pairs) for stratum, pairs in paired_by_stratum.items()}, "sufficient_clusters_and_preregistered_power": sufficiently_sized}


def _worst_case_bounds(tasks: dict[str, dict[str, Any]], values: dict[str, int], left: str,
                       right: str, endpoint_missing: set[str], prereg: dict[str, Any]) -> list[float]:
    strata = sorted({str(row["stratum"]) for row in tasks.values() if row["arm"] in {left, right}})
    lower_parts: list[float] = []
    upper_parts: list[float] = []
    weights: list[int] = []
    for stratum in strata:
        ids = {arm: [task for task, row in tasks.items()
                     if row["stratum"] == stratum and row["arm"] == arm]
               for arm in (left, right)}
        _require(ids[left] and ids[right], f"stratum {stratum} must contain tasks in both primary arms")
        known_success = {
            arm: sum(values.get(task, 0) for task in ids[arm] if task not in endpoint_missing)
            for arm in (left, right)
        }
        missing = {arm: sum(task in endpoint_missing for task in ids[arm]) for arm in (left, right)}
        lower_parts.append(known_success[right] / len(ids[right])
                           - (known_success[left] + missing[left]) / len(ids[left]))
        upper_parts.append((known_success[right] + missing[right]) / len(ids[right])
                           - known_success[left] / len(ids[left]))
        weights.append(float(prereg["stratum_weights"][stratum]))
    weight_total = sum(weights)
    return [max(-1.0, sum(value * weight for value, weight in zip(lower_parts, weights)) / weight_total),
            min(1.0, sum(value * weight for value, weight in zip(upper_parts, weights)) / weight_total)]


def compare(data: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(data, dict), "input root must be an object")
    prereg = data.get("preregistered")
    _require(isinstance(prereg, dict), "preregistered must be an object")
    required_registration = ("primary", "minimum_effect", "minimum_clusters_per_arm_stratum",
                             "power_required_clusters", "bootstrap_replicates", "seed", "alpha",
                             "stratum_weights", "version", "fixed_conditions", "end_time",
                             "cost_limit", "rescue_minutes_limit", "repeat_failure_limit",
                             "assignment_manifest")
    for field in required_registration:
        _require(field in prereg, f"preregistered.{field} is required")
    _require(_integer(prereg, "seed", 148) == 148, "seed must be fixed at 148")
    _require(_integer(prereg, "bootstrap_replicates", 10000, 100, 100000) == 10000,
             "bootstrap_replicates must be fixed at 10000")
    _require(isinstance(prereg.get("alpha"), (int, float)) and not isinstance(prereg.get("alpha"), bool)
             and float(prereg["alpha"]) == .05, "alpha must be fixed at 0.05")
    _integer(prereg, "minimum_clusters_per_arm_stratum", 30, 30)
    _integer(prereg, "power_required_clusters", 30, 1)
    _require(isinstance(prereg.get("stratum_weights"), dict) and bool(prereg["stratum_weights"]), "stratum_weights must be a non-empty preregistered object")
    _require(isinstance(prereg.get("version"), dict) and bool(prereg["version"]), "version must identify frozen versions")
    _require(isinstance(prereg.get("fixed_conditions"), dict) and bool(prereg["fixed_conditions"]), "fixed_conditions must be a non-empty frozen object")
    _require(bool(prereg.get("end_time")), "end_time is required")
    manifest = prereg.get("assignment_manifest")
    _require(isinstance(manifest, list) and all(isinstance(row, dict) for row in manifest), "assignment_manifest must be an array of frozen assignment objects")
    source_rows = data.get("assignments", [])
    _require(isinstance(source_rows, list) and all(isinstance(row, dict) for row in source_rows), "assignments must be an array of objects")
    initial_rows = {}
    for row in source_rows:
        task = str(row.get("task_id") or "")
        if task and not row.get("retry"):
            initial_rows.setdefault(task, {key: row.get(key) for key in ("task_id", "arm", "cluster_id", "stratum", "session_id", "paired_id") if key in row})
    frozen_rows = {}
    for row in manifest:
        task = str(row.get("task_id") or "")
        _require(bool(task) and task not in frozen_rows, "assignment_manifest task_id values must be unique")
        frozen_rows[task] = {key: row.get(key) for key in ("task_id", "arm", "cluster_id", "stratum", "session_id", "paired_id") if key in row}
    _require(frozen_rows == initial_rows, "assignment_manifest does not match the frozen assignment table")
    evidence = prereg.get("engineering_evidence", [])
    _require(isinstance(evidence, list), "engineering_evidence must be an array")
    for item in evidence:
        _require(isinstance(item, dict) and all(item.get(key) for key in ("source_version", "applicable_conditions", "action", "acceptance_result")), "engineering evidence needs source_version, applicable_conditions, action, and acceptance_result")
    for field in ("cost_limit", "rescue_minutes_limit", "repeat_failure_limit"):
        _require(isinstance(prereg[field], (int, float)) and not isinstance(prereg[field], bool)
                 and math.isfinite(float(prereg[field])) and prereg[field] >= 0,
                 f"{field} must be a finite non-negative number")
    primary = str(prereg["primary"])
    _require(primary in {"adoption", "blind_correct", "presentation"}, "primary must be adoption, presentation, or blind_correct")
    evidence_complete = bool(evidence)
    if primary == "blind_correct":
        _require(evidence_complete, "blind_correct requires an engineering evidence chain")
    _require(isinstance(prereg.get("minimum_effect", 0), (int, float)) and not isinstance(prereg.get("minimum_effect", 0), bool) and math.isfinite(float(prereg.get("minimum_effect", 0))) and float(prereg.get("minimum_effect", 0)) >= 0, "minimum_effect must be finite and non-negative")
    events = data.get("events", [])
    _require(isinstance(events, list) and all(isinstance(row, dict) for row in events), "events must be an array of objects")
    tasks, assignment_rows, reasons = _assignments(data.get("assignments", []), events)
    _require(bool(tasks), "at least one assignment is required")
    observed_strata = {str(row["stratum"]) for row in tasks.values() if row["arm"] in {"control", "treatment", "off", "on"}}
    _require(set(prereg["stratum_weights"]) == observed_strata, "stratum_weights must exactly cover assigned strata")
    _require(all(isinstance(weight, (int, float)) and not isinstance(weight, bool) and math.isfinite(float(weight)) and weight > 0 for weight in prereg["stratum_weights"].values()), "stratum_weights must be finite positive numbers")
    _require(abs(sum(float(weight) for weight in prereg["stratum_weights"].values()) - 1.0) < 1e-9, "stratum_weights must sum to 1")
    adopted, counters, event_contamination = _strict_tasks(tasks, events)
    reasons.extend(event_contamination)
    reviews: dict[str, dict[str, Any]] = {}
    review_rows = data.get("blind_reviews", [])
    _require(isinstance(review_rows, list) and all(isinstance(row, dict) for row in review_rows), "blind_reviews must be an array of objects")
    valid_verdicts = {"correct", "incorrect", "severe_misuse", "unknown"}
    invalid_reviews: set[str] = set()
    for row in review_rows:
        task = str(row.get("task_id") or "")
        if task in tasks:
            _require(task not in reviews, f"duplicate blind review for {task}")
            if row.get("verdict") not in valid_verdicts:
                invalid_reviews.add(task)
            reviews[task] = row
            for field in ("acceptance_improved", "manual_approval_required", "manual_approval_obtained", "cost", "rescue_minutes", "wait_minutes", "extra_usage", "repeat_failures"):
                _require(field in row, f"blind review {task} requires independent {field} evidence")
                if field in {"acceptance_improved", "manual_approval_required", "manual_approval_obtained"}:
                    _require(isinstance(row[field], bool), f"blind review {task}.{field} must be boolean")
                    continue
                _require(isinstance(row[field], (int, float)) and not isinstance(row[field], bool)
                         and math.isfinite(float(row[field])) and row[field] >= 0,
                         f"blind review {task}.{field} must be finite and non-negative")
    sensitive = [task for task, row in reviews.items() if row.get("verdict") == "severe_misuse"]
    arm_tasks: dict[str, list[str]] = defaultdict(list)
    for task, row in tasks.items():
        arm_tasks[str(row["arm"])].append(task)
    counts = {"adoption": {}, "engineering": {}}
    for arm in ("control", "treatment"):
        counts["adoption"][arm] = _arm_counts(arm_tasks.get(arm, []), tasks, adopted, counters, reviews, primary)
    for arm in ("off", "on"):
        counts["engineering"][arm] = _arm_counts(arm_tasks.get(arm, []), tasks, adopted, counters, reviews, primary)
    expected_pair = {"off", "on"} if primary == "blind_correct" else {"control", "treatment"}
    _require(all(arm_tasks.get(arm) for arm in expected_pair), f"primary {primary} requires assignments to {sorted(expected_pair)}")
    left, right = ("off", "on") if primary == "blind_correct" else ("control", "treatment")
    complete_pairs = True
    if primary == "blind_correct":
        pair_members: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for task in arm_tasks[left] + arm_tasks[right]:
            pair_id = str(tasks[task].get("paired_id") or "")
            if not pair_id:
                complete_pairs = False
                continue
            pair_members[pair_id][str(tasks[task]["arm"])].append(task)
        for members in pair_members.values():
            if any(len(members.get(arm, [])) != 1 for arm in (left, right)):
                complete_pairs = False
            else:
                pair_tasks = members[left] + members[right]
                if len({str(tasks[t]["stratum"]) for t in pair_tasks}) != 1:
                    complete_pairs = False
        if sum(1 for members in pair_members.values() if len(members.get(left, [])) == len(members.get(right, [])) == 1) != len(pair_members):
            complete_pairs = False
    values = {task: int(task in adopted) for task in tasks} if primary == "adoption" else {task: int(reviews.get(task, {}).get("verdict") == "correct") for task in tasks}
    interval = _bootstrap(tasks, values, left, right, prereg)
    if sensitive:
        reasons.append("severe misuse requires immediate stop: " + ", ".join(sorted(sensitive)))
    primary_ids = arm_tasks[left] + arm_tasks[right]
    independent_reviews_complete = all(task in reviews and reviews[task].get("verdict") in {"correct", "incorrect", "severe_misuse"} for task in primary_ids)
    if primary == "adoption" and not independent_reviews_complete:
        reasons.append("independent blind review is incomplete or contains unknown verdicts")
    if invalid_reviews:
        reasons.append("invalid blind review verdicts prevent an improvement claim")
    guard_cost = sum(float(reviews[t]["cost"]) for t in primary_ids if t in reviews)
    guard_rescue = sum(float(reviews[t]["rescue_minutes"]) for t in primary_ids if t in reviews)
    guard_repeats = sum(float(reviews[t]["repeat_failures"]) for t in primary_ids if t in reviews)
    approval_missing = any(reviews[t]["manual_approval_required"] and not reviews[t]["manual_approval_obtained"] for t in primary_ids if t in reviews)
    def acceptance_gain_for(arms: tuple[str, str]) -> float | None:
        arm_left, arm_right = arms
        acceptance_rates = []
        for stratum, weight in prereg["stratum_weights"].items():
            left_ids = [t for t in arm_tasks[arm_left] if str(tasks[t]["stratum"]) == stratum]
            right_ids = [t for t in arm_tasks[arm_right] if str(tasks[t]["stratum"]) == stratum]
            if left_ids and right_ids:
                left_rate = sum(bool(reviews.get(t, {}).get("acceptance_improved")) for t in left_ids) / len(left_ids)
                right_rate = sum(bool(reviews.get(t, {}).get("acceptance_improved")) for t in right_ids) / len(right_ids)
                acceptance_rates.append((right_rate - left_rate, float(weight)))
        return (sum(diff * weight for diff, weight in acceptance_rates) /
                sum(weight for _, weight in acceptance_rates)) if acceptance_rates else None

    adoption_acceptance_gain = acceptance_gain_for(("control", "treatment"))
    engineering_acceptance_gain = acceptance_gain_for(("off", "on"))
    primary_acceptance_gain = (engineering_acceptance_gain if primary == "blind_correct"
                               else adoption_acceptance_gain)
    guard_failed = (guard_cost > prereg["cost_limit"] or guard_rescue > prereg["rescue_minutes_limit"] or
                    guard_repeats > prereg["repeat_failure_limit"] or primary_acceptance_gain is None or
                    primary_acceptance_gain <= 0 or approval_missing or not complete_pairs or not evidence_complete)
    counts["adoption"]["acceptance_gain"] = adoption_acceptance_gain
    counts["engineering"]["acceptance_gain"] = engineering_acceptance_gain
    if guard_failed:
        reasons.append("independent acceptance, rescue, repeated-failure, or cost guardrail failed")
    if not complete_pairs:
        reasons.append("engineering primary requires complete, same-stratum off/on pairs")
    strict_gain = (counts["adoption"]["treatment"]["strict_adopted_tasks"] -
                   counts["adoption"]["control"]["strict_adopted_tasks"])
    if primary == "adoption" and (interval["difference"] is not None and interval["difference"] <= 0 or strict_gain <= 0):
        reasons.append("no gain: the assigned-task denominator is fixed and adopted tasks did not improve")
    if primary in {"blind_correct", "presentation"} and interval["difference"] is not None and interval["difference"] <= 0:
        reasons.append(f"{primary} correct-use rate did not improve")
    presentation_count_gain = (counts["adoption"]["treatment"]["blind_correct_tasks"] -
                               counts["adoption"]["control"]["blind_correct_tasks"])
    if primary == "presentation" and presentation_count_gain <= 0:
        reasons.append("presentation correct-use task count did not increase")
    unknown = sum(counts["adoption" if primary == "adoption" else "engineering"].get(a, {}).get("missing_outcome_tasks", 0) for a in (left, right))
    # Worst-case risk bounds retain every assigned task: unresolved tasks are failures
    # in the new arm and successes in the old arm for the lower bound, reversed above.
    def endpoint_missing(task: str) -> bool:
        if counters[task]["tool_unavailable"]:
            return True
        return primary in {"blind_correct", "presentation"} and (task not in reviews or reviews[task].get("verdict") not in valid_verdicts or reviews[task].get("verdict") == "unknown")
    missing_tasks = {task for task in arm_tasks[left] + arm_tasks[right] if endpoint_missing(task)}
    unknown = len(missing_tasks)
    worst_bounds = {"difference": _worst_case_bounds(tasks, values, left, right, missing_tasks, prereg)}
    if unknown:
        reasons.append(f"{unknown} {primary} primary-arm tasks have missing or unknown outcome evidence")
    if not interval["sufficient_clusters_and_preregistered_power"]:
        reasons.append("insufficient independent clusters or preregistered power; descriptive only")
    if interval["ci95_percentile"][0] is None or interval["ci95_percentile"][0] <= 0:
        reasons.append("95% interval does not establish a positive effect")
    min_effect = float(prereg.get("minimum_effect", 0.0))
    if interval["difference"] is None or interval["difference"] < min_effect:
        reasons.append("point estimate does not meet preregistered minimum effect")
    if unknown:
        reasons.append("missing outcomes are retained in assigned-task denominator; worst-case bounds are reported")
    if worst_bounds["difference"][0] <= 0 <= worst_bounds["difference"][1]:
        reasons.append("worst-case missing-outcome bounds include no effect")
    if sensitive or event_contamination or any("crosses arms" in reason or "crosses strata" in reason for reason in reasons):
        status = "stop"
    elif not independent_reviews_complete or guard_failed or (primary == "adoption" and strict_gain <= 0) or (primary == "presentation" and presentation_count_gain <= 0) or not interval["sufficient_clusters_and_preregistered_power"] or unknown or invalid_reviews or worst_bounds["difference"][0] <= 0 or interval["ci95_percentile"][0] is None or interval["ci95_percentile"][0] <= 0 or interval["difference"] is None or interval["difference"] < min_effect:
        status = "undetermined"
    else:
        status = "improved"
    coverage = {"assignment_rows": assignment_rows, "unique_assigned_tasks": len(tasks), "event_tasks": len({str(e.get("task_id")) for e in events if str(e.get("task_id")) in tasks}), "reviewed_tasks": len(reviews), "unknown_review_tasks": sum(r.get("verdict") == "unknown" for r in reviews.values()), "invalid_review_tasks": len(invalid_reviews), "unassigned_event_rows": sum(str(e.get("task_id")) not in tasks for e in events)}
    return {"schema": "hippo-adoption-trial/v1", "counts": counts, "coverage": coverage, "intervals": {primary: interval}, "decision": {"status": status, "primary": primary, "worst_case_missing_outcome_bounds": worst_bounds}, "reasons": reasons}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="frozen JSON assignment/events/reviews/preregistration file")
    args = parser.parse_args(argv)
    try:
        with args.input.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        _require(isinstance(data, dict), "input root must be an object")
        print(json.dumps(compare(data), sort_keys=True, separators=(",", ":")))
        return 0
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        print(f"compare_adoption: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
