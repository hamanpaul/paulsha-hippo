from __future__ import annotations

import os
import sys
import json
import time
from pathlib import Path

import pytest

from paulsha_hippo import backends
from paulsha_hippo.agent_profiles import (
    AgentProfile,
    ExternalAgentRouter,
    ProfileConfigError,
    FIXED_MAX_AGENT_CALLS,
    FIXED_MAX_AGENT_CALLS_CAP,
    FIXED_PER_CHUNK_DEADLINE_SECONDS,
    FIXED_SESSION_DEADLINE_CAP_SECONDS,
    FIXED_SESSION_DEADLINE_SECONDS,
    FIXED_TIMEOUT_SECONDS,
    AgentRunError,
    cache_identity,
    child_environment,
    default_profiles,
    effective_max_agent_calls,
    session_deadline_seconds,
)
from paulsha_hippo.atomizer.agent_exec import CachingAgentClient

STUB = Path(__file__).resolve().parent / "fixtures" / "atomizer" / "fake-agent.py"


def _profile(
    profile_id: str,
    *,
    tier: int = 1,
    priority: int = 1,
    argv: tuple[str, ...] | None = None,
    max_session_chunks: int | None = None,
) -> AgentProfile:
    raw: dict[str, object] = {
        "id": profile_id,
        "tier": tier,
        "priority": priority,
        "traits": ["test"],
        "task_classes": ["atomization", "title"],
        "model": "test-model",
        "effort": "medium",
        "supported_efforts": ["low", "medium", "high"],
        "argv": list(argv or (sys.executable, str(STUB))),
    }
    if max_session_chunks is not None:
        raw["max_session_chunks"] = max_session_chunks
    return AgentProfile.from_mapping(raw)


def _agent_profile_kwargs(
    profile_id: str = "task-class-probe",
    *,
    max_session_chunks: int | object = None,
    tier: int = 1,
    priority: int = 1,
) -> dict[str, object]:
    raw = {
        "id": profile_id,
        "tier": tier,
        "priority": priority,
        "traits": ["test"],
        "task_classes": ["atomization", "title"],
        "model": "test-model",
        "effort": "medium",
        "supported_efforts": ["low", "medium", "high"],
        "argv": [sys.executable, str(STUB)],
    }
    if max_session_chunks is not None:
        raw["max_session_chunks"] = max_session_chunks
    return raw


def test_session_deadline_scales_with_chunk_count():
    assert session_deadline_seconds(1) == FIXED_SESSION_DEADLINE_SECONDS
    assert session_deadline_seconds(2) == FIXED_SESSION_DEADLINE_SECONDS
    assert session_deadline_seconds(7) == min(
        FIXED_SESSION_DEADLINE_CAP_SECONDS,
        max(
            FIXED_SESSION_DEADLINE_SECONDS,
            7 * FIXED_PER_CHUNK_DEADLINE_SECONDS,
        ),
    )
    assert session_deadline_seconds(100) == FIXED_SESSION_DEADLINE_CAP_SECONDS


def test_effective_max_agent_calls_scales_with_chunk_count_like_deadline():
    """Issue #89: the call budget must scale the way #85 scaled the time budget.

    ``FIXED_MAX_AGENT_CALLS`` (6) is the floor -- unchanged for <=4 chunk
    sessions, since ``chunk_count + 2 <= 6`` there. The ``+2`` margin absorbs
    one fallback transition's retained-chunk resume (#86); the cap (20) sits
    above the largest chunk_count the #85 time budget can plausibly reach
    (1800s / 240s-per-chunk ~= 7.5 chunks) with room for one fallback
    transition on top, so it stops runaway retries without re-creating #89's
    park for ordinary large sessions (a prior cap of 12 made every session
    >=13 chunks unparkable-free on zero failures, since chunk_count + 2 > 12
    once chunk_count >= 11).
    """
    assert effective_max_agent_calls(0) == FIXED_MAX_AGENT_CALLS
    assert effective_max_agent_calls(1) == FIXED_MAX_AGENT_CALLS
    assert effective_max_agent_calls(4) == FIXED_MAX_AGENT_CALLS
    assert effective_max_agent_calls(7) == 9
    assert effective_max_agent_calls(8) == 10
    assert effective_max_agent_calls(13) == 15
    assert effective_max_agent_calls(18) == FIXED_MAX_AGENT_CALLS_CAP
    assert effective_max_agent_calls(19) == FIXED_MAX_AGENT_CALLS_CAP
    assert effective_max_agent_calls(100) == FIXED_MAX_AGENT_CALLS_CAP


def test_per_call_timeout_still_bounded_by_fixed_timeout_seconds():
    captured: list[int] = []

    def run_one(profile, prompt, call_index, timeout):  # noqa: ARG001
        captured.append(timeout)
        return "valid", "", 0

    router = ExternalAgentRouter((_profile("only", tier=1),))
    router._run_one = run_one  # type: ignore[method-assign]
    # Both branches of `min(profile.timeout, remaining_seconds)` must stay
    # covered: chunk 0 starts with the whole chain budget available and is
    # therefore bounded by the per-call cap, while chunk 1 starts late enough
    # that the *remaining* budget is the smaller of the two. Expressed via the
    # constants rather than literals so raising either one (issue #119 raised
    # both) cannot silently collapse this into a single-branch test.
    tail_remaining = 300
    elapsed = session_deadline_seconds(2) - tail_remaining
    assert tail_remaining < FIXED_TIMEOUT_SECONDS  # chunk 1 must hit the remainder branch

    # 9 monotonic() reads per this 1-profile/2-chunk session: started, the
    # deadline/circuit checks, attempt_started, then per chunk a shared
    # chunk_started/remaining_seconds read plus one elapsed-time read after
    # the call returns (issue #86 per-chunk provenance), and finally the
    # attempt's own elapsed-time read.
    time_points = iter([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, elapsed, elapsed, elapsed])

    original_monotonic = time.monotonic
    time.monotonic = lambda: next(time_points)  # type: ignore[method-assign]
    try:
        assert router.run_session(("chunk-0", "chunk-1"), response_validator=lambda raw: raw == "valid") == (
            "valid",
            "valid",
        )
    finally:
        time.monotonic = original_monotonic

    assert captured == [FIXED_TIMEOUT_SECONDS, tail_remaining]


def test_router_rejects_invalid_max_session_chunks():
    raw = _agent_profile_kwargs("invalid-zero", max_session_chunks=0)
    with pytest.raises(ProfileConfigError, match="max_session_chunks"):
        AgentProfile.from_mapping(raw)
    raw = _agent_profile_kwargs("invalid-negative", max_session_chunks=-1)
    with pytest.raises(ProfileConfigError, match="max_session_chunks"):
        AgentProfile.from_mapping(raw)
    raw = _agent_profile_kwargs("invalid-float", max_session_chunks=2.5)
    with pytest.raises(ProfileConfigError, match="max_session_chunks"):
        AgentProfile.from_mapping(raw)
    raw = _agent_profile_kwargs("invalid-bool", max_session_chunks=True)
    with pytest.raises(ProfileConfigError, match="max_session_chunks"):
        AgentProfile.from_mapping(raw)


def test_profile_max_session_chunks_defaults_to_none_and_is_keyword_only():
    profile = _profile("no-limit")
    assert profile.max_session_chunks is None
    with pytest.raises(TypeError):
        profile.eligible("atomization", 7)  # type: ignore[call-arg]


def test_eligibility_obeys_max_session_chunks():
    profile = _profile("limited", tier=1, max_session_chunks=6)
    assert profile.eligible(task_class="atomization", chunk_count=7) == (
        False,
        "session_size",
    )
    assert profile.eligible(task_class="atomization", chunk_count=6) == (True, "eligible")
    assert profile.eligible(task_class="atomization", chunk_count=None) == (True, "eligible")


def test_router_skips_profile_with_oversized_session_without_call():
    oversized = _profile("tier1-small", tier=1, max_session_chunks=1)
    accept = _profile("tier2", tier=2)
    calls: list[str] = []

    def execute(profile, prompt, attempt):
        calls.append(profile.id)
        return "answer", "", 0

    router = ExternalAgentRouter((oversized, accept), executor=execute, max_agent_calls=10)
    assert router.run_session(tuple("0123456")) == tuple("answer" for _ in range(7))
    assert calls == ["tier2"] * 7
    assert [a.profile_id for a in router.attempts] == ["tier1-small", "tier2"]
    assert router.attempts[0].failure_category == "ineligible"
    assert router.attempts[0].profile_id == "tier1-small"


