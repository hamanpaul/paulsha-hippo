from __future__ import annotations

import json
import subprocess
import sys
import pytest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "custom-skills/hippo-memory-kpi/scripts/compare_adoption.py"


def run(tmp_path, data):
    source = tmp_path / "trial.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), str(source)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def sync_manifest(data):
    data["preregistered"]["assignment_manifest"] = [
        {key: row[key] for key in ("task_id", "arm", "cluster_id", "stratum", "session_id", "paired_id") if key in row}
        for row in data["assignments"] if not row.get("retry")
    ]


def base():
    assignments = []
    reviews = []
    events = []
    for arm in ("control", "treatment"):
        for i in range(32):
            task = f"{arm}-{i}"
            assignments.append({"task_id": task, "cluster_id": f"{arm}-g{i}", "arm": arm, "stratum": "docs"})
            reviews.append({"task_id": task, "verdict": "correct",
                            "acceptance_improved": arm == "treatment", "cost": 0,
                            "manual_approval_required": False, "manual_approval_obtained": False,
                            "rescue_minutes": 0, "wait_minutes": 0, "extra_usage": 0,
                            "repeat_failures": 0})
            events += [
                {"task_id": task, "tool": "cli", "session_id": f"session-{task}", "type": "offer", "candidate_id": f"c{i}", "ts": 1},
                {"task_id": task, "tool": "cli", "session_id": f"session-{task}", "type": "read", "candidate_id": f"c{i}", "source": "hook", "ts": 2},
                {"task_id": task, "tool": "cli", "session_id": f"session-{task}", "type": "applied", "candidate_id": f"c{i}", "ts": 3},
            ]
    preregistered = {"primary": "adoption", "minimum_effect": 0.01,
                              "minimum_clusters_per_arm_stratum": 30,
                              "power_required_clusters": 30, "bootstrap_replicates": 10000,
                              "seed": 148, "alpha": 0.05, "stratum_weights": {"docs": 1},
                              "version": {"model": "synthetic-v1", "notes": "synthetic-v1"},
                              "fixed_conditions": {"permissions": "same", "budget": "same"},
                              "end_time": "2030-01-01T00:00:00Z", "cost_limit": 1000,
                              "rescue_minutes_limit": 1000, "repeat_failure_limit": 100,
                              "engineering_evidence": [{"source_version": "synthetic-source-v1",
                                  "applicable_conditions": "synthetic condition", "action": "synthetic action",
                                  "acceptance_result": "passed"}]}
    preregistered["assignment_manifest"] = [
        {key: row[key] for key in ("task_id", "arm", "cluster_id", "stratum", "session_id", "paired_id") if key in row}
        for row in assignments
    ]
    return {"assignments": assignments, "events": events, "blind_reviews": reviews,
            "preregistered": preregistered}


def test_no_gain_by_denominator_shrink(tmp_path):
    data = base()
    # Retain every task-level adoption while removing un-read candidate events.
    # Denominators remain all initially assigned tasks; the trial must not improve.
    control_unread = data["assignments"][0]["task_id"]
    data["events"].append({"task_id": control_unread, "type": "offer", "candidate_id": "unread-only", "ts": 5})
    with_candidate = run(tmp_path, data)
    data["events"] = [e for e in data["events"] if not (e["task_id"] == control_unread and e["type"] == "offer" and e.get("candidate_id") == "unread-only")]
    report = run(tmp_path, data)
    before = with_candidate["counts"]["adoption"]["control"]
    after = report["counts"]["adoption"]["control"]
    assert after["assigned_tasks"] == before["assigned_tasks"] == 32
    assert after["strict_adopted_tasks"] == before["strict_adopted_tasks"] == 32
    assert report["decision"]["status"] != "improved"
    assert "assigned-task denominator" in " ".join(report["reasons"])


def test_adoption_endpoint_can_support_a_real_positive_trial(tmp_path):
    data = base()
    data["events"] = [event for event in data["events"] if event["task_id"].startswith("treatment-")]
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "improved"
    assert report["intervals"]["adoption"]["ci95_percentile"][0] > 0


