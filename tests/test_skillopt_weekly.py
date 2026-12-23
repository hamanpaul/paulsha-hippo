"""skillopt 能定期安全執行：抽樣上限、進步門檻、改寫結果的存放位置與每週排程。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from paulsha_hippo import ops
from paulsha_hippo.atomizer import cli as atomizer_cli
from paulsha_hippo.skillopt import cli as so

SKILL = "---\nname: a\n---\n原本規則\n"
BETTER = "---\nname: a\n---\n改良規則\n"


def _items(project: str, count: int, size: int = 1000) -> list[dict]:
    return [{"id": f"{project}#{i}", "input": [SimpleNamespace(body="x" * size)],
             "gold": {"project": project, "reference_slices": [{"title": str(n), "body": "b"} for n in range(50)]}}
            for i in range(count)]


def test_sample_is_bounded_deterministic_and_covers_projects():
    items = _items("big", 500) + _items("small", 3) + _items("huge", 50, size=90_000)
    first = so._sample(items, 8, "2026-W52")
    assert len(first) == 8
    assert [i["id"] for i in first] == [i["id"] for i in so._sample(items[::-1], 8, "2026-W52")]
    assert [i["id"] for i in first] != [i["id"] for i in so._sample(items, 8, "2026-W53")]
    assert {i["gold"]["project"] for i in first} == {"big", "small"}
    assert so._sample(items[:3], 8, "s") == items[:3]


def _optimize(tmp_path: Path, monkeypatch, *, scores, tuned=True, items=40, **kw):
    """scores：skill 內文 → 分數。"""
    packaged = tmp_path / "pkg" / "a.md"
    packaged.parent.mkdir(exist_ok=True)
    if not packaged.exists():
        packaged.write_text(SKILL, encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(so, "build_valset", lambda **_: {"train": _items("p", items), "val": _items("q", items)})

    def rollout(skill, fragments):
        calls.append(skill)
        return skill

    golds: list[dict] = []
    rc = so.run_optimize(
        inbox_root=tmp_path, reference_root=tmp_path, skill_path=packaged,
        record_path=tmp_path / "skillopt.jsonl", now="2026-12-23T00:00:00Z",
        make_rollout=lambda: rollout,
        make_score=lambda: lambda out, gold: golds.append(gold) or scores[out],
        make_optimizer=lambda: lambda text, failures: BETTER,
        tuned_path=(tmp_path / "cfg" / "a.md") if tuned else None, **kw)
    return rc, packaged, calls, golds


def test_accepted_skill_survives_reinstall_and_yields_to_a_new_packaged_base(tmp_path, monkeypatch):
    rc, packaged, calls, golds = _optimize(tmp_path, monkeypatch, scores={SKILL: 0.5, BETTER: 0.9})
    tuned = tmp_path / "cfg" / "a.md"
    assert rc == 0
    assert packaged.read_text(encoding="utf-8") == SKILL
    assert tuned.read_text(encoding="utf-8") == BETTER
    assert atomizer_cli.effective_skill_path(packaged, tuned) == tuned
    assert len(calls) == so.DEFAULT_VAL_SAMPLE * 2 + so.DEFAULT_TRAIN_SAMPLE
    assert max(len(g["reference_slices"]) for g in golds if g["judge"]["enabled"]) == so.DEFAULT_REFERENCE_SAMPLE
    packaged.write_text(SKILL + "新版規則\n", encoding="utf-8")
    assert atomizer_cli.effective_skill_path(packaged, tuned) == packaged


def test_small_gain_is_noise_and_leaves_nothing_behind(tmp_path, monkeypatch):
    rc, packaged, _, _ = _optimize(tmp_path, monkeypatch, scores={SKILL: 0.50, BETTER: 0.52})
    assert rc == 0
    assert packaged.read_text(encoding="utf-8") == SKILL
    assert not (tmp_path / "cfg" / "a.md").exists()
    assert json.loads((tmp_path / "skillopt.jsonl").read_text())["accepted"] is False


def test_next_run_starts_from_the_tuned_skill(tmp_path, monkeypatch):
    _optimize(tmp_path, monkeypatch, scores={SKILL: 0.5, BETTER: 0.9})
    _, _, calls, _ = _optimize(tmp_path, monkeypatch, scores={BETTER: 0.9})
    assert set(calls) == {BETTER}
    assert (tmp_path / "cfg" / "a.md").read_text(encoding="utf-8") == BETTER


def test_dry_run_does_not_create_a_tuned_copy(tmp_path, monkeypatch):
    rc, *_ = _optimize(tmp_path, monkeypatch, scores={SKILL: 0.5}, dry_run=True)
    assert rc == 0 and not (tmp_path / "cfg").exists()


def test_transient_failure_is_retried_and_persistent_failure_is_reported(tmp_path, monkeypatch, capsys):
    flaky = {"left": 1}

    def once(*_):
        if flaky["left"]:
            flaky["left"] -= 1
            raise TimeoutError("secret body")
        return 0.5
    assert so._attempted("judge", once, {})() == 0.5

    rc, packaged, _, _ = _optimize(tmp_path, monkeypatch, scores={})
    out = capsys.readouterr().out
    assert rc == 1
    assert '"error_stage": "judge"' in out and '"error_type": "KeyError"' in out
    assert not (tmp_path / "cfg" / "a.md").exists()


def _install(tmp_path, **kw):
    with mock.patch.object(ops, "_systemd_user_available", return_value=True), \
         mock.patch.object(ops.subprocess, "run") as run:
        run.return_value = mock.Mock(returncode=0, stdout="Linger=yes")
        assert ops.run_install_service(enable=False, home_dir=str(tmp_path), **kw) == 0
        return [c.args[0] for c in run.call_args_list]


def test_weekly_timer_is_opt_in_then_refreshed_by_plain_reinstall(tmp_path):
    units = tmp_path / ".config" / "systemd" / "user"
    _install(tmp_path)
    assert not (units / "paulsha-hippo-skillopt.timer").exists()
    commands = _install(tmp_path, skillopt_weekly=True)
    assert ["systemctl", "--user", "enable", "--now", "paulsha-hippo-skillopt.timer"] in commands
    assert "OnCalendar=Sun" in (units / "paulsha-hippo-skillopt.timer").read_text(encoding="utf-8")
    service = units / "paulsha-hippo-skillopt.service"
    assert "paulsha_hippo.cli skillopt run" in service.read_text(encoding="utf-8")
    service.write_text("old", encoding="utf-8")
    _install(tmp_path)
    assert "HIPPO_BUILD_COMMIT" in service.read_text(encoding="utf-8")


@pytest.mark.parametrize("key,value", [("val_sample", 0), ("min_gain", 2)])
def test_new_settings_are_validated(tmp_path, key, value):
    path = tmp_path / "s.yaml"
    path.write_text(f"{key}: {value}\n", encoding="utf-8")
    with pytest.raises(so.SkillOptConfigError):
        so.load_skillopt_config(atomizer_cfg=None, config_path=path)


def test_ledger_and_published_skill_agree_when_publication_fails(tmp_path, monkeypatch):
    """改寫版的 base 標記在最佳化前就落盤；發布失敗時不得留下「已接受」的紀錄。"""
    from paulsha_hippo.skillopt import loop

    def broken(path, text):
        raise OSError("disk full")
    monkeypatch.setattr(loop, "_atomic_write", broken)
    rc, packaged, _, _ = _optimize(tmp_path, monkeypatch, scores={SKILL: 0.5, BETTER: 0.9})
    assert rc == 1
    assert json.loads((tmp_path / "skillopt.jsonl").read_text())["accepted"] is False
    assert atomizer_cli.effective_skill_path(packaged, tmp_path / "cfg" / "a.md") == packaged


def test_unwritable_marker_stops_before_any_model_call(tmp_path, monkeypatch):
    marker = tmp_path / "cfg" / "a.md.base-sha256"
    marker.mkdir(parents=True)
    with pytest.raises(OSError):
        _optimize(tmp_path, monkeypatch, scores={SKILL: 0.5, BETTER: 0.9})
    assert not (tmp_path / "skillopt.jsonl").exists()


def test_weekly_service_follows_configured_memory_root():
    unit = Path(ops.__file__).parent / "dream" / "systemd" / "paulsha-hippo-skillopt.service"
    assert "--memory-root" not in unit.read_text(encoding="utf-8").split("ExecStart=")[1]


def test_weekly_flag_fails_without_systemd(capsys):
    with mock.patch.object(ops, "_systemd_user_available", return_value=False):
        assert ops.run_install_service(enable=True, skillopt_weekly=True) == 1
        assert "skillopt" in capsys.readouterr().err
        assert ops.run_install_service(enable=True) == 0


class _Judge:
    def __init__(self, reply="1.0"):
        self.reply, self.prompts = reply, []

    def run(self, prompt):
        self.prompts.append(prompt)
        return self.reply


def test_correct_silence_is_not_scored_as_a_failure():
    """正確地回 no_findings 不該是 0 分，否則最佳化只會學到把樣板也寫成筆記。"""
    from paulsha_hippo.skillopt.scorer import make_hybrid_score
    boilerplate = {"project": "p", "source": "Use grep before glob. SYSTEM-RULE", "judge": {"enabled": True}}
    judge = _Judge("1.0")
    assert make_hybrid_score(judge)([], boilerplate) == 1.0
    assert "SYSTEM-RULE" in judge.prompts[0] and "agent instructions" in judge.prompts[0]
    assert make_hybrid_score(_Judge("0.1"))([], boilerplate) == 0.1
    assert make_hybrid_score(judge)([], {**boilerplate, "judge": {"enabled": False}}) == 1.0
    filler = [SimpleNamespace(title="t", body="y" * 200, relations=())]
    assert make_hybrid_score(_Judge("0.0"))(filler, boilerplate) < 0.5


def test_dataset_carries_the_source_and_optimizer_may_not_relax_exclusions(tmp_path, monkeypatch):
    from paulsha_hippo.skillopt.optimizer_acp import make_router_optimizer
    *_, golds = _optimize(tmp_path, monkeypatch, scores={SKILL: 0.5, BETTER: 0.9})
    assert all(g["source"] for g in golds)
    sent: list[str] = []
    make_router_optimizer(runner=lambda p: sent.append(p) or SKILL)(SKILL, [])
    assert "Never relax" in sent[0]


def test_base_marker_is_durable_before_the_skill_can_change(tmp_path, monkeypatch):
    seen: list[bool] = []
    real = so.optimize_skill
    monkeypatch.setattr(so, "optimize_skill", lambda path, **kw: seen.append(
        atomizer_cli.skill_base_marker(path).is_file()) or real(path, **kw))
    _optimize(tmp_path, monkeypatch, scores={SKILL: 0.5, BETTER: 0.9})
    assert seen == [True]


def test_second_concurrent_run_fails_without_touching_the_first(tmp_path, monkeypatch, capsys):
    nested: list[int] = []

    def score(out, gold):
        if not nested:
            nested.append(0)
            nested[0] = so.run_optimize(
                inbox_root=tmp_path, reference_root=tmp_path, skill_path=tmp_path / "pkg" / "a.md",
                record_path=tmp_path / "skillopt.jsonl", now="2026-12-23T00:00:00Z",
                make_rollout=lambda: lambda s, f: s, make_score=lambda: lambda o, g: 0.0,
                make_optimizer=lambda: lambda t, f: t, tuned_path=tmp_path / "cfg" / "a.md")
        return 0.9 if out == BETTER else 0.5

    class Scores(dict):
        def __getitem__(self, out):
            return score(out, None)
    rc, *_ = _optimize(tmp_path, monkeypatch, scores=Scores())
    assert nested == [2] and rc == 0
    assert "another run" in capsys.readouterr().out
    assert (tmp_path / "cfg" / "a.md").read_text(encoding="utf-8") == BETTER
    assert len((tmp_path / "skillopt.jsonl").read_text().splitlines()) == 1
