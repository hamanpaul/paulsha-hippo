"""忙碌閘門依核心數縮放，以及無內容 prompt 不自動注入。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from paulsha_hippo import cli, ops
from paulsha_hippo.hooks import _shortlist_common as SC
from paulsha_hippo.lib import idle
from paulsha_hippo.moc import search


@pytest.mark.parametrize("per_core,cores,expected", [
    (None, 24, 4.0), (0.75, 24, 18.0), (0.75, 2, 4.0), (0.75, None, 4.0),
])
def test_load_limit_scales_with_cores_but_never_drops_below_the_floor(per_core, cores, expected):
    assert idle.load_limit(4.0, per_core, cpu_count=lambda: cores) == expected


def test_dream_run_uses_the_scaled_limit_and_reports_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(idle.os, "cpu_count", lambda: 24)
    seen: list[float] = []
    monkeypatch.setattr(idle, "is_idle", lambda max_load: seen.append(max_load) or False)
    assert cli.main(["dream", "run", "--memory-root", str(tmp_path), "--require-idle",
                     "--max-load-per-core", "0.75"]) == 0
    assert seen == [18.0]
    assert json.loads(capsys.readouterr().out)["max_load"] == 18.0


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "x"])
def test_per_core_factor_must_be_positive_and_finite(tmp_path, capsys, value):
    assert cli.main(["dream", "run", "--memory-root", str(tmp_path), f"--max-load-per-core={value}"]) == 2
    assert "--max-load-per-core" in capsys.readouterr().err


def test_scheduled_entrypoints_scale_unless_the_user_sets_a_limit(monkeypatch):
    unit = Path(ops.__file__).parent / "dream" / "systemd" / "paulsha-memory-dream.service"
    assert "--max-load-per-core 0.75" in unit.read_text(encoding="utf-8")
    calls: list[list[str]] = []
    monkeypatch.setattr(ops, "run_dream_supervise", lambda **kw: calls.append(kw["extra_argv"]) or 0)
    cli.main(["dream", "supervise", "--once"])
    cli.main(["dream", "supervise", "--once", "--max-load", "2"])
    assert calls == [["--max-load-per-core", "0.75"], ["--max-load", "2.0"]]


def test_contentless_prompts_get_no_automatic_offer(tmp_path, monkeypatch):
    monkeypatch.setattr(SC, "resolve_project", lambda cwd, memory_root: "proj")
    note = tmp_path / "knowledge" / "proj" / "n--sl-aaaaaaaaaaaaaaaa.md"
    note.parent.mkdir(parents=True)
    note.write_text("---\nmemory_layer: knowledge\nslice_id: sl-aaaaaaaaaaaaaaaa\nproject: proj\ntitle: test\n"
                    "captured_at: '2026-06-29T00:00:00Z'\nchecksum: c\n---\nhi test resume 測試 繼續\n",
                    encoding="utf-8")
    search.build_index(tmp_path, link_weights={})

    def offer(prompt, **kw):
        return SC.build_shortlist_and_record(tmp_path, "codex", "s", "/x", prompt, **kw)

    for prompt in ("hi", "Test", " resume. ", "測試", "繼續！"):
        assert offer(prompt) == ""
    assert not (tmp_path / "runtime" / "ledger" / "offered.jsonl").exists()
    assert "sl-aaaaaaaaaaaaaaaa" in offer("test", bypass_early_stop=True)
    assert "sl-aaaaaaaaaaaaaaaa" in SC.build_shortlist_and_record(
        tmp_path, "codex", "t", "/x", "resume 上次的 test")