def test_default_profiles_have_max_session_chunks_bounds():
    """Issue #89: tier-1 max_session_chunks raised 6->7 (1800s cap / 240s ~= 7.5). Issue #99: cg set to 6."""
    profiles = default_profiles()
    mapping = {profile.id: profile.max_session_chunks for profile in profiles}
    assert mapping["claude"] == 7
    assert mapping["codex"] == 7
    assert mapping["cg"] == 6


def test_default_cg_profile_skips_oversized_session_as_ineligible():
    """Issue #99: cg profile with >6 session chunks must be marked ineligible."""
    profiles = {profile.id: profile for profile in default_profiles()}
    cg = profiles["cg"]
    cg_enabled = AgentProfile.from_mapping({**vars(cg), "enabled": True})
    assert cg_enabled.max_session_chunks == 6
    assert cg_enabled.eligible(task_class="atomization", chunk_count=7) == (False, "session_size")

    fallback = _profile("fallback", tier=3)
    calls: list[str] = []

    def execute(profile, prompt, call):
        calls.append(profile.id)
        return "valid", "", 0

    router = ExternalAgentRouter((cg_enabled, fallback), executor=execute)
    outputs = router.run_session(tuple(f"chunk-{i}" for i in range(7)))

    assert outputs == ("valid",) * 7
    assert calls == ["fallback"] * 7
    assert [a.profile_id for a in router.attempts] == ["cg", "fallback"]
    assert router.attempts[0].profile_id == "cg"
    assert router.attempts[0].failure_category == "ineligible"
    # 釘死 provenance reason：ineligible attempt 的 stderr 欄位必須是
    # session_size——否則在沒裝 cg 二進位的主機上，光靠 "executable"
    # ineligibility 也能讓上面的 router 斷言通過，測不到 #99 的語意。
    assert router.attempts[0].stderr == "session_size"


def test_default_cg_profile_eligible_within_max_session_chunks_bound():
    """Issue #99: cg profile with <=6 session chunks remains eligible and executable when enabled."""
    profiles = {profile.id: profile for profile in default_profiles()}
    cg = profiles["cg"]
    # eligible() 末段會 shutil.which(argv[0])——CI（ubuntu-latest 只 pip
    # install ".[test]"）沒有 cg 可執行檔，保留預設 argv 會回 (False,
    # "executable")。比照本檔 _profile/STUB 慣例把 argv 換成 stub，保留
    # default cg 的 max_session_chunks=6 來驗門檻語意本身。
    cg_enabled = AgentProfile.from_mapping(
        {**vars(cg), "enabled": True, "argv": [sys.executable, str(STUB)]}
    )
    assert cg_enabled.max_session_chunks == 6
    assert cg_enabled.eligible(task_class="atomization", chunk_count=6) == (True, "eligible")
    assert cg_enabled.eligible(task_class="atomization", chunk_count=1) == (True, "eligible")

    calls: list[str] = []

    def execute(profile, prompt, call):
        calls.append(profile.id)
        return "valid", "", 0

    router = ExternalAgentRouter((cg_enabled,), executor=execute)
    outputs = router.run_session(tuple(f"chunk-{i}" for i in range(6)))

    assert outputs == ("valid",) * 6
    assert calls == ["cg"] * 6
    assert router.attempts[0].profile_id == "cg"
    assert router.attempts[0].failure_category is None



def test_default_profiles_have_three_deterministic_tiers_and_traits():
    profiles = default_profiles()
    assert [(profile.id, profile.tier) for profile in profiles] == [
        ("claude", 1), ("codex", 1), ("agy", 2), ("cg", 2), ("co-gem", 3), ("claude-gem", 3)
    ]
    assert all(profile.task_classes for profile in profiles)
    assert all(profile.provider_context >= 32768 for profile in profiles)
    claude, codex, agy = profiles[:3]
    assert ("--tools", "") in tuple(zip(claude.argv, claude.argv[1:]))
    assert "--safe-mode" in claude.argv
    assert "--reasoning-effort" not in codex.argv
    assert "model_reasoning_effort=high" in codex.argv
    assert "atomization" not in agy.task_classes
    assert [profile.id for profile in profiles if profile.enabled] == ["claude", "codex"]
    assert codex.supported_efforts == ("high",)


def test_default_claude_profile_does_not_run_in_plan_permission_mode():
    """Plan mode contradicts the frozen single-JSON output contract.

    Claude Code's plan mode is an approval workflow (explore → design → plan
    file → ExitPlanMode); asked to atomize a real session it answers with prose
    asking how to proceed instead of emitting the contract document, so the
    parser sees no JSON at all.  Measured on a 48-fragment parked session:
    606 bytes of prose containing neither ``{`` nor ``[`` with the flag, versus
    22,778 bytes of valid schema-1 JSON with the flag removed and every other
    argument identical.  Write protection is unaffected — it comes from
    ``--tools ""`` (claude CLI 2.1.220: "Use \"\" to disable all tools"), not
    from the permission mode.
    """
    claude = default_profiles()[0]
    pairs = tuple(zip(claude.argv, claude.argv[1:]))
    assert ("--permission-mode", "plan") not in pairs
    # The restrictions that actually bound the external agent stay in place.
    assert ("--tools", "") in pairs
    for flag in ("--safe-mode", "--disable-slash-commands", "--strict-mcp-config"):
        assert flag in claude.argv


def test_default_claude_profile_replaces_cli_system_prompt_with_output_contract():
    """issue #157：claude profile 必須以 ``--system-prompt`` 取代 Claude Code 預設系統提示。

    Claude Code 的預設系統提示是「終端機上的對話助理」，要求以 Markdown 排版；
    它壓過 user prompt 裡「不得有 markdown fence／前後散文」的契約。以 main 的
    prompt 組裝與 claude profile argv 對合成 session 實測：6 次中 4 次輸出
    被包進 ```json fence 或前置散文摘要，嚴格 parser 判
    ``agent output must be one JSON value without surrounding noise``——模型跑完
    整段生成（數十到數百秒）才失敗。只加上 ``--system-prompt``、其餘 argv 不變：
    8/8 皆為合法 schema-1 JSON，且 title 類純文字任務照常輸出單行標題。
    """
    from paulsha_hippo.agent_profiles import DISTILLER_SYSTEM_PROMPT

    claude = default_profiles()[0]
    pairs = tuple(zip(claude.argv, claude.argv[1:]))
    assert ("--system-prompt", DISTILLER_SYSTEM_PROMPT) in pairs
    lowered = DISTILLER_SYSTEM_PROMPT.casefold()
    assert "markdown" in lowered and "code fence" in lowered
    # 任務中立：title／skillopt 也共用這個 profile，不能寫死 JSON。
    assert "json" not in lowered
    # 防護旗標保持不動。
    assert ("--tools", "") in pairs
    for flag in ("--safe-mode", "--disable-slash-commands", "--strict-mcp-config"):
        assert flag in claude.argv
    # 必須通過既有 argv 安全驗證（無 shell 語法、無 PROMPT placeholder）。
    ExternalAgentRouter((claude,))


@pytest.mark.parametrize(
    "argv",
    [
        ("claude", "--permission-mode", "plan", "--print"),
        ("claude", "--permission-mode=plan", "--print"),
        ("claude", "--permission-mode", "PLAN", "--print"),
    ],
)
def test_profile_rejects_plan_permission_mode(argv):
    with pytest.raises(ProfileConfigError, match="plan"):
        _profile("plan-mode", argv=argv)


@pytest.mark.parametrize(
    "argv",
    [
        ("claude", "--permission-mode", "bypassPermissions", "--print"),
        ("claude", "--permission-mode=bypassPermissions", "--print"),
    ],
)
def test_profile_rejects_permission_bypass_mode(argv):
    """``bypassPermissions`` is the flag-value spelling of an already-forbidden
    token (``--dangerously-skip-permissions``) and must be rejected alike."""
    with pytest.raises(ProfileConfigError, match="permission bypass"):
        _profile("bypass-mode", argv=argv)


