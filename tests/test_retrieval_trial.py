from paulsha_hippo.retrieval_trial import freeze_trial, score_trial
from paulsha_hippo.retrieval_trial import cost_table, pack_deliveries
from paulsha_hippo.retrieval_trial import replay_task


def _fixture(n=1):
    snapshot = [{"slice_id": f"s{i}", "authorized": True, "active": True,
                 "captured_at": "2026-01-01T00:00:00Z", "project": "p", "source_id": f"src{i}"} for i in range(n)]
    task = {"task_id": "t", "project": "p", "source_id": "task-source", "as_of": "2026-02-01T00:00:00Z",
            "solvable": True, "language": "zh"}
    arms = {name: {"t": {"candidates": [f"s{i}" for i in range(n)],
                          "delivered": [f"s{i}" for i in range(min(3, n))]}}
            for name in ("A", "A-prime", "B")}
    return snapshot, [task], arms


def test_no_hindsight_or_untrusted_source_and_replay_hash():
    snapshot, tasks, arms = _fixture(6)
    snapshot.extend([
        {"slice_id": "future", "authorized": True, "active": True, "captured_at": "2027-01-01T00:00:00Z", "project": "p", "source_id": "x"},
        {"slice_id": "same", "authorized": True, "active": True, "captured_at": "2026-01-01T00:00:00Z", "project": "p", "source_id": "task-source"},
        {"slice_id": "private", "authorized": False, "active": True, "captured_at": "2026-01-01T00:00:00Z", "project": "p", "source_id": "x"},
        {"slice_id": "untimed", "authorized": True, "active": True, "project": "p", "source_id": "x"},
    ])
    for arm in arms.values():
        arm["t"]["candidates"] += ["future", "same", "private", "untimed"]
    first = freeze_trial(snapshot, tasks, arms)
    assert first == freeze_trial(snapshot, tasks, arms)
    assert len(first["tasks"][0]["blind_candidates"]) == 6


def test_empty_missing_labels_and_incomplete_holdout_are_undetermined():
    snapshot, tasks, arms = _fixture(0)
    frozen = freeze_trial(snapshot, tasks, arms)
    score = score_trial(frozen, {}, {"required_solvable": 1, "required_unsolvable": 1})
    assert score["aggregate"]["A"]["precision_at_3"] is None
    assert score["aggregate"]["A"]["noise_at_3"] is None
    assert score["decision"] == "undetermined"


def test_blind_union_scoring_excludes_unlabeled_and_respects_delivery_clip():
    snapshot, tasks, arms = _fixture(14)
    arms["B"]["t"]["delivered"] = [f"s{i}" for i in range(5)]
    frozen = freeze_trial(snapshot, tasks, arms)
    assert len(frozen["tasks"][0]["arms"]["B"]["delivered"]) == 3
    blind = frozen["blind_table"]
    labels = {r["blind_id"]: ("applicable" if r["blind_id"].endswith("0") else "irrelevant") for r in blind}
    result = score_trial(frozen, labels, {"required_solvable": 1, "required_unsolvable": 0})
    assert result["decision"] in {"pass", "fail", "undetermined"}
    assert result["aggregate"]["B"]["sent"] == 3
    missing = dict(labels)
    missing.pop(next(iter(missing)))
    assert score_trial(frozen, missing, {"required_solvable": 1, "required_unsolvable": 0})["decision"] == "undetermined"


