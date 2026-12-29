"""agy-headless 的契約測試：以假的 agy 取代真 CLI，只驗橋接行為。"""
import json
import os
import subprocess
from pathlib import Path

LAUNCHER = Path(__file__).resolve().parent.parent / "launchers" / "agy-headless"

FAKE_AGY = """#!/usr/bin/env python3
import json, os, sys
open(os.environ["AGY_ARGV"], "w").write(json.dumps(sys.argv[1:]))
sys.stdout.write(os.environ.get("AGY_REPLY", ""))
sys.exit(int(os.environ.get("AGY_RC", "0")))
"""


def _run(tmp_path, *args, prompt="PROMPT", reply='{"ok": 1}\n', rc=0):
    fake = tmp_path / ".local" / "bin" / "agy"
    fake.parent.mkdir(parents=True)
    fake.write_text(FAKE_AGY, encoding="utf-8")
    fake.chmod(0o755)
    seen = tmp_path / "argv.json"
    done = subprocess.run(
        ["bash", str(LAUNCHER), *args, "--headless", "--stdin"],
        input=prompt, capture_output=True, text=True, timeout=30,
        env={"HOME": str(tmp_path), "PATH": os.environ["PATH"],
             "AGY_ARGV": str(seen), "AGY_REPLY": reply, "AGY_RC": str(rc)},
    )
    return done, json.loads(seen.read_text()) if seen.exists() else None


def test_prompt_is_print_value_and_plan_mode_is_not_used(tmp_path):
    done, argv = _run(tmp_path, "--model", "gemini-4-neon-high", "--effort", "high")
    assert done.returncode == 0
    assert argv == ["--model", "gemini-4-neon-high", "--sandbox", "--print", "PROMPT"]


def test_default_sentinel_and_bare_model_get_an_effort_tier(tmp_path):
    _, argv = _run(tmp_path / "a", "--model", "default", "--effort", "low")
    assert argv[1] == "gemini-4-neon-high"
    _, argv = _run(tmp_path / "b", "--model", "gemini-4-neon", "--effort", "low")
    assert argv[1] == "gemini-4-neon-low"


def test_markdown_fence_around_the_reply_is_removed(tmp_path):
    done, _ = _run(tmp_path, reply='```json\n{"a": "```x"}\n```\n')
    assert json.loads(done.stdout) == {"a": "```x"}


def test_unfenced_reply_is_unchanged(tmp_path):
    done, _ = _run(tmp_path, reply='{"a": 1}\n')
    assert done.stdout == '{"a": 1}\n'


def test_agy_failure_is_propagated_without_output(tmp_path):
    done, _ = _run(tmp_path, reply="partial", rc=3)
    assert done.returncode == 3
    assert done.stdout == ""


def test_empty_prompt_fails_before_calling_agy(tmp_path):
    done, argv = _run(tmp_path, prompt="")
    assert done.returncode == 2
    assert argv is None