def test_packaged_config_template_argv_matches_canonical_defaults():
    """The shipped template must not drift from the canonical profile argv.

    Every profile command lives in two repo surfaces (this module's defaults and
    ``atomizer.yaml``); a fix applied to one and missed in the other ships the
    defect anyway, which is how the plan-mode argument survived unnoticed.
    """
    import yaml

    template_path = (
        Path(__file__).resolve().parents[1] / "paulsha_hippo" / "atomizer" / "atomizer.yaml"
    )
    document = yaml.safe_load(template_path.read_text(encoding="utf-8"))
    shipped = {
        entry["id"]: tuple(entry["argv"])
        for entry in document["external_agents"]["profiles"]
    }
    assert shipped == {profile.id: profile.argv for profile in default_profiles()}


def test_packaged_config_template_max_session_chunks_matches_canonical_defaults():
    import yaml

    template_path = (
        Path(__file__).resolve().parents[1] / "paulsha_hippo" / "atomizer" / "atomizer.yaml"
    )
    document = yaml.safe_load(template_path.read_text(encoding="utf-8"))
    shipped = {
        entry["id"]: entry.get("max_session_chunks")
        for entry in document["external_agents"]["profiles"]
    }
    assert shipped == {profile.id: profile.max_session_chunks for profile in default_profiles()}


def _packaged_profiles() -> dict[str, dict]:
    import yaml

    template_path = (
        Path(__file__).resolve().parents[1] / "paulsha_hippo" / "atomizer" / "atomizer.yaml"
    )
    document = yaml.safe_load(template_path.read_text(encoding="utf-8"))
    return {entry["id"]: entry for entry in document["external_agents"]["profiles"]}


def test_packaged_config_template_enabled_matches_canonical_defaults():
    shipped = {profile_id: entry["enabled"] for profile_id, entry in _packaged_profiles().items()}
    assert shipped == {profile.id: profile.enabled for profile in default_profiles()}


# 各執行檔可以放在 argv 最後的 token。旗標必須先確認不帶值才能列入：prompt 只走
# stdin，帶值旗標放在最後必定失敗。是否帶值因 CLI 而異（``--print`` 在 claude 不帶值，
# 在 agy 要直接帶 prompt），所以依執行檔分開列；沒列到的一律視為不合格。
_FINAL_TOKENS_WITHOUT_VALUE = {
    "claude": {"--print", "-p"},
    "codex": {"-"},
    "copilot": {"--no-color"},
    "agy-headless": {"--stdin"},
    "cg": {"--stdin"},
    "co-gem": {"--stdin"},
    "claude-gem": {"--stdin"},
}


def _ends_without_missing_value(argv) -> bool:
    return argv[-1] in _FINAL_TOKENS_WITHOUT_VALUE.get(Path(argv[0]).name, set())


@pytest.mark.parametrize(
    "argv",
    [
        *(pytest.param(profile.argv, id=f"default:{profile.id}") for profile in default_profiles()),
        *(pytest.param(entry["argv"], id=f"template:{profile_id}")
          for profile_id, entry in _packaged_profiles().items()),
        *(pytest.param(preset.argv_template, id=f"preset:{name}")
          for name, preset in backends.PRESETS.items() if preset.argv_template),
    ],
)
def test_builtin_argv_does_not_end_with_a_flag_that_needs_a_value(argv):
    """議題 212：內建 agy argv 以帶值的 ``--print`` 結尾，一執行就失敗。"""
    assert _ends_without_missing_value(argv), argv


def test_final_flag_check_is_specific_to_the_executable():
    assert not _ends_without_missing_value(("agy", "--sandbox", "--print"))
    assert _ends_without_missing_value(("claude", "--tools", "", "--print"))


