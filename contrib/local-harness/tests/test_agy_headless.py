"""agy-headless 的契約測試：以假的 agy 取代真 CLI，驗證橋接行為與 bwrap 隔離。"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from paulsha_hippo.agent_profiles import default_profiles

LAUNCHER = Path(__file__).resolve().parent.parent / "launchers" / "agy-headless"

FAKE_AGY = """#!/usr/bin/env python3
import json, os, sys
open(os.environ["AGY_ARGV"], "w").write(json.dumps(sys.argv[1:]))
sys.stdout.write(os.environ.get("AGY_REPLY", ""))
sys.exit(int(os.environ.get("AGY_RC", "0")))
"""


# 取代 bwrap：記錄參數與注入的 agy 設定，再直接執行假的 agy。
FAKE_BWRAP = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
mount = args.index("/opt/agy")  # --ro-bind <agy> /opt/agy
cut = args.index("/opt/agy", mount + 1)
opts, command = args[:cut], args[cut + 1:]
settings = os.fdopen(int(opts[opts.index("--ro-bind-data") + 1])).read()
json.dump({"opts": opts, "settings": json.loads(settings)}, open(os.environ["BWRAP_SEEN"], "w"))
os.execv(args[mount - 1], [args[mount - 1], *command])
"""

# 真 bwrap 測試用：嘗試碰觸 sandbox 外的檔案並回報結果。
PROBE_AGY = """#!/bin/bash
probe() { if "$@" >/dev/null 2>&1; then echo true; else echo false; fi; }
printf '{"read_home": %s, "write_home": %s, "read_token": %s, "write_token": %s, "mnt": %s, "run": %s, "env": %s}' \
  "$(probe cat "$HOME/private.txt")" "$(probe touch "$HOME/repo/new.txt")" \
  "$(probe cat "$HOME/.gemini/antigravity-cli/antigravity-oauth-token")" \
  "$(probe bash -c 'echo x > "$HOME/.gemini/antigravity-cli/antigravity-oauth-token"')" \
  "$(probe ls /mnt)" "$(probe ls /run)" "$(probe test -n "$SECRET_ENV")"
"""


def _executable(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _home(tmp_path, agy=FAKE_AGY):
    home = tmp_path / "home"
    _executable(home / ".local" / "bin" / "agy", agy)
    token = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    token.parent.mkdir(parents=True)
    token.write_text("token", encoding="utf-8")
    return home


def _launch(home, *args, prompt="PROMPT", path=None, **env):
    return subprocess.run(
        [shutil.which("bash"), str(LAUNCHER), *args, "--headless", "--stdin"],
        input=prompt, capture_output=True, text=True, timeout=30,
        env={"HOME": str(home), "PATH": path or os.environ["PATH"], **env},
    )


def _run(tmp_path, *args, prompt="PROMPT", reply='{"ok": 1}\n', rc=0):
    home = _home(tmp_path)
    _executable(tmp_path / "bin" / "bwrap", FAKE_BWRAP)
    seen = tmp_path / "argv.json"
    done = _launch(
        home, *args, prompt=prompt, path=f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        AGY_ARGV=str(seen), AGY_REPLY=reply, AGY_RC=str(rc), BWRAP_SEEN=str(tmp_path / "bwrap.json"),
    )
    return done, json.loads(seen.read_text()) if seen.exists() else None


def test_prompt_is_print_value_and_plan_mode_is_not_used(tmp_path):
    done, argv = _run(tmp_path, "--model", "gemini-4-neon-high", "--effort", "high")
    assert done.returncode == 0
    assert argv == ["--model", "gemini-4-neon-high", "--sandbox", "--print", "PROMPT"]


def test_builtin_profile_command_reaches_agy_with_the_stdin_prompt(tmp_path):
    """內建 agy profile 的 argv 必須是這支 launcher 接受的呼叫方式（議題 212）。"""
    profile = next(profile for profile in default_profiles() if profile.id == "agy")
    executable, *args = profile.render_argv()
    assert executable == LAUNCHER.name
    assert args[-2:] == ["--headless", "--stdin"]  # _launch 會補上這兩個
    done, argv = _run(tmp_path, *args[:-2], reply="OK\n")
    assert (done.returncode, done.stdout) == (0, "OK\n")
    assert argv[-2:] == ["--print", "PROMPT"]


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


def test_agy_runs_with_every_tool_family_denied(tmp_path):
    _run(tmp_path)
    settings = json.loads((tmp_path / "bwrap.json").read_text())["settings"]
    assert settings == {"permissions": {"allow": [], "deny": ["command(*)", "write_file(*)", "read_file(*)"]}}


def test_missing_bwrap_fails_closed_without_calling_agy(tmp_path):
    home = _home(tmp_path)
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("bash", "cat", "python3", "env"):
        (tools / name).symlink_to(shutil.which(name))
    seen = tmp_path / "argv.json"
    done = _launch(home, path=str(tools), AGY_ARGV=str(seen))
    assert done.returncode == 3
    assert "bwrap" in done.stderr
    assert done.stdout == ""
    assert not seen.exists()


def _bwrap_works():
    return shutil.which("bwrap") and subprocess.run(
        ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"], capture_output=True).returncode == 0


@pytest.mark.skipif(not _bwrap_works(), reason="bwrap 不存在或主機不允許 user namespace")
def test_real_sandbox_hides_home_and_keeps_token_read_only(tmp_path):
    home = _home(tmp_path, agy=PROBE_AGY)
    (home / "private.txt").write_text("private", encoding="utf-8")
    (home / "repo").mkdir()
    done = _launch(home, SECRET_ENV="secret")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "read_home": False, "write_home": False, "read_token": True, "write_token": False,
        "mnt": False, "run": False, "env": False,
    }
    assert not (home / "repo" / "new.txt").exists()