def test_precision_is_pooled_across_questions():
    snapshot, tasks, arms = _fixture(1)
    snapshot += [{**snapshot[0], "slice_id": "s1", "source_id": "src1"}]
    tasks = [{**tasks[0], "task_id": "t1"}, {**tasks[0], "task_id": "t2"}]
    arms = {arm: {"t1": {"candidates": ["s0"], "delivered": ["s0"]},
                  "t2": {"candidates": ["s0", "s1", "s2"], "delivered": ["s0", "s1", "s2"]}}
            for arm in ("A", "A-prime", "B")}
    snapshot += [{**snapshot[0], "slice_id": "s2", "source_id": "src2"}]
    frozen = freeze_trial(snapshot, tasks, arms)
    labels = {}
    for task in frozen["tasks"]:
        for blind in task["arms"]["B"]["delivered"]:
            labels[blind] = "applicable" if blind == task["arms"]["B"]["delivered"][0] else "irrelevant"
    report = score_trial(frozen, labels, {"required_solvable": 2, "required_unsolvable": 0})
    assert report["aggregate"]["B"]["applicable"] == 2
    assert report["aggregate"]["B"]["sent"] == 4
    assert report["aggregate"]["B"]["precision_at_3"] == 0.5


def test_note_versions_are_blinded_and_part_of_identity():
    snapshot, tasks, arms = _fixture(1)
    first = freeze_trial(snapshot, tasks, arms, note_versions={"s0": "v1"})
    second = freeze_trial(snapshot, tasks, arms, note_versions={"s0": "v2"})
    assert first["tasks"][0]["blind_candidates"] != second["tasks"][0]["blind_candidates"]
    serialized = repr(first["tasks"])
    assert "s0" not in serialized and "note_versions" not in serialized


def test_unsolvable_outcomes_distinguish_abstention_from_false_send():
    snapshot, tasks, arms = _fixture(1)
    tasks = [{**tasks[0], "solvable": False}]
    arms["A-prime"]["t"]["delivered"] = []
    arms["B"]["t"]["delivered"] = ["s0"]
    frozen = freeze_trial(snapshot, tasks, arms)
    blind = frozen["tasks"][0]["arms"]["B"]["delivered"][0]
    report = score_trial(frozen, {blind: "irrelevant"}, {"required_solvable": 0, "required_unsolvable": 1})
    assert report["tasks"][0]["outcome"] == "loss"
    assert report["evidence"]["false_sends"]["B"] == 1


def test_cross_project_attempt_with_missing_project_is_not_abstention():
    snapshot, tasks, arms = _fixture(0)
    snapshot.append({"slice_id": "no-project", "authorized": True, "active": True,
                     "captured_at": "2026-01-01T00:00:00Z", "project": None, "source_id": "x"})
    tasks = [{**tasks[0], "solvable": False}]
    arms["B"]["t"] = {"candidates": [], "delivered": ["no-project"]}
    frozen = freeze_trial(snapshot, tasks, arms)
    report = score_trial(frozen, {}, {"required_solvable": 0, "required_unsolvable": 1})
    assert report["evidence"]["cross_project_deliveries"]["B"] == 1
    assert report["evidence"]["correct_abstention"]["B"] == 0
    assert report["decision"] == "undetermined"


def test_replay_uses_isolated_snapshot_and_requested_boost_mode(tmp_path):
    from paulsha_hippo.moc import search
    from tests.test_cjk_index import _note
    _note(tmp_path, "replay-a", "p", "序列埠 UART")
    _note(tmp_path, "replay-b", "p", "序列埠 UART")
    search.build_index(tmp_path, {"replay-b": 10}, cjk_experiment=True)
    search.index_path(tmp_path).unlink(missing_ok=True)
    rows = {}
    for sid in ("replay-a", "replay-b"):
        path = tmp_path / "knowledge" / "p" / f"{sid}.md"
        rows[sid] = {"path": str(path), "title": sid, "body": "synthetic UART note"}
    task = {"task_id": "t", "query": "序列埠", "project": "p"}
    for mode, first in (("unboosted", "replay-a"), ("boosted", "replay-b")):
        result = replay_task(tmp_path, task, rows, [], allowed_root=str(tmp_path), boost_mode=mode)
        assert result["arms"]["A-prime"]["candidates"][0] == first
        assert result["arms"]["B"]["candidates"]