def _fake_cli(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_enabled_builtin_agy_without_launcher_is_not_eligible(tmp_path):
    """只有 agy 本體、沒有 launcher 時，手動啟用內建 profile 也不得顯示為可用。"""
    agy = next(profile for profile in default_profiles() if profile.id == "agy")
    enabled = AgentProfile.from_mapping({**vars(agy), "enabled": True})
    _fake_cli(tmp_path, "agy", "")
    assert enabled.eligible(task_class="title", path=str(tmp_path)) == (False, "executable")
    _fake_cli(tmp_path, "agy-headless", "")
    assert enabled.eligible(task_class="title", path=str(tmp_path)) == (True, "eligible")


def test_default_title_chain_reports_the_real_failure_when_tier_one_is_exhausted(tmp_path):
    """Claude 與 Codex 都失敗時，錯誤要指向它們，不得再被內建 agy 的必敗呼叫蓋掉。"""
    for name in ("claude", "codex", "agy", "agy-headless"):
        _fake_cli(tmp_path, name, "")

    def execute(profile, prompt, call):
        raise AgentRunError(
            f"{profile.id} down", category="quota", stderr=f"{profile.id} quota", exit_code=1
        )

    router = ExternalAgentRouter(
        default_profiles(), task_class="title", executor=execute, execution_path=str(tmp_path)
    )
    with pytest.raises(AgentRunError) as caught:
        router.run("title")
    assert [attempt.profile_id for attempt in router.attempts] == ["claude", "codex"]
    assert (caught.value.category, caught.value.profile_id) == ("quota", "codex")
    assert "claude quota" in str(caught.value) and "codex quota" in str(caught.value)


@pytest.mark.parametrize(
    "argv",
    [
        # 既有安裝的 config.yaml 可能仍是 `hippo init` 寫入的舊 argv：不改寫、不拒絕。
        ["agy", "--model", "{MODEL}", "--effort", "{EFFORT}", "--mode", "plan", "--sandbox", "--print"],
        ["agy", "--model", "{MODEL}", "--own-flag", "own value"],
    ],
)
def test_operator_defined_agy_profile_is_used_exactly_as_declared(tmp_path, argv):
    """使用者自訂、同樣叫 ``agy`` 的 profile 不受內建預設值影響。"""
    import yaml

    from paulsha_hippo import paths
    from paulsha_hippo.atomizer.config import load_config

    canonical = paths.atomizer_config_path()
    assert tmp_path in canonical.parents
    document = yaml.safe_load(canonical.read_text(encoding="utf-8"))
    declared = {
        "id": "agy", "enabled": True, "tier": 2, "priority": 10, "traits": ["mine"],
        "task_classes": ["title", "atomization"], "model": "own-model",
        "supported_models": ["own-model"], "effort": "high", "supported_efforts": ["high"],
        "argv": argv,
    }
    profiles = document["external_agents"]["profiles"]
    document["external_agents"]["profiles"] = [
        declared if profile["id"] == "agy" else profile for profile in profiles
    ]
    canonical.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")

    config, _ = load_config()
    loaded = next(profile for profile in config.external_profiles if profile.id == "agy")
    assert {key: getattr(loaded, key) for key in declared} == {
        key: tuple(value) if isinstance(value, list) else value for key, value in declared.items()
    }

    seen = tmp_path / "seen.json"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_cli(bin_dir, "agy", (
        "import json, sys\n"
        f"json.dump([sys.argv[1:], sys.stdin.read()], open({str(seen)!r}, 'w'))\n"
        "print('from operator agy')\n"
    ))
    for task_class in ("title", "atomization"):
        router = ExternalAgentRouter(
            config.external_profiles, task_class=task_class, execution_path=str(bin_dir)
        )
        assert router.run("PAYLOAD").strip() == "from operator agy"
        assert router.last_result.profile_id == "agy"
        rendered = [{"{MODEL}": "own-model", "{EFFORT}": "high"}.get(token, token) for token in argv]
        assert json.loads(seen.read_text(encoding="utf-8")) == [rendered[1:], "PAYLOAD"]


@pytest.mark.parametrize("category", ["policy", "config", "schema", "unsafe", "not-a-category"])
def test_fallback_policy_accepts_only_immutable_transition_allowlist(category):
    profile = _profile("fallback-policy")
    raw = {**vars(profile), "fallback_on": [category]}
    with pytest.raises(ProfileConfigError):
        AgentProfile.from_mapping(raw)


@pytest.mark.parametrize(
    "argv",
    [
        ("bash", "-c", "echo x"),
        ("copilot", "--autopilot", "-p", "{PROMPT}"),
        ("copilot", "--autopilot=true"),
        ("copilot", "--dangerously-skip-permissions"),
        ("copilot", "--model={MODEL}"),
        ("/bin/bash", "--version"),
    ],
)
def test_profile_rejects_shell_prompt_and_permission_bypass(argv):
    with pytest.raises(ProfileConfigError):
        _profile("unsafe", argv=argv)


def test_profile_rejects_option_shaped_model_and_effort_values():
    base = {
        "id": "unsafe-value",
        "tier": 1,
        "priority": 1,
        "traits": ["test"],
        "task_classes": ["atomization"],
        "model": "--help",
        "supported_models": ["--help"],
        "effort": "medium",
        "supported_efforts": ["medium"],
        "argv": [sys.executable, str(STUB), "{MODEL}", "{EFFORT}"],
    }
    with pytest.raises(ProfileConfigError, match="unsafe value"):
        AgentProfile.from_mapping(base)


def test_minimal_environment_does_not_inherit_parent_or_accept_credentials(monkeypatch):
    monkeypatch.setenv("PRIVATE_AGENT_SECRET", "must-not-cross")
    env = child_environment({"CLAUDE_CODE_MAX_OUTPUT_TOKENS": "2048"})
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "2048"
    assert "PRIVATE_AGENT_SECRET" not in env
    with pytest.raises(ProfileConfigError):
        child_environment({"AGENT_API_KEY": "no"})


def test_disabled_profile_is_ineligible():
    raw = {
        "id": "disabled", "tier": 1, "priority": 1, "traits": ["test"],
        "task_classes": ["atomization"], "model": "m", "effort": "medium",
        "supported_efforts": ["medium"], "argv": [sys.executable, str(STUB)],
        "enabled": False,
    }
    profile = AgentProfile.from_mapping(raw)
    assert profile.eligible() == (False, "disabled")


def test_eligibility_uses_service_effective_path(tmp_path):
    executable = tmp_path / "profile-agent"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    profile = _profile("service-agent", argv=("profile-agent",))
    assert profile.eligible(path=str(tmp_path)) == (True, "eligible")
    assert profile.eligible(path="/definitely/missing") == (False, "executable")


@pytest.mark.parametrize(
    ("stderr", "category"),
    [
        ("authentication failed; login required", "auth"),
        ("quota exceeded", "quota"),
        ("model overloaded", "capacity"),
        ("context length exceeded", "context_capability"),
        ("network connection failed", "transport"),
        ("unknown failure", "process"),
    ],
)
def test_failure_classification_is_bounded(stderr, category):
    from paulsha_hippo.agent_profiles import classify_failure

    assert classify_failure(stderr) == category


def test_sanitize_stderr_redacts_secret_that_spans_the_truncation_boundary():
    # Codex 複驗 BLOCKING：sanitize_stderr 舊行為「先截斷（limit=500）才交給
    # 下游 processing.sanitize_error_text 做 secret redaction」——若 secret 跨越
    # 第 500 字元邊界，截斷會把 token 腰斬成低於 policy/secrets.yaml github_pat
    # 規則最小長度（ghp_ 後 20+ chars）的殘片，令 regex 比對不到，殘片明文
    # 落入 runtime/queue/_failed/*.json。redaction 必須先於截斷（比照
    # ledger.processing.sanitize_error_text 既有契約），本測試釘住這個順序。
    from paulsha_hippo.agent_profiles import sanitize_stderr

    token = "ghp_" + "A1b2C3d4" * 5  # 44 字元的 GitHub PAT 形狀
    raw = "x" * 490 + " " + token + " trailing"

    sanitized = sanitize_stderr(raw)

    assert "ghp_" not in sanitized
    assert "A1b2C3d4" not in sanitized


def test_router_falls_back_by_tier_and_marks_degraded_success():
    profiles = (_profile("first", tier=1), _profile("second", tier=2))
    calls: list[str] = []

    def execute(profile, prompt, attempt):
        calls.append(profile.id)
        if profile.id == "first":
            raise RuntimeError("temporarily unavailable")
        return "answer", "", 0

    router = ExternalAgentRouter(profiles, executor=execute)
    assert router.run("prompt") == "answer"
    assert calls == ["first", "second"]
    assert router.last_result is not None
    assert router.last_result.fallback_reason == "degraded-success"
    assert router.attempts[0].failure_category == "process"


def test_enabled_ineligible_profile_is_retained_without_consuming_agent_call(tmp_path):
    missing = _profile(
        "missing",
        tier=1,
        argv=(str(tmp_path / "not-installed"),),
    )
    available = _profile("available", tier=2)
    calls: list[str] = []

    def execute(profile, prompt, attempt):
        calls.append(profile.id)
        return "answer", "", 0

    router = ExternalAgentRouter((missing, available), executor=execute)

    assert router.run("prompt") == "answer"
    assert calls == ["available"]
    assert [attempt.profile_id for attempt in router.attempts] == ["missing", "available"]
    assert router.attempts[0].failure_category == "ineligible"
    assert router.last_result is not None
    assert router.last_result.fallback_reason == "degraded-success"


def test_router_policy_failure_does_not_fallback():
    from paulsha_hippo.agent_profiles import AgentRunError

    profiles = (_profile("first", tier=1), _profile("second", tier=2))
    calls: list[str] = []

    def execute(profile, prompt, attempt):
        calls.append(profile.id)
        raise AgentRunError("unsafe contract", category="policy")

    router = ExternalAgentRouter(profiles, executor=execute)
    with pytest.raises(AgentRunError, match="fallback exhausted"):
        router.run("same frozen prompt")
    assert calls == ["first"]
    assert len(router.attempts) == 1


def test_router_reuses_exact_frozen_prompt_and_bounds_calls():
    profiles = tuple(
        _profile(f"p{index}", tier=index, priority=1)
        for index in (1, 2, 3)
    )
    prompts: list[str] = []

    def execute(profile, prompt, attempt):
        prompts.append(prompt)
        raise RuntimeError("unavailable")

    router = ExternalAgentRouter(
        profiles, executor=execute, max_attempts=2, max_agent_calls=2
    )
    with pytest.raises(Exception, match="fallback exhausted"):
        router.run("immutable input")
    assert prompts == ["immutable input", "immutable input"]
    assert len(router.attempts) == 2


def test_router_session_resumes_from_first_unvalidated_chunk():
    """Issue #86 / D3: a validated prefix must survive a profile transition.

    Profile A validates chunk 0 and 1, then fails at chunk 2.  Profile B must
    receive only chunk 2 -- not the whole frozen prompt sequence -- and the
    final outputs must be the retained A0/A1 plus B's chunk 2, not a full
    re-run by B.
    """
    profiles = (_profile("first", tier=1), _profile("second", tier=2))
    calls: list[tuple[str, str, int]] = []

    def execute(profile, prompt, call):
        calls.append((profile.id, prompt, call))
        if profile.id == "first" and prompt == "chunk-2":
            return "malformed", "", 0
        return f"{profile.id}:{prompt}", "", 0

    def validate(raw):
        if raw.endswith("malformed"):
            raise ValueError("response schema mismatch")

    router = ExternalAgentRouter(profiles, executor=execute)
    outputs = router.run_session(
        ("chunk-0", "chunk-1", "chunk-2"), response_validator=validate
    )
    assert outputs == ("first:chunk-0", "first:chunk-1", "second:chunk-2")
    assert calls == [
        ("first", "chunk-0", 1),
        ("first", "chunk-1", 2),
        ("first", "chunk-2", 3),
        ("second", "chunk-2", 4),
    ]
    assert router.last_result is not None
    assert router.last_result.profile_id == "second"
    assert router.last_result.fallback_reason == "degraded-success"
    assert router.attempts[0].failure_category == "invalid_output"


def test_router_session_records_chunk_provenance_for_mixed_profile_session():
    """Issue #86 / D3: provenance SHALL identify the producing profile per chunk."""
    from paulsha_hippo.agent_profiles import AgentRunResult

    profiles = (_profile("first", tier=1), _profile("second", tier=2))

    def execute(profile, prompt, call):
        if profile.id == "first" and prompt == "chunk-2":
            return "malformed", "", 0
        return "valid", "", 0

    def validate(raw):
        if raw != "valid":
            raise ValueError("response schema mismatch")

    router = ExternalAgentRouter(profiles, executor=execute)
    router.run_session(("chunk-0", "chunk-1", "chunk-2"), response_validator=validate)

    assert len(router.chunk_provenance) == 3
    assert all(isinstance(entry, AgentRunResult) for entry in router.chunk_provenance)
    assert [entry.profile_id for entry in router.chunk_provenance] == [
        "first",
        "first",
        "second",
    ]
    # A session completed by multiple profiles must not read as one profile's work.
    assert router.last_result.fallback_reason == "degraded-success"


def test_router_session_single_profile_completion_has_uniform_chunk_provenance():
    """A session with no fallback transition must not look mixed."""
    profile = _profile("only", tier=1)

    def execute(profile, prompt, call):
        return "valid", "", 0

    router = ExternalAgentRouter((profile,), executor=execute)
    router.run_session(("chunk-0", "chunk-1"))

    assert [entry.profile_id for entry in router.chunk_provenance] == ["only", "only"]
    assert router.last_result.fallback_reason is None


def test_router_session_shares_call_budget_across_fallback_restarts():
    """Retention must not reset or refill the session-wide call budget (redline #6).

    Profile A validates chunk 0, then fails on chunk 1.  Retention means B
    only needs to redo chunk 1 and then produce chunk 2 -- but the session's
    call budget is shared, not reset per profile: A already spent 2 of the 3
    available calls, so B gets exactly one more call (chunk 1) before the
    shared budget is exhausted partway through B's own attempt on chunk 2.
    This proves the budget carries over across the profile transition
    instead of being refilled for the fallback profile.
    """
    profiles = (_profile("first", tier=1), _profile("second", tier=2))
    calls: list[tuple[str, str]] = []

    def execute(profile, prompt, call):
        calls.append((profile.id, prompt))
        if profile.id == "first" and prompt == "chunk-1":
            return "bad", "", 0
        return "valid", "", 0

    def validate(raw):
        if raw != "valid":
            raise ValueError("invalid")

    router = ExternalAgentRouter(
        profiles,
        executor=execute,
        max_agent_calls=3,
    )
    with pytest.raises(Exception, match="fallback exhausted"):
        router.run_session(
            ("chunk-0", "chunk-1", "chunk-2"), response_validator=validate
        )
    assert calls == [
        ("first", "chunk-0"),
        ("first", "chunk-1"),
        ("second", "chunk-1"),
    ]
    assert router.attempts[-1].failure_category == "budget"


def test_router_session_seven_chunks_completes_without_park_under_default_call_budget():
    """Issue #89: a 7-chunk session must not park on the fixed 6-call ceiling.

    #85 scaled the session *time* budget by chunk count but left the call
    budget fixed at FIXED_MAX_AGENT_CALLS (6): with plenty of time remaining,
    a 7-chunk single-profile session still hit the fixed call ceiling on its
    7th chunk and was parked. This is the reproduction case -- it fails on
    pre-fix code (budget exhausted on chunk index 6) and must pass once the
    call budget scales with chunk_count for the router's default budget.
    """
    profile = _profile("only", tier=1)
    calls: list[str] = []

    def execute(profile, prompt, call):
        calls.append(prompt)
        return "valid", "", 0

    router = ExternalAgentRouter((profile,), executor=execute)
    outputs = router.run_session(tuple(f"chunk-{i}" for i in range(7)))

    assert outputs == ("valid",) * 7
    assert calls == [f"chunk-{i}" for i in range(7)]
    assert router.last_result is not None
    assert router.last_result.failure_category is None


def test_router_session_thirteen_chunks_completes_with_full_scaled_budget():
    """Issue #89 review fix: 13 chunks must fit comfortably under the raised cap.

    A 13-chunk session's scaled budget is max(6, 13+2)=15, well under
    FIXED_MAX_AGENT_CALLS_CAP (20). Two profiles waste one call each (fail
    immediately without validating anything) before a third profile resumes
    from chunk 0 and validates all 13 chunks -- for exactly 15 total calls
    (2 wasted + 13 productive), landing precisely on the scaled budget without
    exceeding it. Before the cap was raised from 12 to 20, this same scenario
    would have hit "budget" partway through the third profile's attempt.
    """
    profiles = (
        _profile("fail1", tier=1, priority=1),
        _profile("fail2", tier=1, priority=2),
        _profile("good", tier=2, priority=1),
    )
    calls: list[tuple[str, str]] = []

    def execute(profile, prompt, call):
        calls.append((profile.id, prompt))
        if profile.id in {"fail1", "fail2"}:
            return "bad", "", 0
        return "valid", "", 0

    def validate(raw):
        if raw != "valid":
            raise ValueError("invalid")

    router = ExternalAgentRouter(profiles, executor=execute)
    outputs = router.run_session(
        tuple(f"chunk-{i}" for i in range(13)), response_validator=validate
    )

    assert outputs == ("valid",) * 13
    assert len(calls) == 15
    assert len(router.chunk_provenance) == 13
    assert router.last_result is not None
    assert router.last_result.failure_category is None


def test_router_session_call_budget_saturates_at_cap_for_oversized_session():
    """Issue #89: the scaled call budget must still saturate at the fixed cap.

    A 21-chunk session would need max(6, 21+2)=23 calls under the raw
    formula, but FIXED_MAX_AGENT_CALLS_CAP (20) bounds it -- the session
    must park after exactly 20 validated chunks rather than being allowed to
    grow without limit. 21 chunks is deliberately past the cap's declared
    "18 chunks + one fallback transition" design point (see
    ``effective_max_agent_calls``'s docstring), so hitting the ceiling here is
    the intended pathological-oversplit stop, not a regression of #89's fix.
    """
    profile = _profile("only", tier=1)

    def execute(profile, prompt, call):
        return "valid", "", 0

    router = ExternalAgentRouter((profile,), executor=execute)
    with pytest.raises(Exception, match="fallback exhausted"):
        router.run_session(tuple(f"chunk-{i}" for i in range(21)))

    assert len(router.chunk_provenance) == FIXED_MAX_AGENT_CALLS_CAP
    assert router.attempts[-1].failure_category == "budget"


def test_router_session_explicit_call_budget_override_is_not_scaled():
    """An explicitly configured budget (!= FIXED_MAX_AGENT_CALLS) stays a hard cap.

    An 8-chunk session's *default* budget would scale to 10 (8+2), but a
    caller that explicitly asked for a smaller shared budget (5) must keep
    getting exactly that: scaling only ever expands the unmodified default,
    it never overrides an explicit choice (redline #6 still applies).
    """
    profile = _profile("only", tier=1)

    def execute(profile, prompt, call):
        return "valid", "", 0

    router = ExternalAgentRouter((profile,), executor=execute, max_agent_calls=5)
    with pytest.raises(Exception, match="fallback exhausted"):
        router.run_session(tuple(f"chunk-{i}" for i in range(8)))

    assert len(router.chunk_provenance) == 5
    assert router.attempts[-1].failure_category == "budget"


def test_router_session_explicit_max_agent_calls_equal_to_default_still_scales():
    """Deliberate contract: an explicit ``max_agent_calls=6`` is NOT a hard cap.

    ``run_session`` cannot distinguish "the caller omitted max_agent_calls"
    from "the caller explicitly passed exactly FIXED_MAX_AGENT_CALLS (6)" --
    both look identical as ``self.max_agent_calls == FIXED_MAX_AGENT_CALLS``,
    and that is intentional, not an oversight. A sentinel that could tell
    them apart would break production: ``atomizer/config.py`` always passes
    ``max_agent_calls=`` explicitly (defaulting to FIXED_MAX_AGENT_CALLS), and
    the shipped ``atomizer.yaml`` template spells out
    ``external_agents.max_agent_calls: 6`` literally. If equality to the
    default opted a session out of scaling, issue #89's fix would never fire
    for any real deployment. So: passing exactly 6 must still scale.

    Two profiles waste one call each (fail without validating anything, as in
    the shared-budget tests), then a third profile validates all 8 chunks --
    for exactly 10 total calls (2 wasted + 8 productive), matching the scaled
    budget for an 8-chunk session (8 + 2 = 10) rather than the unscaled 6. If
    the explicit 6 were treated as a literal override (no scaling), this
    scenario would instead hit "budget" after only 4 productive chunks.
    """
    profiles = (
        _profile("fail1", tier=1, priority=1),
        _profile("fail2", tier=1, priority=2),
        _profile("good", tier=2, priority=1),
    )
    calls: list[tuple[str, str]] = []

    def execute(profile, prompt, call):
        calls.append((profile.id, prompt))
        if profile.id in {"fail1", "fail2"}:
            return "bad", "", 0
        return "valid", "", 0

    def validate(raw):
        if raw != "valid":
            raise ValueError("invalid")

    router = ExternalAgentRouter(
        profiles, executor=execute, max_agent_calls=FIXED_MAX_AGENT_CALLS
    )
    outputs = router.run_session(
        tuple(f"chunk-{i}" for i in range(8)), response_validator=validate
    )

    assert outputs == ("valid",) * 8
    assert len(calls) == 10
    assert len(router.chunk_provenance) == 8
    assert router.last_result is not None
    assert router.last_result.failure_category is None


def test_router_session_fallback_succeeds_within_scaled_call_budget():
    """Issue #89 review: a realistic single-fallback success path must not park.

    An 8-chunk session's scaled budget is 10 (8+2). Profile A's very first
    call fails; profile B then resumes from chunk 0 (issue #86 retention --
    nothing was validated yet, so there is nothing to resume past) and
    validates all 8 chunks. Total calls: 1 (A's failed attempt) + 8 (B's full
    run) = 9, comfortably within the scaled budget of 10 -- this is the
    ordinary case the +2 fallback margin exists for, not just a boundary
    calculation.
    """
    profiles = (_profile("a", tier=1), _profile("b", tier=2))
    calls: list[tuple[str, str]] = []

    def execute(profile, prompt, call):
        calls.append((profile.id, prompt))
        if profile.id == "a":
            return "bad", "", 0
        return "valid", "", 0

    def validate(raw):
        if raw != "valid":
            raise ValueError("invalid")

    router = ExternalAgentRouter(profiles, executor=execute)
    outputs = router.run_session(
        tuple(f"chunk-{i}" for i in range(8)), response_validator=validate
    )

    assert outputs == ("valid",) * 8
    assert len(calls) == 9
    assert calls[0] == ("a", "chunk-0")
    assert [entry.profile_id for entry in router.chunk_provenance] == ["b"] * 8
    assert router.last_result is not None
    assert router.last_result.failure_category is None
    assert router.last_result.fallback_reason == "degraded-success"


def test_router_session_call_budget_scaling_applies_across_fallback_transitions():
    """Issue #89: cross-profile call accumulation must respect the scaled cap.

    Three profiles waste one call each (fail without validating anything),
    then a fourth profile resumes from chunk 0 under the *shared*,
    chunk-count-scaled budget (7 chunks -> 9 calls). It validates 6 of the 7
    chunks before the shared budget (3 wasted + 6 productive = 9) is
    exhausted on the 7th. Redline #6 (budget is shared, never refilled per
    profile) holds simultaneously with the new scaling.
    """
    profiles = (
        _profile("fail1", tier=1, priority=1),
        _profile("fail2", tier=1, priority=2),
        _profile("fail3", tier=1, priority=3),
        _profile("good", tier=2, priority=1),
    )
    calls: list[tuple[str, str]] = []

    def execute(profile, prompt, call):
        calls.append((profile.id, prompt))
        if profile.id in {"fail1", "fail2", "fail3"}:
            return "bad", "", 0
        return "valid", "", 0

    def validate(raw):
        if raw != "valid":
            raise ValueError("invalid")

    router = ExternalAgentRouter(profiles, executor=execute)
    with pytest.raises(Exception, match="fallback exhausted"):
        router.run_session(
            tuple(f"chunk-{i}" for i in range(7)), response_validator=validate
        )

    assert calls == [
        ("fail1", "chunk-0"),
        ("fail2", "chunk-0"),
        ("fail3", "chunk-0"),
        ("good", "chunk-0"),
        ("good", "chunk-1"),
        ("good", "chunk-2"),
        ("good", "chunk-3"),
        ("good", "chunk-4"),
        ("good", "chunk-5"),
    ]
    assert [entry.profile_id for entry in router.chunk_provenance] == ["good"] * 6
    assert router.attempts[-1].profile_id == "good"
    assert router.attempts[-1].failure_category == "budget"


def test_router_uses_one_effective_path_for_eligibility_and_execution(tmp_path):
    executable = tmp_path / "path-agent"
    executable.write_text("#!/bin/sh\ncat >/dev/null\nprintf answer\n", encoding="utf-8")
    executable.chmod(0o755)
    profile = _profile("path-agent", argv=("path-agent",))
    router = ExternalAgentRouter(
        (profile,),
        execution_path=str(tmp_path),
    )
    assert router.run("prompt") == "answer"


def test_router_preserves_process_category_and_bounded_exit_evidence():
    from paulsha_hippo.agent_profiles import AgentRunError

    def execute(profile, prompt, call):
        raise AgentRunError(
            "external CLI failed",
            category="process",
            exit_code=3,
            stderr="Bearer do-not-persist",
        )

    router = ExternalAgentRouter((_profile("process", tier=1),), executor=execute)
    with pytest.raises(AgentRunError) as ctx:
        router.run("prompt")
    assert ctx.value.category == "process"
    assert router.attempts[0].exit_code == 3
    assert "exit 3" in str(ctx.value)
    assert "do-not-persist" not in router.attempts[0].stderr


def test_cache_identity_is_profile_specific():
    first = _profile("first")
    second = _profile("second")
    common = {"operation": "atomize", "config_hash": "c", "skill_hash": "s", "prompt_hash": "p"}
    assert cache_identity(profile=first, **common) != cache_identity(profile=second, **common)
    assert cache_identity(profile=first, **common, response_schema="2") != cache_identity(
        profile=first, **common, response_schema="1"
    )


def test_cache_namespace_includes_max_session_chunks():
    limited = _profile("first", max_session_chunks=6)
    unlimited = _profile("first")
    assert ExternalAgentRouter((limited,)).cache_namespace() != ExternalAgentRouter((unlimited,)).cache_namespace()


def test_router_cache_envelope_preserves_fallback_provenance(tmp_path):
    profiles = (_profile("first", tier=1), _profile("second", tier=2))

    def execute(profile, prompt, attempt):
        if profile.id == "first":
            raise RuntimeError("first unavailable")
        return "answer", "", 0

    first_router = ExternalAgentRouter(profiles, executor=execute)
    cached = CachingAgentClient(first_router, tmp_path)
    assert cached.run_cached("frozen prompt", "bound-key") == "answer"
    cache_payload = json.loads(cached.cache_path_for_key("bound-key").read_text())
    assert cache_payload["cache_schema"] == "2"
    assert cache_payload["response_schema"] == "1"
    assert cache_payload["provenance"]["fallback_reason"] == "degraded-success"
    assert len(cache_payload["attempts"]) == 2

    def should_not_execute(profile, prompt, attempt):
        raise AssertionError("cache hit must not launch an agent")

    second_router = ExternalAgentRouter(profiles, executor=should_not_execute)
    replay = CachingAgentClient(second_router, tmp_path)
    assert replay.run_cached("changed prompt text is not part of this identity", "bound-key") == "answer"
    assert replay.last_result is not None
    assert replay.last_result.fallback_reason == "degraded-success"
    assert len(second_router.attempts) == 2


def test_typed_router_rejects_legacy_raw_cache_and_rewrites_envelope(tmp_path):
    profiles = (_profile("first", tier=1),)
    calls = {"n": 0}

    def execute(profile, prompt, attempt):
        calls["n"] += 1
        return "answer", "", 0

    router = ExternalAgentRouter(profiles, executor=execute)
    cached = CachingAgentClient(router, tmp_path)
    cache_path = cached.cache_path_for_key("legacy-key")
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text("legacy raw answer", encoding="utf-8")

    assert cached.run_cached("prompt", "legacy-key") == "answer"
    assert calls["n"] == 1
    payload = json.loads(cache_path.read_text(encoding="utf-8"))
    assert payload["cache_schema"] == "2"
    assert payload["response_schema"] == "1"


def test_session_cache_lands_per_chunk_and_isolates_profiles(tmp_path):
    """Issue #86 / D3 3.3: a chunk lands the moment it validates -- callers do
    not wait for the whole session -- and each chunk's cache envelope is
    attributed to the profile that actually produced it, not the profile that
    happened to finish the session."""
    profiles = (_profile("first", tier=1), _profile("second", tier=2))
    calls: list[tuple[str, str]] = []

    def execute(profile, prompt, attempt):
        calls.append((profile.id, prompt))
        if profile.id == "first" and prompt == "chunk-1":
            return "bad", "", 0
        return "valid", "", 0

    def validate(raw):
        if raw != "valid":
            raise ValueError("invalid")

    keys = ("claude:s1__" + "a" * 64, "claude:s1__" + "b" * 64)
    first_router = ExternalAgentRouter(profiles, executor=execute)
    cached = CachingAgentClient(first_router, tmp_path)
    assert cached.run_session(
        ("chunk-0", "chunk-1"),
        cache_keys=keys,
        response_validator=validate,
        response_schema="1",
    ) == ("valid", "valid")
    # chunk-0 is retained from "first"; only chunk-1 is re-tried by "second".
    assert calls == [
        ("first", "chunk-0"),
        ("first", "chunk-1"),
        ("second", "chunk-1"),
    ]
    payloads = [json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.glob("*.json")]
    assert len(payloads) == 2
    assert all(payload["response_schema"] == "1" for payload in payloads)

    assert len(cached.last_cache_keys) == 2
    chunk0_payload = json.loads(cached.cache_path_for_key(cached.last_cache_keys[0]).read_text())
    chunk1_payload = json.loads(cached.cache_path_for_key(cached.last_cache_keys[1]).read_text())
    # No cross-profile pollution: each chunk's envelope names its own producer.
    assert chunk0_payload["provenance"]["profile_id"] == "first"
    assert chunk1_payload["provenance"]["profile_id"] == "second"

    # A mixed-profile session is a conservative miss on full-session replay
    # (tasks.md 3.3 only requires per-chunk landing/isolation, not a mixed
    # replay); the session genuinely re-executes rather than silently
    # combining stale single-profile candidate caches.
    replay_calls: list[tuple[str, str]] = []

    def replay_execute(profile, prompt, attempt):
        replay_calls.append((profile.id, prompt))
        if profile.id == "first" and prompt == "chunk-1":
            return "bad", "", 0
        return "valid", "", 0

    replay_router = ExternalAgentRouter(profiles, executor=replay_execute)
    replay = CachingAgentClient(replay_router, tmp_path)
    assert replay.run_session(
        ("chunk-0", "chunk-1"),
        cache_keys=keys,
        response_validator=validate,
        response_schema="1",
    ) == ("valid", "valid")
    assert replay_calls == [
        ("first", "chunk-0"),
        ("first", "chunk-1"),
        ("second", "chunk-1"),
    ]


def test_session_cache_lands_validated_chunk_even_when_session_later_exhausts(tmp_path):
    """Issue #86 finding: chunk-0 validates and must land on disk the instant
    it does -- if every remaining profile then fails chunk-1 and the whole
    session raises AgentRunError (park path), the already-validated chunk-0
    must not be silently discarded from the cache. This is distinct from
    ``test_session_cache_lands_per_chunk_and_isolates_profiles`` above, which
    only covers the case where the session as a whole eventually succeeds."""
    profiles = (_profile("first", tier=1), _profile("second", tier=2))

    def execute(profile, prompt, attempt):
        if prompt == "chunk-0":
            return "valid", "", 0
        return "bad", "", 0  # every profile fails on chunk-1

    def validate(raw):
        if raw != "valid":
            raise ValueError("invalid")

    keys = ("claude:s1__" + "a" * 64, "claude:s1__" + "b" * 64)
    router = ExternalAgentRouter(profiles, executor=execute)
    cached = CachingAgentClient(router, tmp_path)
    with pytest.raises(Exception, match="fallback exhausted"):
        cached.run_session(
            ("chunk-0", "chunk-1"),
            cache_keys=keys,
            response_validator=validate,
            response_schema="1",
        )

    payloads = [json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.glob("*.json")]
    # Only the validated chunk-0 landed; chunk-1 never validated under any
    # profile so nothing was written for it (no partial publication of a
    # chunk that never actually passed validation).
    assert len(payloads) == 1
    assert payloads[0]["output"] == "valid"
    assert payloads[0]["provenance"]["profile_id"] == "first"


# issue #114 的四個 deadline-break 測試原本把時間推進量寫死（700.0 / 650.0 /
# 350.0），那是照當時的 600s chain 下限校準的。#119 把下限提到 1200 後，寫死的
# 數字不再耗盡預算、deadline break 不會發生，測試意圖隨之失效。改以常數推導，
# 讓「幾棒之後耗盡」這個意圖不隨下限數值漂移。單 chunk session 走 chain 下限。
_EXHAUSTS_CHAIN_BUDGET = session_deadline_seconds(1) + 1.0
_HALF_CHAIN_BUDGET = session_deadline_seconds(1) / 2 + 1.0


def test_router_session_deadline_break_records_skipped_profile_provenance(monkeypatch):
    import time
    from paulsha_hippo.agent_profiles import AgentRunError

    claude = _profile("claude", tier=1, priority=1)
    codex = _profile("codex", tier=1, priority=2)
    cg = _profile("cg", tier=2, priority=1)
    local_vllm = _profile("local-vllm", tier=3, priority=1)

    current_time = [100.0]

    def mock_monotonic():
        return current_time[0]

    monkeypatch.setattr(time, "monotonic", mock_monotonic)

    def execute(profile, prompt, attempt):
        if profile.id == "claude":
            current_time[0] += _EXHAUSTS_CHAIN_BUDGET
            raise AgentRunError("claude timeout", category="timeout")
        return "answer", "", 0

    router = ExternalAgentRouter((claude, codex, cg, local_vllm), executor=execute)

    with pytest.raises(AgentRunError, match="fallback exhausted") as excinfo:
        router.run("prompt")

    attempt_profiles = [attempt.profile_id for attempt in router.attempts]
    assert attempt_profiles == ["claude", "codex", "cg", "local-vllm"]
    assert router.attempts[0].profile_id == "claude"
    assert router.attempts[0].failure_category == "timeout"

    for attempt in router.attempts[1:]:
        assert attempt.failure_category == "ineligible"
        assert attempt.stderr == "session_deadline"

    # "the session SHALL otherwise park exactly as before": the raised error
    # must report the terminal *real* attempt, never a synthetic skip record
    # -- otherwise llm_promoter maps timeout->transient into
    # ineligible->backend_unavailable and every parked artifact downstream
    # (ledger, _failed evidence, dream census, requeue category) flips.
    assert excinfo.value.category == "timeout"
    assert excinfo.value.profile_id == "claude"
    assert excinfo.value.stderr == "claude timeout"


def test_router_deadline_break_raise_reports_terminal_real_attempt(monkeypatch):
    """Production incident shape (issue #106 review finding): claude timeout ->
    codex timeout -> deadline break. Provenance gains skip records for cg and
    local-vllm, but the exhausted raise must stay byte-identical to pre-#106
    behavior: category/profile_id/stderr from the last profile that really ran
    (codex), not from the appended skip tail (local-vllm/session_deadline)."""
    import time
    from paulsha_hippo.agent_profiles import AgentRunError

    claude = _profile("claude", tier=1, priority=1)
    codex = _profile("codex", tier=1, priority=2)
    cg = _profile("cg", tier=2, priority=1)
    local_vllm = _profile("local-vllm", tier=3, priority=1)

    current_time = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: current_time[0])

    def execute(profile, prompt, attempt):
        current_time[0] += _HALF_CHAIN_BUDGET
        raise AgentRunError(f"{profile.id} timeout", category="timeout")

    router = ExternalAgentRouter((claude, codex, cg, local_vllm), executor=execute)

    with pytest.raises(AgentRunError, match="fallback exhausted") as excinfo:
        router.run("prompt")

    assert [attempt.profile_id for attempt in router.attempts] == [
        "claude", "codex", "cg", "local-vllm",
    ]
    assert router.attempts[0].failure_category == "timeout"
    assert router.attempts[1].failure_category == "timeout"
    assert router.attempts[2].failure_category == "ineligible"
    assert router.attempts[3].failure_category == "ineligible"

    assert excinfo.value.category == "timeout"
    assert excinfo.value.profile_id == "codex"
    assert excinfo.value.stderr == "codex timeout"


