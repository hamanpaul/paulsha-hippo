from paulsha_hippo.retrieval_trial import freeze_trial, score_trial


def _fixture(n=1):
    snapshot = [{"slice_id": f"s{i}", "authorized": True, "active": True,
                 "captured_at": "2026-01-01", "project": "p", "source_id": f"src{i}"} for i in range(n)]
    task = {"task_id": "t", "project": "p", "source_id": "task-source", "as_of": "2026-02-01",
            "solvable": True, "language": "zh"}
    arms = {name: {"t": {"candidates": [f"s{i}" for i in range(n)],
                          "delivered": [f"s{i}" for i in range(min(3, n))]}}
            for name in ("A", "A-prime", "B")}
    return snapshot, [task], arms


def test_no_hindsight_or_untrusted_source_and_replay_hash():
    snapshot, tasks, arms = _fixture(6)
    snapshot.extend([
        {"slice_id": "future", "authorized": True, "active": True, "captured_at": "2027-01-01", "project": "p", "source_id": "x"},
        {"slice_id": "same", "authorized": True, "active": True, "captured_at": "2026-01-01", "project": "p", "source_id": "task-source"},
        {"slice_id": "private", "authorized": False, "active": True, "captured_at": "2026-01-01", "project": "p", "source_id": "x"},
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
    assert result["decision"] == "evaluate_thresholds"
    assert result["aggregate"]["B"]["sent"] == 3
    missing = dict(labels)
    missing.pop(next(iter(missing)))
    assert score_trial(frozen, missing, {"required_solvable": 1, "required_unsolvable": 0})["decision"] == "undetermined"


def test_precision_is_pooled_across_questions():
    snapshot, tasks, arms = _fixture(1)
    snapshot += [{**snapshot[0], "slice_id": "s1", "source_id": "src1"}]
    tasks = [{**tasks[0], "task_id": "t1"}, {**tasks[0], "task_id": "t2"}]
    arms = {arm: {tid: {"candidates": ["s0", "s1"], "delivered": ["s0", "s1"]}
                  for tid in ("t1", "t2")} for arm in ("A", "A-prime", "B")}
    frozen = freeze_trial(snapshot, tasks, arms)
    labels = {}
    for task in frozen["tasks"]:
        for index, blind in enumerate(task["arms"]["B"]["delivered"]):
            labels[blind] = "applicable" if index == 0 else "irrelevant"
    report = score_trial(frozen, labels, {"required_solvable": 2, "required_unsolvable": 0})
    assert report["aggregate"]["B"]["applicable"] == 2
    assert report["aggregate"]["B"]["sent"] == 4
    assert report["aggregate"]["B"]["precision_at_3"] == 0.5