def test_retries_keep_initial_assignment_and_tool_loss_is_missing(tmp_path):
    data = base()
    task = "treatment-0"
    data["assignments"].append({"task_id": task, "cluster_id": "treatment-g0", "arm": "control", "stratum": "docs", "retry": True})
    data["events"] = [e for e in data["events"] if e["task_id"] != task]
    data["events"].append({"task_id": task, "type": "tool_unavailable"})
    report = run(tmp_path, data)
    arm = report["counts"]["adoption"]["treatment"]
    assert arm["assigned_tasks"] == 32
    assert arm["tool_unavailable_tasks"] == 1
    assert arm["missing_outcome_tasks"] == 1
    assert report["coverage"]["assignment_rows"] == 65
    assert report["coverage"]["unique_assigned_tasks"] == 64


def test_retry_session_participates_in_cross_arm_contamination(tmp_path):
    data = base()
    data["assignments"].append({"task_id": "treatment-0", "cluster_id": "treatment-g0",
                                "arm": "treatment", "stratum": "docs", "retry": True,
                                "session_id": "session-control-0"})
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "stop"
    assert any("session crosses arms" in reason for reason in report["reasons"])


def test_contamination_stops_trial(tmp_path):
    data = base()
    data["events"].append({"task_id": "treatment-1", "type": "cross_arm_contamination"})
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "stop"
    assert any("contamination" in reason for reason in report["reasons"])


@pytest.mark.parametrize("kind", ["unauthorized_read", "unauthorized_access", "unauthorized_export", "cross_project_read"])
def test_unauthorized_access_and_external_export_stop_trial(tmp_path, kind):
    data = base()
    data["events"].append({"task_id": "treatment-1", "type": kind})
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "stop"
    assert any(kind in reason for reason in report["reasons"])


def test_zero_recommendations_stay_in_adoption_denominator(tmp_path):
    data = base()
    data["events"] = [e for e in data["events"] if e["task_id"] != "treatment-0"]
    report = run(tmp_path, data)
    assert report["counts"]["adoption"]["treatment"]["assigned_tasks"] == 32
    assert report["counts"]["adoption"]["treatment"]["zero_recommendation_tasks"] == 1
    assert report["counts"]["adoption"]["treatment"]["strict_adopted_tasks"] == 31


def test_severe_misuse_stops_trial_and_engineering_is_separate(tmp_path):
    data = base()
    data["blind_reviews"][0]["verdict"] = "severe_misuse"
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "stop"
    assert "engineering" in report["counts"]
    assert report["counts"]["engineering"]["off"]["assigned_tasks"] == 0


def test_same_input_is_replayable_and_underpowered_is_undetermined(tmp_path):
    data = base()
    data["preregistered"]["power_required_clusters"] = 40
    a, b = run(tmp_path, data), run(tmp_path, data)
    assert a == b
    assert a["decision"]["status"] == "undetermined"
    assert a["intervals"] == b["intervals"]


def test_paired_tasks_are_resampled_as_pairs(tmp_path):
    data = base()
    for index in range(32):
        data["assignments"][index]["paired_id"] = f"pair-{index}"
        data["assignments"][index + 32]["paired_id"] = f"pair-{index}"
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["intervals"]["adoption"]["paired_units_by_stratum"] == {"docs": 32}


def test_cross_arm_cluster_contamination_forces_stop(tmp_path):
    data = base()
    data["assignments"][32]["cluster_id"] = data["assignments"][0]["cluster_id"]
    sync_manifest(data)
    assert run(tmp_path, data)["decision"]["status"] == "stop"


def test_cross_arm_session_overlap_stops_and_invalid_review_is_unknown(tmp_path):
    data = base()
    data["assignments"][0]["session_id"] = "shared-session"
    data["assignments"][32]["session_id"] = "shared-session"
    sync_manifest(data)
    assert run(tmp_path, data)["decision"]["status"] == "stop"
    data = base()
    data["events"].extend([
        {"task_id": "control-0", "tool": "cli", "session_id": "same-session", "type": "offer", "candidate_id": "x", "ts": 10},
        {"task_id": "treatment-0", "tool": "cli", "session_id": "same-session", "type": "offer", "candidate_id": "x", "ts": 10},
    ])
    assert run(tmp_path, data)["decision"]["status"] == "stop"
    data = base()
    data["preregistered"]["primary"] = "blind_correct"
    data["preregistered"]["minimum_effect"] = 0.01
    for row in data["assignments"]:
        row["arm"] = "off" if row["arm"] == "control" else "on"
    sync_manifest(data)
    data["blind_reviews"][32]["verdict"] = "invalid"
    data["blind_reviews"][0]["verdict"] = "incorrect"
    assert run(tmp_path, data)["decision"]["status"] == "undetermined"