def test_router_mid_attempt_budget_break_records_skipped_profile_provenance(monkeypatch):
    """The chain deadline can also expire *inside* an attempt (multi-chunk
    session): the chunk loop raises category="budget", which is not a fallback
    category, so the router breaks at the bottom of the loop. The remaining
    profiles must get the same provenance-only skip records as a pre-attempt
    deadline break (reason "session_budget"), and the raise must still report
    the terminal real attempt."""
    import time
    from paulsha_hippo.agent_profiles import AgentRunError

    claude = _profile("claude", tier=1, priority=1)
    codex = _profile("codex", tier=1, priority=2)
    cg = _profile("cg", tier=2, priority=1)
    local_vllm = _profile("local-vllm", tier=3, priority=1)

    current_time = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: current_time[0])

    def execute(profile, prompt, attempt):
        # chunk-0 validates but eats the whole session deadline; chunk-1 then
        # hits the in-attempt remaining_seconds <= 0 budget raise.
        current_time[0] += _EXHAUSTS_CHAIN_BUDGET
        return "answer", "", 0

    router = ExternalAgentRouter((claude, codex, cg, local_vllm), executor=execute)

    with pytest.raises(AgentRunError, match="fallback exhausted") as excinfo:
        router.run_session(("chunk-0", "chunk-1"))

    assert [attempt.profile_id for attempt in router.attempts] == [
        "claude", "codex", "cg", "local-vllm",
    ]
    assert router.attempts[0].failure_category == "budget"
    for attempt in router.attempts[1:]:
        assert attempt.failure_category == "ineligible"
        assert attempt.stderr == "session_budget"
        assert attempt.elapsed_seconds == 0.0

    assert excinfo.value.category == "budget"
    assert excinfo.value.profile_id == "claude"