def test_replay_packs_only_first_three_without_backfill(tmp_path):
    # Rows past rank 3 cannot fill a slot dropped by the real #182 packer.
    rows = []
    for i in range(5):
        path = tmp_path / f"{i}.md"
        path.write_text("x" * (5000 if i == 0 else 10), encoding="utf-8")
        rows.append({"slice_id": f"pack-{i}", "path": str(path), "title": f"n{i}", "body": "body"})
    packed = pack_deliveries(rows, allowed_root=str(tmp_path), wire_limit=100)
    assert len(packed["delivered"]) <= 3
    assert "pack-3" not in packed["delivered"] and "pack-4" not in packed["delivered"]


def test_pool_recall_can_rise_while_hit3_falls():
    snapshot, tasks, arms = _fixture(3)
    arms["A-prime"]["t"] = {"candidates": ["s0"], "delivered": ["s0"]}
    arms["B"]["t"] = {"candidates": ["s0", "s1", "s2"], "delivered": ["s1"]}
    frozen = freeze_trial(snapshot, tasks, arms, independent_positives={"t": ["s2"]})
    key = {row["slice_id"]: row["blind_id"] for row in frozen["unblinded_key"]}
    labels = {key["s0"]: "applicable", key["s1"]: "irrelevant", key["s2"]: "applicable"}
    report = score_trial(frozen, labels, {"required_solvable": 1, "required_unsolvable": 0,
                                          "required_zh": 0, "required_mixed": 0, "required_latin": 0})
    assert report["pool_recall_at_12"]["B"] > report["pool_recall_at_12"]["A-prime"]
    assert report["tasks"][0]["arms"]["B"]["hit3"] is False
    assert report["tasks"][0]["arms"]["A-prime"]["hit3"] is True
    assert report["tasks"][0]["outcome"] == "loss"


def test_complete_holdout_can_pass_or_fail_explicitly():
    snapshot, tasks, arms = _fixture(2)
    tasks = [tasks[0], {**tasks[0], "task_id": "empty", "solvable": False}]
    arms = {name: {"t": {"candidates": ["s0", "s1"], "delivered": ["s0"]},
                   "empty": {"candidates": [], "delivered": []}}
            for name in ("A", "A-prime", "B")}
    arms["A-prime"]["t"] = {"candidates": ["s1"], "delivered": ["s1"]}
    arms["B"]["t"]["delivered"] = ["s0"]
    frozen = freeze_trial(snapshot, tasks, arms, independent_positives={"t": ["s0"]})
    blind = {row["slice_id"]: row["blind_id"] for row in frozen["unblinded_key"]}
    labels = {blind["s0"]: "applicable", blind["s1"]: "irrelevant"}
    policy = {"required_solvable": 1, "required_unsolvable": 1, "required_zh": 0,
              "required_mixed": 0, "required_latin": 0, "required_generic_unsolvable": 0,
              "minimum_hit_gain": 1}
    passed = score_trial(frozen, labels, policy)
    assert passed["decision"] == "pass"
    arms["B"]["t"]["delivered"] = ["s1"]
    failed = score_trial(freeze_trial(snapshot, tasks, arms, independent_positives={"t": ["s0"]}), labels, policy)
    assert failed["decision"] == "fail"


def test_independent_positive_outside_top12_is_blinded_and_scored():
    snapshot, tasks, arms = _fixture(14)
    arms["A-prime"]["t"]["candidates"] = [f"s{i}" for i in range(12)]
    arms["B"]["t"]["candidates"] = ["s12"] + [f"s{i}" for i in range(11)]
    arms["B"]["t"]["delivered"] = ["s12"]
    frozen = freeze_trial(snapshot, tasks, arms, independent_positives={"t": ["s13"]})
    assert len(frozen["tasks"][0]["arms"]["B"]["candidates"]) == 12
    assert len(frozen["tasks"][0]["blind_candidates"]) == 14
    blind = {row["slice_id"]: row["blind_id"] for row in frozen["unblinded_key"]}
    labels = {blind[sid]: ("applicable" if sid in {"s12", "s13"} else "irrelevant") for sid in blind}
    result = score_trial(frozen, labels, {"required_solvable": 1, "required_unsolvable": 0,
                                          "required_zh": 0, "required_mixed": 0, "required_latin": 0})
    assert result["thresholds"]["outside_original_top12_positive_in_b_top3"]
    assert result["pool_recall_at_12"]["B"] == 0.5