def test_engineering_positive_and_missing_off_on_are_not_misclassified(tmp_path):
    data = base()
    data["assignments"] = []
    data["events"] = []
    data["blind_reviews"] = []
    for arm in ("off", "on"):
        for i in range(32):
            task = f"{arm}-{i}"
            data["assignments"].append({"task_id": task, "cluster_id": f"{arm}-{i}", "arm": arm, "paired_id": f"pair-{i}"})
            data["blind_reviews"].append({"task_id": task, "verdict": "incorrect" if arm == "off" else "correct",
                                           "acceptance_improved": arm == "on", "cost": 0,
                                           "manual_approval_required": False, "manual_approval_obtained": False,
                                           "rescue_minutes": 0, "wait_minutes": 0, "extra_usage": 0,
                                           "repeat_failures": 0})
    sync_manifest(data)
    data["preregistered"]["stratum_weights"] = {"unknown": 1}
    data["preregistered"].update(primary="blind_correct", minimum_effect=0.1)
    data["preregistered"]["stratum_weights"] = {"unknown": 1}
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "improved"
    assert report["counts"]["engineering"]["off"]["strict_adoption_rate"] is None
    data["blind_reviews"] = [r for r in data["blind_reviews"] if r["task_id"] not in {"off-0", "on-0"}]
    assert run(tmp_path, data)["decision"]["status"] == "undetermined"


def test_equal_strict_adoption_counts_cannot_improve_with_smaller_denominator(tmp_path):
    data = base()
    for i in range(32):
        task = f"control-extra-{i}"
        data["assignments"].append({"task_id": task, "cluster_id": task, "arm": "control", "stratum": "docs"})
        data["blind_reviews"].append({"task_id": task, "verdict": "correct", "acceptance_improved": False,
            "cost": 0, "manual_approval_required": False, "manual_approval_obtained": False,
            "rescue_minutes": 0, "wait_minutes": 0, "extra_usage": 0, "repeat_failures": 0})
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["counts"]["adoption"]["control"]["assigned_tasks"] == 64
    assert report["counts"]["adoption"]["treatment"]["assigned_tasks"] == 32
    assert report["counts"]["adoption"]["control"]["strict_adopted_tasks"] == 32
    assert report["counts"]["adoption"]["treatment"]["strict_adopted_tasks"] == 32
    assert report["decision"]["status"] == "undetermined"


def test_unknown_blind_verdicts_cannot_pass_independent_guardrail(tmp_path):
    data = _engineering_fixture(base())
    for review in data["blind_reviews"]:
        review["verdict"] = "unknown"
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "undetermined"
    assert report["decision"]["worst_case_missing_outcome_bounds"]["difference"] == [-1, 1]


def test_presentation_primary_uses_control_treatment_blind_reviews(tmp_path):
    data = _engineering_fixture(base())
    for assignment in data["assignments"]:
        assignment["arm"] = "control" if assignment["arm"] == "off" else "treatment"
        assignment.pop("paired_id", None)
    for review in data["blind_reviews"]:
        review["verdict"] = "incorrect" if review["task_id"].startswith("off-") else "correct"
        review["acceptance_improved"] = review["task_id"].startswith("on-")
    sync_manifest(data)
    data["preregistered"].update(primary="presentation", stratum_weights={"unknown": 1})
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "improved"
    assert report["decision"]["primary"] == "presentation"
    assert report["intervals"]["presentation"]["difference"] == 1
    assert report["counts"]["adoption"]["control"]["strict_adopted_tasks"] == 0
    for review in data["blind_reviews"]:
        review["verdict"] = "unknown"
    unknown_report = run(tmp_path, data)
    assert unknown_report["counts"]["adoption"]["control"]["missing_outcome_tasks"] == 32
    assert unknown_report["decision"]["status"] == "undetermined"