def test_router_deadline_break_records_circuit_open_profile_with_its_own_reason(monkeypatch):
    """A remaining profile whose circuit breaker is open would not have been
    executed even with budget to spare; the deadline-break skip records must
    not claim it was lost to the deadline. Issue #157 replaced the former
    silent omission (which let the profile vanish from provenance) with a
    record carrying the circuit reason instead of ``session_deadline``."""
    import time
    from paulsha_hippo.agent_profiles import AgentRunError

    claude = _profile("claude", tier=1, priority=1)
    codex = _profile("codex", tier=1, priority=2)
    cg = _profile("cg", tier=2, priority=1)
    local_vllm = _profile("local-vllm", tier=3, priority=1)

    current_time = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: current_time[0])

    def execute(profile, prompt, attempt):
        current_time[0] += _EXHAUSTS_CHAIN_BUDGET
        raise AgentRunError("claude timeout", category="timeout")

    router = ExternalAgentRouter((claude, codex, cg, local_vllm), executor=execute)
    router._circuit_open_until["cg"] = current_time[0] + 3600.0

    with pytest.raises(AgentRunError, match="fallback exhausted") as excinfo:
        router.run("prompt")

    assert [attempt.profile_id for attempt in router.attempts] == [
        "claude", "codex", "cg", "local-vllm",
    ]
    by_id = {attempt.profile_id: attempt for attempt in router.attempts}
    assert by_id["codex"].stderr == "session_deadline"
    assert by_id["local-vllm"].stderr == "session_deadline"
    assert by_id["cg"].failure_category == "ineligible"
    assert by_id["cg"].stderr.startswith("circuit_open")
    assert by_id["cg"].stderr != "session_deadline"
    # provenance 變多，raise 仍來自最後一個真跑的 attempt。
    assert excinfo.value.category == "timeout"
    assert excinfo.value.profile_id == "claude"