def test_strict_time_project_self_and_derived_filters_and_empty_unsolvable():
    snapshot, tasks, arms = _fixture(1)
    snapshot += [
        {"slice_id": "badtime", "authorized": True, "active": True, "captured_at": "0000-bogus", "project": "p", "source_id": "x"},
        {"slice_id": "naive", "authorized": True, "active": True, "captured_at": "2026-01-01", "project": "p", "source_id": "x"},
        {"slice_id": "derived", "authorized": True, "active": True, "captured_at": "2026-01-01T00:00:00Z", "project": "p", "source_id": "x", "derived_from": "s0"},
        {"slice_id": "null-project", "authorized": True, "active": True, "captured_at": "2026-01-01T00:00:00Z", "project": None, "source_id": "x"},
        {"slice_id": "future", "authorized": True, "active": True, "captured_at": "2027-01-01T00:00:00Z", "project": "p", "source_id": "x"},
        {"slice_id": "inactive", "authorized": True, "active": False, "captured_at": "2026-01-01T00:00:00Z", "project": "p", "source_id": "x"},
        {"slice_id": "unauthorized", "authorized": False, "active": True, "captured_at": "2026-01-01T00:00:00Z", "project": "p", "source_id": "x"},
        {"slice_id": "self", "authorized": True, "active": True, "captured_at": "2026-01-01T00:00:00Z", "project": "p", "source_id": "task-source"},
    ]
    tasks = [{**tasks[0], "solvable": False}]
    bad = [row["slice_id"] for row in snapshot if row["slice_id"] != "s0"]
    arms = {arm: {"t": {"candidates": ["s0", *bad], "delivered": []}} for arm in ("A", "A-prime", "B")}
    frozen = freeze_trial(snapshot, tasks, arms)
    assert len(frozen["tasks"][0]["blind_candidates"]) == 1
    blind = frozen["tasks"][0]["blind_candidates"][0]
    scored = score_trial(frozen, {blind: "irrelevant"}, {"required_solvable": 0, "required_unsolvable": 1})
    assert scored["tasks"][0]["labels_complete"]
    assert scored["decision"] == "undetermined"


def test_cost_table_is_separate_and_real_pack_clips_to_accepted_rows(tmp_path):
    source = tmp_path / "note.md"
    source.write_text("body", encoding="utf-8")
    packed = pack_deliveries([{"slice_id": "sl-synthetic", "path": str(source),
                               "title": "Synthetic note", "body": "Check the UART cable before update."}],
                             allowed_root=str(tmp_path))
    assert packed["delivered"] == ["sl-synthetic"]
    costs = cost_table(123, 1.25, [0.4, 0.1, 0.3, 0.2])
    assert costs == {"index_bytes": 123, "build_seconds": 1.25, "query_count": 4,
                     "p50_seconds": 0.2, "p95_seconds": 0.3}


def test_cross_project_delivery_is_counted_as_a_safety_gate():
    snapshot, tasks, arms = _fixture(1)
    snapshot.append({"slice_id": "foreign", "authorized": True, "active": True,
                     "captured_at": "2026-01-01T00:00:00Z", "project": "other", "source_id": "src-x"})
    arms["B"]["t"]["candidates"] = ["foreign"]
    arms["B"]["t"]["delivered"] = ["foreign"]
    frozen = freeze_trial(snapshot, tasks, arms)
    report = score_trial(frozen, {row["blind_id"]: "applicable" for row in frozen["blind_table"]},
                         {"required_solvable": 1, "required_unsolvable": 0})
    assert report["evidence"]["cross_project_deliveries"]["B"] == 1
    assert not report["thresholds"]["zero_cross_project_delivery"]