def test_presentation_equal_correct_count_with_smaller_treatment_denominator_is_not_gain(tmp_path):
    data = _engineering_fixture(base())
    for assignment in data["assignments"]:
        assignment["arm"] = "control" if assignment["arm"] == "off" else "treatment"
        assignment.pop("paired_id", None)
    for review in data["blind_reviews"]:
        review["verdict"] = "correct"
        review["acceptance_improved"] = review["task_id"].startswith("on-")
    for i in range(32):
        task = f"control-extra-{i}"
        data["assignments"].append({"task_id": task, "cluster_id": task, "arm": "control", "stratum": "unknown"})
        data["blind_reviews"].append({"task_id": task, "verdict": "incorrect", "acceptance_improved": False,
            "cost": 0, "manual_approval_required": False, "manual_approval_obtained": False,
            "rescue_minutes": 0, "wait_minutes": 0, "extra_usage": 0, "repeat_failures": 0})
    sync_manifest(data)
    data["preregistered"].update(primary="presentation", stratum_weights={"unknown": 1})
    report = run(tmp_path, data)
    assert report["counts"]["adoption"]["control"]["assigned_tasks"] == 64
    assert report["counts"]["adoption"]["control"]["blind_correct_tasks"] == 32
    assert report["counts"]["adoption"]["treatment"]["assigned_tasks"] == 32
    assert report["counts"]["adoption"]["treatment"]["blind_correct_tasks"] == 32
    assert report["decision"]["status"] == "undetermined"
    assert any("presentation" in reason and "count" in reason for reason in report["reasons"])


@pytest.mark.parametrize("verdict", ["unknown", "invalid"])
def test_adoption_unknown_or_invalid_blind_verdict_has_reason(tmp_path, verdict):
    data = base()
    data["events"] = [event for event in data["events"] if event["task_id"].startswith("treatment-")]
    for review in data["blind_reviews"]:
        review["verdict"] = verdict
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "undetermined"
    joined = " ".join(report["reasons"])
    assert joined
    assert ("independent blind review" in joined) or ("invalid blind review" in joined)


def test_invalid_review_duplicate_and_incomplete_pairs_cannot_drop_itt(tmp_path):
    data = base()
    data["blind_reviews"][0]["verdict"] = "made-up"
    data["assignments"][0]["paired_id"] = "orphan"
    sync_manifest(data)
    report = run(tmp_path, data)
    interval = report["intervals"]["adoption"]
    assert interval["clusters_by_stratum_arm"]["docs"]["control"] == 32
    assert report["coverage"]["invalid_review_tasks"] == 1
    data["blind_reviews"].append({"task_id": "control-0", "verdict": "correct"})
    source = tmp_path / "duplicate.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), str(source)], capture_output=True, text=True)
    assert result.returncode == 2 and "duplicate blind review" in result.stderr


def test_floor_timestamp_and_session_attribution(tmp_path):
    data = base()
    data["events"] = []
    for task in ("control-0", "treatment-0"):
        suffix = task
        data["events"] += [
            {"task_id": task, "tool": "x", "session_id": f"s1-{suffix}", "type": "offer", "candidate_id": "n", "ts": 1},
            {"task_id": task, "tool": "x", "session_id": f"s2-{suffix}", "type": "read", "candidate_id": "n", "source": "hook", "ts": 2},
            {"task_id": task, "tool": "x", "session_id": f"s1-{suffix}", "type": "applied", "candidate_id": "n", "ts": 3},
            {"task_id": task, "type": "retry"},
        ]
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "undetermined"
    assert report["counts"]["adoption"]["control"]["retry_event_count"] == 1
    assert report["counts"]["adoption"]["control"]["strict_adopted_tasks"] == 0
    assert report["counts"]["adoption"]["control"]["unread_candidate_events"] == 1


def test_tool_session_and_equal_timestamp_never_complete_strict_chain(tmp_path):
    data = base()
    target = "treatment-0"
    for event in data["events"]:
        if event["task_id"] == target and event["type"] == "read":
            event["tool"] = "other-tool"
    report = run(tmp_path, data)
    assert report["counts"]["adoption"]["treatment"]["strict_adopted_tasks"] == 31
    data = base()
    for event in data["events"]:
        if event["task_id"] == target and event["type"] == "applied":
            event["ts"] = 2
    report = run(tmp_path, data)
    assert report["counts"]["adoption"]["treatment"]["strict_adopted_tasks"] == 31