def test_router_skip_records_may_exceed_max_attempts(monkeypatch):
    """Documented issue-#106 semantic: skip records are appended after the
    loop has already decided to break, so len(attempts) may exceed
    max_attempts. They are provenance-only -- the raise still reports the
    terminal real attempt and no extra agent call is consumed."""
    import time
    from paulsha_hippo.agent_profiles import AgentRunError

    claude = _profile("claude", tier=1, priority=1)
    codex = _profile("codex", tier=1, priority=2)
    cg = _profile("cg", tier=2, priority=1)
    local_vllm = _profile("local-vllm", tier=3, priority=1)

    current_time = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: current_time[0])

    def execute(profile, prompt, attempt):
        current_time[0] += _EXHAUSTS_CHAIN_BUDGET
        raise AgentRunError("claude timeout", category="timeout")

    router = ExternalAgentRouter(
        (claude, codex, cg, local_vllm), executor=execute, max_attempts=3
    )

    with pytest.raises(AgentRunError, match="fallback exhausted") as excinfo:
        router.run("prompt")

    assert len(router.attempts) == 4
    assert [attempt.failure_category for attempt in router.attempts] == [
        "timeout", "ineligible", "ineligible", "ineligible",
    ]
    assert excinfo.value.category == "timeout"
    assert excinfo.value.profile_id == "claude"