def test_small_cluster_override_is_rejected(tmp_path):
    data = base()
    data["assignments"] = data["assignments"][:4]
    data["events"] = [event for event in data["events"] if event["task_id"] in {"control-0", "control-1", "treatment-0", "treatment-1"}]
    data["blind_reviews"] = data["blind_reviews"][:2] + data["blind_reviews"][32:34]
    sync_manifest(data)
    data["preregistered"]["stratum_weights"] = {"docs": 1}
    data["preregistered"]["minimum_clusters_per_arm_stratum"] = 1
    data["preregistered"]["power_required_clusters"] = 1
    source = tmp_path / "small.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), str(source)], capture_output=True, text=True)
    assert result.returncode == 2
    assert "must be at least 30" in result.stderr
    assert "Traceback" not in result.stderr


def test_nonfinite_timestamp_is_cli_error(tmp_path):
    data = base()
    data["events"].append({"task_id": "control-1", "type": "offer", "candidate_id": "bad", "ts": float("nan")})
    source = tmp_path / "nan.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), str(source)], capture_output=True, text=True)
    assert result.returncode == 2 and "finite number" in result.stderr


@pytest.mark.parametrize("field,value", [("assignments", {}), ("events", [None]), ("blind_reviews", [None])])
def test_malformed_containers_have_cli_error_code(tmp_path, field, value):
    data = base()
    data[field] = value
    source = tmp_path / "bad.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), str(source)], capture_output=True, text=True)
    assert result.returncode == 2


def test_worst_case_bounds_count_missing_tasks_once(tmp_path):
    data = base()
    data["events"] = [
        event for event in data["events"]
        if (event["task_id"].startswith("control-") and int(event["task_id"].split("-")[1]) < 10)
        or (event["task_id"].startswith("treatment-") and 0 < int(event["task_id"].split("-")[1]) < 20)
    ]
    data["events"].append({"task_id": "treatment-0", "type": "tool_unavailable"})
    report = run(tmp_path, data)
    # Treatment has 19 known successes, one unknown, and 12 known failures;
    # control has 10 known successes and 22 known failures.
    assert report["decision"]["worst_case_missing_outcome_bounds"]["difference"] == [9 / 32, 10 / 32]


def test_zero_missing_worst_case_bounds_use_stratified_weights(tmp_path):
    data = base()
    data["assignments"] = []
    data["events"] = []
    for stratum, count, control_successes, treatment_successes in (
        ("large", 40, 32, 36), ("small", 30, 0, 12),
    ):
        for arm, successes in (("control", control_successes), ("treatment", treatment_successes)):
            for i in range(count):
                task = f"{stratum}-{arm}-{i}"
                data["assignments"].append({"task_id": task, "cluster_id": task, "arm": arm, "stratum": stratum})
                if i < successes:
                    data["events"].extend([
                            {"task_id": task, "tool": "cli", "session_id": f"session-{task}", "type": "offer", "candidate_id": "c", "ts": 1},
                            {"task_id": task, "tool": "cli", "session_id": f"session-{task}", "type": "read", "candidate_id": "c", "source": "hook", "ts": 2},
                            {"task_id": task, "tool": "cli", "session_id": f"session-{task}", "type": "applied", "candidate_id": "c", "ts": 3},
                    ])
    sync_manifest(data)
    data["preregistered"]["stratum_weights"] = {"large": 0.5, "small": 0.5}
    data["preregistered"]["bootstrap_replicates"] = 10000
    report = run(tmp_path, data)
    expected = (4 / 40 + 12 / 30) / 2
    bounds = report["decision"]["worst_case_missing_outcome_bounds"]["difference"]
    assert bounds == pytest.approx([expected, expected])
    assert "worst-case missing-outcome bounds include no effect" not in " ".join(report["reasons"])


@pytest.mark.parametrize("field,value", [
    ("seed", None), ("seed", True), ("seed", 1.5),
    ("bootstrap_replicates", None), ("bootstrap_replicates", False),
    ("minimum_clusters_per_arm_stratum", None), ("minimum_clusters_per_arm_stratum", True),
    ("power_required_clusters", None), ("power_required_clusters", 1.5),
])
def test_malformed_preregistered_integers_are_cli_errors(tmp_path, field, value):
    data = base()
    data["preregistered"][field] = value
    source = tmp_path / "bad-preregistered.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), str(source)], capture_output=True, text=True)
    assert result.returncode == 2
    assert "must be an integer" in result.stderr
    assert "Traceback" not in result.stderr


def test_orphan_retry_is_cli_error_instead_of_shrinking_itt(tmp_path):
    data = base()
    data["assignments"].append({"task_id": "orphan", "cluster_id": "orphan", "arm": "treatment", "retry": True})
    source = tmp_path / "orphan-retry.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), str(source)], capture_output=True, text=True)
    assert result.returncode == 2
    assert "retry assignment orphan has no initial assignment" in result.stderr
    assert "Traceback" not in result.stderr


def test_missing_preregistration_cannot_claim_improvement(tmp_path):
    data = base()
    data["preregistered"] = {"primary": "adoption", "minimum_effect": 0}
    source = tmp_path / "incomplete-registration.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), str(source)], capture_output=True, text=True)
    assert result.returncode == 2
    assert "preregistered.minimum_clusters_per_arm_stratum is required" in result.stderr
    assert "Traceback" not in result.stderr


def test_shared_session_merges_clusters_and_independent_guardrails_block(tmp_path):
    data = base()
    # Each assignment names a different cluster, but shared sessions connect
    # treatment tasks into one independent unit.
    for i in range(32):
        data["assignments"][32 + i]["session_id"] = "treatment-shared"
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "undetermined"
    assert report["intervals"]["adoption"]["clusters_by_stratum_arm"]["docs"]["treatment"] == 1

    data = base()
    data["blind_reviews"][32]["acceptance_improved"] = False
    data["blind_reviews"][32]["cost"] = 1001
    assert run(tmp_path, data)["decision"]["status"] == "undetermined"
    data = base()
    data["blind_reviews"][32]["manual_approval_required"] = True
    assert run(tmp_path, data)["decision"]["status"] == "undetermined"
    data["blind_reviews"][32]["verdict"] = "severe_misuse"
    assert run(tmp_path, data)["decision"]["status"] == "stop"


def test_session_identity_is_shared_across_tools_for_assignment_independence(tmp_path):
    data = base()
    for i in range(32):
        data["assignments"][i]["session_id"] = f"s-{i}"
        data["assignments"][32 + i]["session_id"] = f"s-{i}"
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "stop"
    assert any("session crosses arms" in reason for reason in report["reasons"])


@pytest.mark.parametrize("field", ["tool", "session_id"])
def test_missing_strict_attribution_fields_do_not_credit_adoption(tmp_path, field):
    data = base()
    for row in data["events"]:
        if row["task_id"] == "treatment-0":
            row.pop(field)
    report = run(tmp_path, data)
    assert report["counts"]["adoption"]["treatment"]["strict_adopted_tasks"] == 31


def test_missing_tool_and_session_both_do_not_complete_strict_chain(tmp_path):
    data = base()
    for row in data["events"]:
        if row["task_id"] == "treatment-0":
            row.pop("tool")
            row.pop("session_id")
    report = run(tmp_path, data)
    assert report["counts"]["adoption"]["treatment"]["strict_adopted_tasks"] == 31


def test_assignment_session_links_event_session_components(tmp_path):
    data = base()
    data["assignments"][0]["session_id"] = "bridge"
    data["events"].append({"task_id": "treatment-0", "tool": "cli", "session_id": "bridge", "type": "offer", "candidate_id": "x", "ts": 10})
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "stop"
    assert any("crosses arms" in reason for reason in report["reasons"])

    data = base()
    data["assignments"][0]["session_id"] = "same-arm-bridge"
    data["events"].append({"task_id": "control-1", "tool": "cli", "session_id": "same-arm-bridge", "type": "offer", "candidate_id": "x", "ts": 10})
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["intervals"]["adoption"]["clusters_by_stratum_arm"]["docs"]["control"] == 31


def _engineering_fixture(data):
    data["assignments"] = []
    data["events"] = []
    data["blind_reviews"] = []
    for i in range(32):
        for arm, verdict in (("off", "incorrect"), ("on", "correct")):
            task = f"{arm}-{i}"
            data["assignments"].append({"task_id": task, "cluster_id": task, "arm": arm, "stratum": "unknown", "paired_id": f"pair-{i}"})
            data["blind_reviews"].append({"task_id": task, "verdict": verdict, "acceptance_improved": arm == "on", "cost": 0,
                "manual_approval_required": False, "manual_approval_obtained": False, "rescue_minutes": i, "wait_minutes": i + 1,
                "extra_usage": i + 2, "repeat_failures": i % 2})
    sync_manifest(data)
    data["preregistered"].update(primary="blind_correct", minimum_effect=0.1, stratum_weights={"unknown": 1})
    return data