def test_router_sufficient_deadline_provenance_unchanged():
    from paulsha_hippo.agent_profiles import AgentRunError

    profiles = (_profile("claude", tier=1, priority=1), _profile("codex", tier=1, priority=2))
    calls: list[str] = []

    def execute(profile, prompt, attempt):
        calls.append(profile.id)
        if profile.id == "claude":
            raise AgentRunError("failed", category="process")
        return "answer", "", 0

    router = ExternalAgentRouter(profiles, executor=execute)
    assert router.run("prompt") == "answer"
    assert calls == ["claude", "codex"]
    assert [attempt.profile_id for attempt in router.attempts] == ["claude", "codex"]
    assert router.attempts[0].failure_category == "process"
    assert router.attempts[1].failure_category is None




def test_session_floor_admits_two_full_per_call_budgets():
    """Issue #119：單次呼叫上限與 chain 下限之間必須留得下第二棒。

    `_run_one` 收到的是 ``min(profile.timeout, remaining_seconds)``，所以當
    chain 下限等於單次上限時，第一棒耗盡自己的預算就把整條 chain 吃光，
    fallback 一秒都拿不到——正是 #85 註解點名的結構性飢餓。把單次上限由
    300 提到 600（#74 實測 local-vllm effort high 需 400s，300s 讓 tier-3 對
    大 payload 結構上不可能完成）之後，下限必須同步上抬，否則修好 tier-3
    的同時會廢掉小 session 的 fallback。
    """
    assert FIXED_SESSION_DEADLINE_SECONDS >= 2 * FIXED_TIMEOUT_SECONDS


def test_first_profile_burning_full_per_call_budget_does_not_starve_fallback(monkeypatch):
    """第一棒燒滿單次預算後，第二棒仍必須拿得到一次完整呼叫。

    以假時鐘取代真 sleep：executor 每次被呼叫就把時鐘推進整個單次上限，
    模擬「跑到自己的上限才失敗」的最壞情況。單 chunk session 走 chain 下限。
    """
    clock = {"now": 0.0}
    monkeypatch.setattr(
        "paulsha_hippo.agent_profiles.time.monotonic", lambda: clock["now"]
    )

    profiles = (_profile("first", tier=1), _profile("second", tier=2))
    calls: list[str] = []

    def execute(profile, prompt, call):
        calls.append(profile.id)
        clock["now"] += FIXED_TIMEOUT_SECONDS
        if profile.id == "first":
            raise AgentRunError(
                "agent timed out", category="timeout", profile_id=profile.id
            )
        return "valid", "", 0

    router = ExternalAgentRouter(profiles, executor=execute)
    assert router.run_session(("chunk-0",)) == ("valid",)
    assert calls == ["first", "second"]