def test_engineering_requires_complete_pairs_and_shared_cluster_counts_once(tmp_path):
    data = _engineering_fixture(base())
    assert run(tmp_path, data)["decision"]["status"] == "improved"
    data["assignments"][0].pop("paired_id")
    sync_manifest(data)
    assert run(tmp_path, data)["decision"]["status"] == "undetermined"
    data = _engineering_fixture(base())
    data["assignments"][2]["cluster_id"] = data["assignments"][0]["cluster_id"]
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["decision"]["status"] == "improved"
    assert report["intervals"]["blind_correct"]["paired_units_by_stratum"]["unknown"] == 31


def test_report_includes_independent_guardrail_totals_and_acceptance_rate(tmp_path):
    data = _engineering_fixture(base())
    report = run(tmp_path, data)
    off = report["counts"]["engineering"]["off"]
    on = report["counts"]["engineering"]["on"]
    assert off["rescue_minutes_total"] == sum(range(32))
    assert on["wait_minutes_total"] == sum(i + 1 for i in range(32))
    assert on["extra_usage_total"] == sum(i + 2 for i in range(32))
    assert on["repeat_failures_total"] == sum(i % 2 for i in range(32))
    assert report["counts"]["engineering"]["acceptance_gain"] == 1


def test_acceptance_gains_are_computed_per_comparison(tmp_path):
    data = base()
    for i in range(32):
        for arm in ("off", "on"):
            task = f"{arm}-{i}"
            data["assignments"].append({"task_id": task, "cluster_id": task, "arm": arm,
                                        "stratum": "docs", "paired_id": f"pair-{i}"})
            data["blind_reviews"].append({"task_id": task, "verdict": "correct",
                "acceptance_improved": arm == "off", "cost": 0,
                "manual_approval_required": False, "manual_approval_obtained": False,
                "rescue_minutes": 0, "wait_minutes": 0, "extra_usage": 0, "repeat_failures": 0})
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["counts"]["adoption"]["acceptance_gain"] == 1
    assert report["counts"]["engineering"]["acceptance_gain"] == -1
    assert run(tmp_path, base())["counts"]["engineering"]["acceptance_gain"] is None


def test_paired_clusters_with_unpaired_tasks_count_once(tmp_path):
    data = _engineering_fixture(base())
    data["assignments"] = []
    data["blind_reviews"] = []
    for i in range(15):
        for arm, verdict in (("off", "incorrect"), ("on", "correct")):
            cluster = f"{arm}-cluster-{i}"
            for suffix, paired_id in (("paired", f"pair-{i}"), ("unpaired", None)):
                task = f"{arm}-{i}-{suffix}"
                row = {"task_id": task, "cluster_id": cluster, "arm": arm, "stratum": "unknown"}
                if paired_id:
                    row["paired_id"] = paired_id
                data["assignments"].append(row)
                data["blind_reviews"].append({"task_id": task, "verdict": verdict,
                    "acceptance_improved": arm == "on", "cost": 0,
                    "manual_approval_required": False, "manual_approval_obtained": False,
                    "rescue_minutes": 0, "wait_minutes": 0, "extra_usage": 0, "repeat_failures": 0})
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["intervals"]["blind_correct"]["clusters_by_stratum_arm"]["unknown"] == {"off": 15, "on": 15}
    assert report["decision"]["status"] == "undetermined"


def test_acceptance_guard_compares_weighted_rates_not_raw_counts(tmp_path):
    data = base()
    # Make treatment have more raw successes while its success rate is lower.
    data["assignments"] = data["assignments"][:30] + data["assignments"][32:72]
    data["events"] = []
    data["blind_reviews"] = data["blind_reviews"][:30] + data["blind_reviews"][32:72]
    for i, row in enumerate(data["assignments"]):
        arm = row["arm"]
        data["blind_reviews"][i]["acceptance_improved"] = (i < 30) if arm == "control" else (i < 61)
    sync_manifest(data)
    report = run(tmp_path, data)
    assert report["counts"]["adoption"]["acceptance_gain"] == pytest.approx(31 / 32 - 1)
    assert report["decision"]["status"] != "improved"
