"""宣告式 external headless agent profiles 與 bounded fallback router。

Hippo 只負責把一個 frozen prompt 交給外部 CLI；OAuth、API key、endpoint
與登入生命週期永遠留在 CLI/launcher 邊界外。這個模組故意不提供 HTTP、TCP
或 credential-env 解析 API。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, ClassVar, Mapping, Protocol, Sequence


ROUTER_CONTRACT_VERSION = "1"
RESPONSE_SCHEMA_VERSION = "1"
MIN_PROVIDER_CONTEXT = 32_768
# 宣告的 provider_context 達到此值，才會收到附有其他批內容的 prompt（上限 96 KiB）。
SESSION_CONTEXT_MIN_PROVIDER = 131_072
# Bound for a *single* agent call; hang protection. Raised 300 -> 600 by issue
# #119. 300s was calibrated from the same measurements as
# FIXED_PER_CHUNK_DEADLINE_SECONDS below (per-chunk completion of roughly
# 190.5s / 244s), leaving the worst measured chunk only 56s -- 19% -- of
# headroom, so any chunk slightly heavier than the measurement window hit the
# cap and fell through the chain. Worse, issue #74 measured local-vllm needing
# 400s at effort high, which made the tier-3 fallback structurally incapable of
# finishing a large payload no matter how much chain budget remained.
#
# An idle-based ("progress-aware") detector would be the principled way to tell
# a hung call from a slow-but-progressing one, and was evaluated first. It is
# not implementable here: `claude --print` emits nothing until completion
# (measured: a 12.0s run delivered all 2632 bytes in a single read at 12.0s,
# zero bytes before), so an idle detector observes total silence for the entire
# call and would kill every slow call at whatever threshold it used. Streaming
# would require `--output-format stream-json`, which breaks the single-JSON
# response contract the router parses.
FIXED_TIMEOUT_SECONDS = 600
# Bound for the *whole* fallback chain, distinct from FIXED_TIMEOUT_SECONDS which
# bounds a *single* agent call. Conflating the two structurally starves every
# profile after the first: `_run_one` receives
# `min(profile.timeout, remaining_seconds)`, so when four eligible profiles share
# one agent's worth of budget the tier-3 fallback can never get its allotted
# time. Measured: claude 35.1s + codex 16.5s + cg 66.6s consumed 118s of a 300s
# session budget, leaving local-vllm 181s for work that needed 203s.
#
# The floor must therefore stay at least two per-call budgets wide, or a first
# profile that burns its full call leaves the fallback nothing at all -- the
# same starvation in a new place. #119 raised it 600 -> 1200 in lockstep with
# the per-call cap; `test_session_floor_admits_two_full_per_call_budgets` locks
# the invariant so a future bump to one constant cannot silently re-open it.
# NOTE: `atomizer/config.py` rejects any `external_agents.deadline_seconds`
# that is not exactly this value, so changing it REQUIRES updating the shipped
# `atomizer.yaml` template *and* every deployment's live config in the same
# release -- an unsynchronized live config fails every dream cycle closed.
FIXED_SESSION_DEADLINE_SECONDS = 1200
# 240s/chunk is anchored by observed per-chunk completion on large sessions
# (roughly 190.5s / 244s in measured profiles); the cap was tuned so one
# session doesn't monopolize the hourly timer cycle.
FIXED_PER_CHUNK_DEADLINE_SECONDS = 240
FIXED_SESSION_DEADLINE_CAP_SECONDS = 1800
FIXED_MAX_OUTPUT_TOKENS = 2_048
FIXED_MAX_ATTEMPTS = 6
FIXED_MAX_AGENT_CALLS = 6
# #85 scaled the session *time* budget by chunk count but left the *call*
# budget fixed at FIXED_MAX_AGENT_CALLS, so a 7+ chunk session with plenty of
# time remaining still hit the fixed call ceiling on its 7th chunk and was
# parked (issue #89). FIXED_MAX_AGENT_CALLS_CAP bounds how far
# ``effective_max_agent_calls`` may scale that budget up.
#
# The call cap's defensive purpose is to stop *runaway retries*, not to
# out-race the 1800s time budget (#85) on ordinary linear progress:
# ``chunk_count + 2`` is already a linear upper bound (one chunk per call plus
# one fallback transition's worth of margin), so the cap should sit above the
# largest chunk_count the time budget can plausibly reach, not below it. An
# earlier value of 12 made every session >=13 chunks mathematically unparkable
# on zero failures (chunk_count + 2 > 12 for chunk_count >= 11), which
# defeated the whole fix for exactly the large sessions it targeted. 20 covers
# up to 18 chunks plus one fallback transition's margin before saturating;
# beyond that a session is pathologically over-split, and hitting the cap
# there is a reasonable defensive stop that still leaves budget-park evidence
# behind (rather than an unbounded call count).
FIXED_MAX_AGENT_CALLS_CAP = 20
FALLBACK_ON = (
    "ineligible",
    "auth",
    "rate_limit",
    "quota",
    "capacity",
    "context_capability",
    "timeout",
    "transport",
    "process",
    "empty_output",
    "invalid_output",
)
ALLOWED_FALLBACK_CATEGORIES = frozenset(FALLBACK_ON)
NON_FALLBACK_CATEGORIES = frozenset({"policy", "config", "schema", "unsafe", "budget"})

_PLACEHOLDER_RE = re.compile(r"\{([A-Z][A-Z0-9_]*)\}")
_ALLOWED_PLACEHOLDERS = {"MODEL", "EFFORT"}
_FORBIDDEN_TOKENS = {
    "--yolo",
    "--autopilot",
    "--dangerously-skip-permissions",
    "--no-sandbox",
}
_PERMISSION_MODE_FLAG = "--permission-mode"
# A permission mode is part of the command contract, not just a safety knob.
# ``plan`` puts the external agent into an approval workflow (explore → design →
# ExitPlanMode): handed a real atomization prompt it answers with prose asking
# how to proceed instead of the frozen response document, so no JSON reaches the
# parser at all.  ``bypassPermissions`` is the flag-value spelling of the
# already-forbidden ``--dangerously-skip-permissions`` token.  Write protection
# never depended on either: it comes from the zero-tool argument.
_FORBIDDEN_PERMISSION_MODES = {
    "plan": (
        "--permission-mode plan conflicts with the single-JSON response contract"
    ),
    "bypasspermissions": (
        "--permission-mode bypassPermissions is a permission bypass and is forbidden"
    ),
}
_SHELL_TOKENS = {"bash", "sh", "zsh", "fish", "cmd", "powershell"}
_SHELL_META = set(";&|<>$`\\")
_CREDENTIAL_NAME_RE = re.compile(
    r"(?:api[_-]?key|token|secret|password|oauth|credential|private[_-]?key)",
    re.IGNORECASE,
)


def session_deadline_seconds(chunk_count: int) -> int:
    """Scale session budget by chunk count with fixed floor and fixed cap."""
    if chunk_count <= 0:
        return FIXED_SESSION_DEADLINE_SECONDS
    return min(
        FIXED_SESSION_DEADLINE_CAP_SECONDS,
        max(FIXED_SESSION_DEADLINE_SECONDS, FIXED_PER_CHUNK_DEADLINE_SECONDS * chunk_count),
    )


def effective_max_agent_calls(chunk_count: int) -> int:
    """Scale the per-session agent-call budget by chunk count (issue #89).

    Mirrors ``session_deadline_seconds``'s floor/cap shape, but for the call
    budget rather than the time budget: ``FIXED_MAX_AGENT_CALLS`` (6) is the
    floor, so behavior for a <=4 chunk session is unchanged (``4 + 2 == 6``).
    The ``+2`` fallback margin matches issue #86's chunk-retention contract --
    a mid-session fallback transition only needs to redo the chunks the
    outgoing profile left unvalidated, not the whole prompt sequence, so 2
    extra calls cover one fallback transition's wasted call without
    unbounding the budget.

    ``FIXED_MAX_AGENT_CALLS_CAP`` (20) exists to stop *runaway retries*, not
    to out-race ordinary linear progress: ``chunk_count + 2`` is itself a
    linear upper bound on the calls a session with at most one fallback
    transition can need, so the cap must sit above the largest chunk_count
    the #85 time budget (1800s cap / 240s-per-chunk ~= 7.5 chunks) can
    plausibly reach, or every large session the fix targets becomes
    mathematically unparkable-free again. A prior cap of 12 made every
    session >=13 chunks hit the ceiling on zero failures (``chunk_count + 2
    > 12`` once chunk_count >= 11), which reintroduced issue #89's park for
    exactly the sessions this function exists to unblock. 20 covers up to 18
    chunks plus one fallback transition before saturating; a session needing
    more than that is pathologically over-split, and parking there (with
    budget-park evidence) is a reasonable defensive stop rather than an
    unbounded call count.

    This function is called from ``ExternalAgentRouter.run_session`` only
    when the router was constructed with the *unmodified default*
    (``self.max_agent_calls == FIXED_MAX_AGENT_CALLS``); see the call site
    for why an explicit value of exactly 6 is indistinguishable from -- and
    therefore still scales like -- accepting the default.
    """
    if chunk_count <= 0:
        return FIXED_MAX_AGENT_CALLS
    return min(
        FIXED_MAX_AGENT_CALLS_CAP,
        max(FIXED_MAX_AGENT_CALLS, chunk_count + 2),
    )


class ProfileConfigError(ValueError):
    """Profile 設定不安全或不完整。"""


class AgentRunError(RuntimeError):
    """Router 不能完成一次 bounded external-agent attempt。"""

    def __init__(
        self,
        message: str,
        *,
        category: str = "process",
        profile_id: str | None = None,
        exit_code: int | None = None,
        stderr: str = "",
        output_bytes: int = 0,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.profile_id = profile_id
        self.exit_code = exit_code
        self.stderr = stderr
        self.output_bytes = output_bytes


ResponseValidator = Callable[[str], object]


class ProfileHealth(Protocol):
    """跨 session／跨 process 的 profile 健康狀態（issue #157）。

    Router 只透過這兩個方法讀寫，並帶上自己的 task class（狀態依 task class
    分開記錄）；實作（``paulsha_hippo.agent_health``）負責持久化與退避策略。
    任何例外都被 router 吞掉——健康狀態是建議性的，不得讓蒸餾本身失敗。
    """

    def blocked_reason(self, profile: "AgentProfile", task_class: str) -> str | None:
        """回傳目前不應嘗試此 profile 的原因；可嘗試時回 None。"""

    def record_outcome(
        self, profile: "AgentProfile", result: "AgentRunResult", task_class: str
    ) -> None:
        """記錄一次真實 attempt 的結果（成功或失敗）。"""


def sanitize_stderr(value: object, *, limit: int = 500) -> str:
    """只留下 bounded、可持久化的 stderr evidence。

    Codex 複驗 BLOCKING：redaction 必須先於截斷。這是兩層 sanitize 的第一層
    （下游 pipeline 的 attempts_detail 會再用
    ``ledger.processing.sanitize_error_text`` 覆蓋一次），但它只看得到已經
    被本函式截斷過的文字——若 secret（如 GitHub PAT）跨越 ``limit`` 邊界，
    「先截斷」會把 token 腰斬成低於 ``policy/secrets.yaml`` 規則最小長度的
    殘片，令 regex 比對不到，殘片明文就會落入
    ``runtime/queue/_failed/*.json``。因此這裡在最終截斷之前先套用 baseline
    secret redaction（``ledger.processing.redact_secret_text``，fail-closed、
    不可被 override 弱化），對齊 ``processing.sanitize_error_text`` 已明文的
    既有契約。既有行為順序（ANSI 剝除／控制字元過濾／具名前綴遮蔽／home
    替換）維持不變，只在「截斷之前」插入這一層。
    """
    text = str(value or "")
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = "".join(char for char in text if char in "\n\t" or ord(char) >= 32)
    text = re.sub(r"(?i)(bearer\s+|api[_-]?key\s*[=:]\s*|token\s*[=:]\s*)\S+", r"\1[REDACTED]", text)
    home = str(Path.home())
    if home and home != "/":
        text = text.replace(home, "~")
    text = " ".join(text.split())
    from .ledger.processing import redact_secret_text

    text = redact_secret_text(text)
    return text[:limit]


def _tuple_strings(
    value: object, field_name: str, *, allow_empty: bool = False
) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ProfileConfigError(f"{field_name} must be a list of strings")
    if any(
        not isinstance(item, str) or (not allow_empty and not item.strip())
        for item in value
    ):
        raise ProfileConfigError(f"{field_name} must be a list of non-empty strings")
    result = tuple(item.strip() for item in value)
    if not result:
        raise ProfileConfigError(f"{field_name} must not be empty")
    return result


@dataclass(frozen=True)
class AgentProfile:
    id: str
    tier: int
    priority: int
    traits: tuple[str, ...]
    task_classes: tuple[str, ...]
    model: str
    effort: str
    supported_efforts: tuple[str, ...]
    argv: tuple[str, ...]
    supported_models: tuple[str, ...] = ()
    timeout: int = FIXED_TIMEOUT_SECONDS
    provider_context: int = MIN_PROVIDER_CONTEXT
    revision: str = "1"
    max_session_chunks: int | None = None
    enabled: bool = True
    native_fallback_disabled: bool = True
    zero_tool: bool = True
    no_mcp: bool = True
    no_custom_instructions: bool = True
    no_user_interaction: bool = True
    no_remote: bool = True
    fallback_on: tuple[str, ...] = FALLBACK_ON
    metadata: Mapping[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "AgentProfile":
        forbidden_fields = {
            str(key) for key in raw
            if _CREDENTIAL_NAME_RE.search(str(key))
            or str(key).lower() in {"base_url", "provider_url", "oauth_state", "secret_path"}
        }
        if forbidden_fields:
            raise ProfileConfigError(
                "profile contains prohibited credential/provider field(s): "
                + ", ".join(sorted(forbidden_fields))
            )
        required = {"id", "tier", "priority", "traits", "task_classes", "model", "effort", "supported_efforts", "argv"}
        missing = sorted(required - set(raw))
        if missing:
            raise ProfileConfigError(f"profile missing fields: {', '.join(missing)}")
        profile_id = raw["id"]
        if not isinstance(profile_id, str) or not profile_id or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", profile_id):
            raise ProfileConfigError("profile.id must be a lowercase identifier")
        try:
            tier = int(raw["tier"])
            priority = int(raw["priority"])
        except (TypeError, ValueError) as exc:
            raise ProfileConfigError(f"profile {profile_id}: tier/priority must be integers") from exc
        if tier not in {1, 2, 3} or priority < 0:
            raise ProfileConfigError(f"profile {profile_id}: invalid tier/priority")
        model = raw["model"]
        effort = raw["effort"]
        if not isinstance(model, str) or not model.strip() or not isinstance(effort, str) or not effort.strip():
            raise ProfileConfigError(f"profile {profile_id}: model/effort must be non-empty strings")
        supported = _tuple_strings(raw["supported_efforts"], f"profile {profile_id}.supported_efforts")
        supported_models = _tuple_strings(
            raw.get("supported_models", [model]),
            f"profile {profile_id}.supported_models",
        )
        for field_name, values in (
            ("supported_models", supported_models),
            ("supported_efforts", supported),
        ):
            if any(
                value.startswith("-")
                or any(char.isspace() or char in _SHELL_META or char in "{}\x00" for char in value)
                for value in values
            ):
                raise ProfileConfigError(
                    f"profile {profile_id}: {field_name} contains an unsafe value"
                )
        if model not in supported_models:
            raise ProfileConfigError(f"profile {profile_id}: model is not supported")
        if effort not in supported:
            raise ProfileConfigError(f"profile {profile_id}: effort is not supported")
        argv = _validate_argv(
            _tuple_strings(
                raw["argv"], f"profile {profile_id}.argv", allow_empty=True
            ),
            profile_id,
        )
        timeout = int(raw.get("timeout", FIXED_TIMEOUT_SECONDS))
        provider_context = int(raw.get("provider_context", MIN_PROVIDER_CONTEXT))
        max_session_chunks_raw = raw.get("max_session_chunks")
        if max_session_chunks_raw is None:
            max_session_chunks = None
        else:
            if (
                not isinstance(max_session_chunks_raw, int)
                or isinstance(max_session_chunks_raw, bool)
                or max_session_chunks_raw <= 0
            ):
                raise ProfileConfigError(
                    f"profile {profile_id}: max_session_chunks must be a positive integer"
                )
            max_session_chunks = max_session_chunks_raw
        if timeout != FIXED_TIMEOUT_SECONDS:
            raise ProfileConfigError(f"profile {profile_id}: timeout is fixed at {FIXED_TIMEOUT_SECONDS}")
        if provider_context < MIN_PROVIDER_CONTEXT:
            raise ProfileConfigError(f"profile {profile_id}: provider_context must be at least {MIN_PROVIDER_CONTEXT}")
        bool_fields = (
            "native_fallback_disabled", "zero_tool", "no_mcp", "no_custom_instructions",
            "no_user_interaction", "no_remote",
        )
        for field_name in bool_fields:
            if raw.get(field_name, True) is not True:
                raise ProfileConfigError(f"profile {profile_id}: {field_name} must be true")
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ProfileConfigError(f"profile {profile_id}: enabled must be boolean")
        return cls(
            id=profile_id,
            tier=tier,
            priority=priority,
            traits=_tuple_strings(raw["traits"], f"profile {profile_id}.traits"),
            task_classes=_tuple_strings(raw["task_classes"], f"profile {profile_id}.task_classes"),
            model=model.strip(),
            effort=effort.strip(),
            supported_efforts=supported,
            argv=argv,
            supported_models=supported_models,
            timeout=timeout,
            provider_context=provider_context,
            max_session_chunks=max_session_chunks,
            revision=str(raw.get("revision", "1")),
            enabled=enabled,
            fallback_on=_validate_fallback_on(
                raw.get("fallback_on", FALLBACK_ON),
                f"profile {profile_id}.fallback_on",
            ),
            # Unknown values are intentionally not retained: profile objects are
            # later serialized into provenance/cache identity and must not become
            # an accidental secret/config sink.
            metadata={},
        )

    def render_argv(self) -> tuple[str, ...]:
        rendered: list[str] = []
        for token in self.argv:
            if token == "{MODEL}":
                rendered.append(self.model)
            elif token == "{EFFORT}":
                rendered.append(self.effort)
            else:
                rendered.append(token)
        return tuple(rendered)

    def command_fingerprint(self) -> str:
        return fingerprint_argv(self.render_argv())

    def eligible(
        self,
        *,
        task_class: str = "atomization",
        path: str | None = None,
        chunk_count: int | None = None,
    ) -> tuple[bool, str]:
        if not self.enabled:
            return False, "disabled"
        if task_class not in self.task_classes:
            return False, "task_class"
        if (
            self.max_session_chunks is not None
            and chunk_count is not None
            and chunk_count > self.max_session_chunks
        ):
            return False, "session_size"
        if self.provider_context < MIN_PROVIDER_CONTEXT:
            return False, "context_budget"
        if not self.native_fallback_disabled:
            return False, "native_fallback"
        if not all((self.zero_tool, self.no_mcp, self.no_custom_instructions, self.no_user_interaction, self.no_remote)):
            return False, "unsafe_restriction"
        executable = self.render_argv()[0]
        path = effective_path(path)
        if Path(executable).is_absolute():
            if not Path(executable).is_file() or not os.access(executable, os.X_OK):
                return False, "executable"
        elif shutil.which(executable, path=path) is None:
            return False, "executable"
        return True, "eligible"


def _validate_argv(argv: tuple[str, ...], profile_id: str) -> tuple[str, ...]:
    if not argv:
        raise ProfileConfigError(f"profile {profile_id}.argv must not be empty")
    for index, token in enumerate(argv):
        if not token:
            if index == 0 or argv[index - 1] not in {"--tools", "--allowed-tools"}:
                raise ProfileConfigError(
                    f"profile {profile_id}.argv[{index}] is an unsafe empty argument"
                )
            continue
        if any(char in token for char in _SHELL_META):
            raise ProfileConfigError(f"profile {profile_id}.argv[{index}] contains shell syntax")
        if "{PROMPT}" in token or "PROMPT" in token:
            raise ProfileConfigError(f"profile {profile_id}: prompt must be supplied through stdin")
        placeholders = _PLACEHOLDER_RE.findall(token)
        if placeholders and (token not in {"{MODEL}", "{EFFORT}"} or any(name not in _ALLOWED_PLACEHOLDERS for name in placeholders)):
            raise ProfileConfigError(f"profile {profile_id}: only complete-token MODEL/EFFORT placeholders are allowed")
        token_name = Path(token).name.lower()
        flag_name = token.lower().split("=", 1)[0]
        if token_name in _SHELL_TOKENS or flag_name in _FORBIDDEN_TOKENS:
            raise ProfileConfigError(f"profile {profile_id}: forbidden executable/flag {token}")
        if flag_name == _PERMISSION_MODE_FLAG:
            mode = (
                token.split("=", 1)[1]
                if "=" in token
                else (argv[index + 1] if index + 1 < len(argv) else "")
            )
            reason = _FORBIDDEN_PERMISSION_MODES.get(mode.strip().casefold())
            if reason:
                raise ProfileConfigError(f"profile {profile_id}: {reason}")
    if len(argv) >= 2 and argv[0].split("/")[-1] in _SHELL_TOKENS and argv[1] in {"-c", "-lc"}:
        raise ProfileConfigError(f"profile {profile_id}: shell wrapper is forbidden")
    if any(token in _FORBIDDEN_TOKENS for token in argv):
        raise ProfileConfigError(f"profile {profile_id}: permission bypass is forbidden")
    return argv


def _validate_fallback_on(value: object, field_name: str) -> tuple[str, ...]:
    values = _tuple_strings(value, field_name)
    if len(set(values)) != len(values):
        raise ProfileConfigError(f"{field_name} must not contain duplicate categories")
    forbidden = sorted(set(values) & NON_FALLBACK_CATEGORIES)
    if forbidden:
        raise ProfileConfigError(
            f"{field_name} contains non-fallback categories: {', '.join(forbidden)}"
        )
    unknown = sorted(set(values) - ALLOWED_FALLBACK_CATEGORIES)
    if unknown:
        raise ProfileConfigError(
            f"{field_name} is outside the immutable fallback allowlist: "
            + ", ".join(unknown)
        )
    # Canonical order prevents configuration ordering from changing routing or
    # cache identity.  The tuple is immutable once it enters the frozen profile.
    return tuple(category for category in FALLBACK_ON if category in values)


# Claude Code 的預設系統提示把模型設定成「終端機上的對話助理」並要求 Markdown
# 排版；它會壓過 user prompt 裡「不得有 markdown fence／前後散文」的輸出契約
# （issue #157：以 main 的 prompt 組裝與 claude argv 對合成 session 實測，6 次
# 中 4 次輸出被包進 ```json fence 或前置散文，嚴格 parser 在模型跑完整段生成後
# 才判 invalid_output）。``--system-prompt`` 以這段任務中立的輸出契約取代預設
# 系統提示後 8/8 皆為合法輸出（title 類純文字任務照常輸出單行標題）。它只約束
# 輸出框架，不描述任何 schema，因此 atomization／title／skillopt 可以共用。
# 字串必須維持 argv-safe：不得含 shell metacharacter、大寫 PROMPT 或 {NAME}
# placeholder（見 ``_validate_argv``）。
DISTILLER_SYSTEM_PROMPT = (
    "You are a non-interactive text-transformation function invoked by a program, "
    "not a chat assistant. Reply with exactly the output the user message asks for, "
    "in exactly the format it specifies. Your reply is consumed verbatim by a strict "
    "machine parser: never wrap it in Markdown or code fences, and never add headings, "
    "commentary, or any other text before or after it."
)

# tier-1 max_session_chunks (issue #89): 1800s session-deadline cap (#85) /
# 240s-per-chunk ~= 7.5 chunks, so 7 keeps a 7-chunk large session on tier-1
# (claude/codex) instead of pushing it to tier-2 cg, whose large-payload
# output quality is unproven (production evidence: cg exit 3 with truncated,
# unparseable JSON on a >6-chunk session that fell through when tier-1 was
# still capped at 6).
_TIER1_MAX_SESSION_CHUNKS = 7
_CG_MAX_SESSION_CHUNKS = 6


def default_profiles() -> tuple[AgentProfile, ...]:
    rows = (
        ("claude", 1, 10, ("judge", "reasoner"), ("atomization", "title", "skillopt"), "sonnet", "high", ("medium", "high", "xhigh"), ("claude", "--model", "{MODEL}", "--effort", "{EFFORT}", "--safe-mode", "--disable-slash-commands", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--tools", "", "--no-session-persistence", "--system-prompt", DISTILLER_SYSTEM_PROMPT, "--print"), _TIER1_MAX_SESSION_CHUNKS),
        ("codex", 1, 20, ("judge", "reasoner"), ("atomization", "title", "skillopt"), "gpt-5.6-sol", "high", ("high",), ("codex", "exec", "--model", "{MODEL}", "-c", "model_reasoning_effort=high", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--disable", "shell_tool", "-"), _TIER1_MAX_SESSION_CHUNKS),
        ("agy", 2, 10, ("fast", "responsive"), ("title", "skillopt"), "default", "medium", ("low", "medium", "high"), ("agy", "--model", "{MODEL}", "--effort", "{EFFORT}", "--mode", "plan", "--sandbox", "--print"), None),
        ("cg", 2, 20, ("heavy-implementation", "fast"), ("atomization", "title", "skillopt"), "default", "high", ("medium", "high", "xhigh"), ("cg", "--model", "{MODEL}", "--effort", "{EFFORT}", "--headless", "--stdin"), _CG_MAX_SESSION_CHUNKS),
        ("co-gem", 3, 10, ("low-cost", "fallback"), ("atomization", "title", "skillopt"), "local", "low", ("low", "medium"), ("co-gem", "--model", "{MODEL}", "--effort", "{EFFORT}", "--headless", "--stdin"), None),
        ("claude-gem", 3, 20, ("low-cost", "fallback"), ("atomization", "title", "skillopt"), "local", "low", ("low", "medium"), ("claude-gem", "--model", "{MODEL}", "--effort", "{EFFORT}", "--headless", "--stdin"), None),
    )
    disabled = {"cg", "co-gem", "claude-gem"}
    return tuple(AgentProfile(
        id=profile_id, tier=tier, priority=priority, traits=traits, task_classes=tasks,
        model=model, effort=effort, supported_efforts=efforts, argv=argv,
        supported_models=(model,), enabled=profile_id not in disabled,
        max_session_chunks=max_session_chunks,
        provider_context=200_000 if profile_id == "claude" else MIN_PROVIDER_CONTEXT,
    ) for profile_id, tier, priority, traits, tasks, model, effort, efforts, argv, max_session_chunks in rows)


def profiles_from_config(value: object) -> tuple[AgentProfile, ...]:
    if value is None:
        return default_profiles()
    if isinstance(value, Mapping):
        values = []
        for profile_id, raw in value.items():
            if not isinstance(raw, Mapping):
                raise ProfileConfigError(f"profile {profile_id} must be a mapping")
            values.append({"id": profile_id, **raw})
    elif isinstance(value, Sequence) and not isinstance(value, str):
        values = list(value)
    else:
        raise ProfileConfigError("external_agents.profiles must be a list or mapping")
    profiles = tuple(AgentProfile.from_mapping(raw) for raw in values if isinstance(raw, Mapping))
    if len(profiles) != len(values):
        raise ProfileConfigError("external_agents.profiles contains a non-mapping")
    validate_profiles(profiles)
    return profiles


def validate_profiles(profiles: Sequence[AgentProfile]) -> None:
    ids = [profile.id for profile in profiles]
    if len(set(ids)) != len(ids):
        raise ProfileConfigError("profile IDs must be unique")
    ordered = sorted(profiles, key=lambda profile: (profile.tier, profile.priority, profile.id))
    if [profile.id for profile in ordered] != ids and len(profiles) > 1:
        # Configuration order is not routing authority; accepting it is fine, but
        # duplicate tier/priority would make behavior ambiguous.
        pass
    if any(profile.priority == other.priority and profile.tier == other.tier and profile.id != other.id for profile in profiles for other in profiles):
        raise ProfileConfigError("same-tier priorities must be unique")
    for profile in profiles:
        _validate_argv(profile.argv, profile.id)
        canonical_fallback = _validate_fallback_on(
            profile.fallback_on,
            f"profile {profile.id}.fallback_on",
        )
        if tuple(profile.fallback_on) != canonical_fallback:
            raise ProfileConfigError(
                f"profile {profile.id}.fallback_on is not in canonical immutable order"
            )


def fingerprint_argv(argv: Sequence[str]) -> str:
    """Hash command identity without persisting a personal absolute path."""
    normalized = []
    for token in argv:
        value = str(token)
        if os.path.isabs(value):
            value = Path(value).name
        normalized.append(value)
    return hashlib.sha256(json.dumps(normalized, separators=(",", ":")).encode("utf-8")).hexdigest()


def cache_identity(
    *,
    operation: str,
    profile: AgentProfile,
    config_hash: str,
    skill_hash: str,
    prompt_hash: str,
    response_schema: str = RESPONSE_SCHEMA_VERSION,
    fallback_reason: str | None = None,
) -> str:
    payload = {
        "operation": operation,
        "response_schema": response_schema,
        "router_contract": ROUTER_CONTRACT_VERSION,
        "profile_id": profile.id,
        "profile_revision": profile.revision,
        "tier": profile.tier,
        "model": profile.model,
        "effort": profile.effort,
        "command_fingerprint": profile.command_fingerprint(),
        "config_hash": config_hash,
        "skill_hash": skill_hash,
        "prompt_hash": prompt_hash,
        "fallback_reason": fallback_reason,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AgentRunResult:
    profile_id: str
    profile_revision: str
    tier: int
    attempt_index: int
    requested_model: str
    requested_effort: str
    observed_model: str | None
    model_verification: str
    command_fingerprint: str
    elapsed_seconds: float
    failure_category: str | None = None
    stderr: str = ""
    exit_code: int | None = None
    fallback_reason: str | None = None
    priority: int = 0
    response_schema: str = RESPONSE_SCHEMA_VERSION
    output_bytes: int = 0


def classify_failure(stderr: object, *, exit_code: int | None = None) -> str:
    """Map bounded CLI diagnostics to the router's allowlisted transitions."""
    value = sanitize_stderr(stderr).casefold()
    if re.search(r"\b(unauthorized|unauthenticated|login required|not logged in|auth failed)\b", value):
        return "auth"
    if re.search(r"\b(rate.?limit|quota|too many requests|resource exhausted)\b", value):
        return "quota"
    if re.search(r"\b(overloaded|capacity|temporarily unavailable)\b", value):
        return "capacity"
    if re.search(r"\b(context window|context length|too many tokens)\b", value):
        return "context_capability"
    if re.search(r"\b(connection|network|dns|transport|econn|timed? out)\b", value):
        return "transport"
    return "process"


def child_environment(extra: Mapping[str, str] | None = None, *, path: str | None = None) -> dict[str, str]:
    """固定最小 non-secret env；不繼承 parent os.environ。"""
    result = {
        "PATH": path or os.environ.get("PATH", os.defpath),
        "HOME": str(Path.home()),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HIPPO_SELF_SESSION": "1",
    }
    for key, value in (extra or {}).items():
        key = str(key)
        allowed = {"PATH", "HOME", "LANG", "LC_ALL", "HIPPO_SELF_SESSION", "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "TERM"}
        # The output-limit variable contains the word TOKEN but is a fixed,
        # non-secret runtime budget.  Check the explicit allowlist first so the
        # generic credential-name guard cannot reject it accidentally.
        if key not in allowed:
            raise ProfileConfigError(f"environment variable is not in the minimal allowlist: {key}")
        if _CREDENTIAL_NAME_RE.search(key) and key not in {"CLAUDE_CODE_MAX_OUTPUT_TOKENS"}:
            raise ProfileConfigError(f"credential environment passthrough is forbidden: {key}")
        result[key] = str(value)
    return result


def effective_path(path: str | None = None) -> str:
    """Resolve the one PATH used by eligibility checks and child execution."""
    return str(path or child_environment().get("PATH", os.defpath))


class ExternalAgentRouter:
    """Deterministic tier/priority fallback with bounded attempts and circuit state."""

    response_schema = RESPONSE_SCHEMA_VERSION

    def __init__(
        self,
        profiles: Sequence[AgentProfile],
        *,
        task_class: str = "atomization",
        deadline_seconds: int = FIXED_SESSION_DEADLINE_SECONDS,
        max_attempts: int = FIXED_MAX_ATTEMPTS,
        max_agent_calls: int = FIXED_MAX_AGENT_CALLS,
        executor: Callable[[AgentProfile, str, int], tuple[str, str, int | None]] | None = None,
        execution_path: str | None = None,
        health: ProfileHealth | None = None,
    ) -> None:
        validate_profiles(profiles)
        self.profiles = tuple(sorted(profiles, key=lambda profile: (profile.tier, profile.priority, profile.id)))
        self.task_class = task_class
        self.deadline_seconds = int(deadline_seconds)
        self.max_attempts = int(max_attempts)
        self.max_agent_calls = int(max_agent_calls)
        self.execution_path = effective_path(execution_path)
        if self.deadline_seconds <= 0 or self.max_attempts <= 0 or self.max_agent_calls <= 0:
            raise ProfileConfigError("router budgets must be positive")
        self._circuit_open_until: dict[str, float] = {}
        # 開啟 circuit 的那次失敗（category／exit code），供之後的略過紀錄說明
        # 原因（issue #157：被 circuit 擋下的 profile 不得在 provenance 消失）。
        self._circuit_reason: dict[str, str] = {}
        self._health = health
        self._failures: list[AgentRunResult] = []
        self._last_error: AgentRunError | None = None
        self.last_result: AgentRunResult | None = None
        self.attempts: tuple[AgentRunResult, ...] = ()
        # Per-chunk producer record for the most recent run_session() call
        # (issue #86 / D3): chunk_provenance[i] is the AgentRunResult of the
        # profile that actually validated frozen_prompts[i], so a session
        # finished by more than one profile can never be reported as if a
        # single profile produced every chunk.
        self.chunk_provenance: tuple[AgentRunResult, ...] = ()
        self._executor = executor

    def cache_namespace(self) -> str:
        """Return a profile-set identity for cache separation.

        A prompt cache must not be replayed after a profile/model/effort/argv
        change.  The namespace contains only declarative non-secret contract
        fields; it never includes an executable path or prompt text.
        """
        payload = {
            "router_contract": ROUTER_CONTRACT_VERSION,
            "response_schema": RESPONSE_SCHEMA_VERSION,
            "task_class": self.task_class,
            "execution_path_hash": hashlib.sha256(
                self.execution_path.encode("utf-8")
            ).hexdigest(),
            "deadline_seconds": self.deadline_seconds,
            "max_attempts": self.max_attempts,
            "max_agent_calls": self.max_agent_calls,
            "profiles": [
                {
                    "id": profile.id,
                    "revision": profile.revision,
                    "tier": profile.tier,
                    "priority": profile.priority,
                    "model": profile.model,
                    "effort": profile.effort,
                    "max_session_chunks": profile.max_session_chunks,
                    "provider_context": profile.provider_context,
                    "command_fingerprint": profile.command_fingerprint(),
                    "fallback_on": profile.fallback_on,
                }
                for profile in self.profiles
            ],
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def _run_one(
        self,
        profile: AgentProfile,
        prompt: str,
        attempt_index: int,
        timeout: int,
    ) -> tuple[str, str, int | None]:
        if self._executor is not None:
            return self._executor(profile, prompt, attempt_index)
        from .atomizer.agent_exec import AgentExecClient

        client = AgentExecClient(
            list(profile.render_argv()),
            timeout=timeout,
            env={"PATH": self.execution_path},
            profile=profile,
        )
        return client.run_with_evidence(prompt)

    @staticmethod
    def _validate_response(
        profile: AgentProfile,
        raw: str,
        response_validator: ResponseValidator | None,
    ) -> None:
        if response_validator is None:
            return
        try:
            response_validator(raw)
        except Exception as exc:
            raise AgentRunError(
                "external agent response failed response-schema validation",
                category="invalid_output",
                profile_id=profile.id,
                stderr=sanitize_stderr(exc),
                output_bytes=len(raw.encode("utf-8", errors="replace")),
            ) from exc

    @staticmethod
    def _transition_category(profile: AgentProfile, error: AgentRunError) -> str:
        category = str(error.category or "process")
        if category in NON_FALLBACK_CATEGORIES:
            return category
        if category not in ALLOWED_FALLBACK_CATEGORIES:
            return "policy"
        if category not in profile.fallback_on:
            return "policy"
        return category

    @staticmethod
    def _skip_record(
        profile: AgentProfile, attempt_index: int, reason: str
    ) -> AgentRunResult:
        """Provenance-only record for a profile the router did not execute."""
        return AgentRunResult(
            profile.id,
            profile.revision,
            profile.tier,
            attempt_index,
            profile.model,
            profile.effort,
            None,
            "unavailable",
            profile.command_fingerprint(),
            0.0,
            "ineligible",
            sanitize_stderr(reason),
            None,
            None,
            profile.priority,
            RESPONSE_SCHEMA_VERSION,
        )

    def _circuit_skip_reason(self, profile: AgentProfile) -> str:
        return f"circuit_open after {self._circuit_reason.get(profile.id, 'an earlier failure')}"

    def _health_block(self, profile: AgentProfile) -> str | None:
        if self._health is None:
            return None
        try:
            reason = self._health.blocked_reason(profile, self.task_class)
        except Exception:  # noqa: BLE001 - advisory state must never break routing
            return None
        return str(reason) if reason else None

    def _health_record(self, profile: AgentProfile, result: AgentRunResult) -> None:
        if self._health is None:
            return
        try:
            self._health.record_outcome(profile, result, self.task_class)
        except Exception:  # noqa: BLE001 - advisory state must never break routing
            return

    def _record_skipped_profiles(
        self,
        attempts: list[AgentRunResult],
        remaining: Sequence[AgentProfile],
        reason: str,
    ) -> None:
        """Append provenance-only records for profiles the chain budget kept
        the router from ever reaching (issue #106).

        Each remaining enabled, task-class-matching profile gets one
        ``failure_category="ineligible"`` record in the existing ineligible
        style: zero elapsed time, no agent call consumed, ``reason`` as the
        sanitized stderr. A profile whose circuit breaker is currently open,
        or which the persistent health state holds in backoff, would not have
        been executed even with budget to spare, so it is recorded with that
        reason instead of the budget reason -- never as budget-skipped
        (issue #157 replaced the former silent omission, which let such a
        profile vanish from provenance). These records are appended
        only after the loop has already decided to break: they never affect
        dispatch order, deadline/call-budget arithmetic, fallback semantics,
        or which attempt the exhausted raise reports. Because they land after
        the loop's own bookkeeping, ``len(attempts)`` may exceed
        ``max_attempts`` (serialization is bounded downstream by
        ``_MAX_PROVENANCE_ATTEMPTS``).
        """
        now = time.monotonic()
        for profile in remaining:
            if not (profile.enabled and self.task_class in profile.task_classes):
                continue
            if self._circuit_open_until.get(profile.id, 0.0) > now:
                skip_reason = self._circuit_skip_reason(profile)
            else:
                skip_reason = self._health_block(profile) or reason
            attempts.append(self._skip_record(profile, len(attempts) + 1, skip_reason))

    _LAST_FROM_ATTEMPTS: ClassVar[object] = object()

    def _raise_exhausted(
        self,
        attempts: list[AgentRunResult],
        last: AgentRunResult | None | object = _LAST_FROM_ATTEMPTS,
    ) -> None:
        """Raise the exhausted-chain error for ``attempts``.

        ``last`` is the terminal *real* attempt the raise reports
        (category / profile_id / exit_code / stderr). It defaults to
        ``attempts[-1]`` for the pre-#106 call shape, but ``run_session``
        passes it explicitly: once deadline/budget skip records are appended
        (issue #106) the tail of ``attempts`` can be a synthetic skip record,
        and park behavior must keep reporting the last attempt that actually
        ran -- provenance grows, the raised error does not change.
        """
        self.attempts = tuple(attempts)
        if last is self._LAST_FROM_ATTEMPTS:
            last = attempts[-1] if attempts else None
        assert last is None or isinstance(last, AgentRunResult)
        category = last.failure_category if last else "ineligible"
        detail = "external agent fallback exhausted"
        if last is not None:
            detail += f" ({category or 'process'}"
            if last.exit_code is not None:
                detail += f", exit {last.exit_code}"
            detail += ")"
            evidence: list[str] = []
            for attempt in attempts:
                parts = [attempt.profile_id]
                if attempt.exit_code is not None:
                    parts.append(f"exit {attempt.exit_code}")
                if attempt.stderr:
                    parts.append(attempt.stderr)
                if len(parts) > 1:
                    evidence.append(" ".join(parts))
            if evidence:
                detail += ": " + " | ".join(evidence)[:500]
        raise AgentRunError(
            detail,
            category=category or "process",
            profile_id=last.profile_id if last else None,
            exit_code=last.exit_code if last else None,
            stderr=last.stderr if last else "",
        )

    def run(
        self,
        prompt: str,
        *,
        response_validator: ResponseValidator | None = None,
    ) -> str:
        return self.run_session((prompt,), response_validator=response_validator)[0]

    def run_session(
        self,
        prompts: Sequence[str],
        *,
        context_prompts: Sequence[str] | None = None,
        response_validator: ResponseValidator | None = None,
        on_chunk_validated: Callable[[int, str, AgentRunResult], None] | None = None,
    ) -> tuple[str, ...]:
        """Run a frozen prompt session, retaining a validated prefix across profiles.

        Every prompt is still validated individually via ``_validate_response``
        and the prompt sequence itself stays frozen.  When a profile fails
        partway through the session the chunks it already validated are kept;
        the next eligible profile resumes from the first chunk that has no
        validated output instead of repeating validated work (issue #86 / D3).
        ``self.chunk_provenance`` records, per chunk, the profile that actually
        produced it so a session finished by more than one profile is never
        reported as the product of a single profile. The deadline and
        agent-call budget remain one session-wide resource shared by every
        profile that is tried; retention never resets or extends them.

        ``on_chunk_validated``, when given, fires synchronously the instant a
        chunk passes ``_validate_response`` -- once per chunk index, in order,
        before the rest of the session is attempted. This lets a caller (e.g.
        ``CachingAgentClient``) persist a validated chunk immediately instead
        of waiting for the whole session to succeed, so a later exhaustion on
        a subsequent chunk cannot erase already-validated work.

        ``context_prompts`` is an optional variant of the same session whose
        prompts also carry the other batches as reference. Each profile gets
        the variant its declared ``provider_context`` can hold, so a small
        fallback model still receives the bounded prompt.
        """
        frozen_prompts = tuple(str(prompt) for prompt in prompts)
        if not frozen_prompts:
            return ()
        total_chunks = len(frozen_prompts)
        frozen_context = tuple(context_prompts) if context_prompts is not None else frozen_prompts
        if len(frozen_context) != total_chunks:
            raise ValueError("context_prompts must match the frozen prompt session")
        session_deadline = session_deadline_seconds(total_chunks)
        # The call budget scales with chunk count the same way the time
        # budget does (issue #89), but only when this router was constructed
        # with the unmodified default: ``self.max_agent_calls ==
        # FIXED_MAX_AGENT_CALLS`` means the caller accepted the system
        # default, which is free to grow with chunk_count up to
        # FIXED_MAX_AGENT_CALLS_CAP. A caller that explicitly configured a
        # *different* value (e.g. an operator-restricted deployment cap, or a
        # test simulating a small shared budget) gets that value honoured
        # literally as a hard session-wide ceiling -- unlike
        # ``session_deadline_seconds``, which unconditionally overrides
        # ``self.deadline_seconds``, an explicit call-budget override is not a
        # silently-ignored knob: it still bounds every call the session makes,
        # it just does not additionally scale.
        #
        # This equality check cannot distinguish "the caller passed nothing
        # and got the default" from "the caller explicitly passed exactly
        # FIXED_MAX_AGENT_CALLS (6)" -- both look identical here, and that is
        # deliberate, not an oversight. A sentinel default that could tell
        # them apart would break production: the canonical runtime
        # (``atomizer/config.py``) *always* passes ``max_agent_calls=`` (its
        # own default already equals ``FIXED_MAX_AGENT_CALLS``), and shipped
        # config templates spell it out explicitly too
        # (``external_agents.max_agent_calls: 6`` in ``atomizer.yaml``). If
        # equality to the default opted a session out of scaling, the fix
        # this router exists to provide would never fire for any real
        # deployment. So: explicitly configuring 6 is equivalent to accepting
        # the default and *will* scale up with chunk_count; an operator who
        # wants a hard, non-scaling ceiling below the default must configure
        # a value of 5 or less.
        session_call_budget = (
            effective_max_agent_calls(total_chunks)
            if self.max_agent_calls == FIXED_MAX_AGENT_CALLS
            else self.max_agent_calls
        )
        self.last_result = None
        self.attempts = ()
        self.chunk_provenance = ()
        self._last_error = None
        started = time.monotonic()
        attempts: list[AgentRunResult] = []
        # The terminal *real* attempt record -- the one `_raise_exhausted`
        # must report. Tracked separately from `attempts[-1]` because the
        # issue-#106 skip records appended right before a break would
        # otherwise become the tail and silently rewrite the raised
        # category/profile/stderr (and therefore park behavior).
        terminal: AgentRunResult | None = None
        calls = 0
        # Circuit-open / backoff skip records (issue #157) are provenance-only:
        # they must not consume the attempt budget, or a healthy profile later
        # in the chain could be crowded out by profiles that were never run.
        provenance_only = 0
        validated: dict[int, str] = {}
        chunk_results: dict[int, AgentRunResult] = {}
        for profile_idx, profile in enumerate(self.profiles):
            if (
                len(attempts) - provenance_only >= self.max_attempts
                or calls >= session_call_budget
            ):
                break
            if time.monotonic() - started >= session_deadline:
                self._record_skipped_profiles(
                    attempts, self.profiles[profile_idx:], "session_deadline"
                )
                break
            if self._circuit_open_until.get(profile.id, 0.0) > time.monotonic():
                # Issue #157: an open circuit used to be a silent ``continue``.
                # When every profile was circuit-open the session parked as
                # backend_unavailable with zero attempts and no reason at all.
                # Record why the profile was skipped (no call consumed); the
                # record never becomes the terminal attempt of a real failure.
                if profile.enabled and self.task_class in profile.task_classes:
                    attempts.append(
                        self._skip_record(
                            profile, len(attempts) + 1, self._circuit_skip_reason(profile)
                        )
                    )
                    provenance_only += 1
                continue
            eligible, reason = profile.eligible(
                task_class=self.task_class,
                path=self.execution_path,
                chunk_count=total_chunks,
            )
            if not eligible:
                # Disabled or task-mismatched profiles are declaratively absent
                # from this route.  An enabled task profile that cannot execute
                # is a real fallback transition and must remain in provenance,
                # while still consuming zero agent calls.
                if profile.enabled and self.task_class in profile.task_classes:
                    ineligible_result = self._skip_record(profile, len(attempts) + 1, reason)
                    attempts.append(ineligible_result)
                    terminal = ineligible_result
                continue
            backoff_reason = self._health_block(profile)
            if backoff_reason is not None:
                # Issue #157: a profile the persistent health state holds in
                # backoff (deterministic invocation/credential failure seen in
                # an earlier session) is not tried again until the backoff
                # expires; the skip is recorded with its reason, zero cost.
                attempts.append(self._skip_record(profile, len(attempts) + 1, backoff_reason))
                provenance_only += 1
                continue
            attempt_index = len(attempts) + 1
            attempt_started = time.monotonic()
            outputs_this_attempt: list[str] = []
            profile_prompts = (
                frozen_context
                if profile.provider_context >= SESSION_CONTEXT_MIN_PROVIDER
                else frozen_prompts
            )
            # Resume from the first chunk with no validated output rather than
            # restarting the whole frozen sequence.
            resume_from = next(index for index in range(total_chunks) if index not in validated)
            try:
                for index in range(resume_from, total_chunks):
                    prompt = profile_prompts[index]
                    chunk_started = time.monotonic()
                    remaining_seconds = session_deadline - (chunk_started - started)
                    if remaining_seconds <= 0:
                        raise AgentRunError(
                            "external agent session deadline exhausted",
                            category="budget",
                            profile_id=profile.id,
                        )
                    if calls >= session_call_budget:
                        raise AgentRunError(
                            "external agent session call budget exhausted",
                            category="budget",
                            profile_id=profile.id,
                        )
                    calls += 1
                    raw, stderr, exit_code = self._run_one(
                        profile,
                        prompt,
                        calls,
                        min(profile.timeout, max(1, int(remaining_seconds))),
                    )
                    raw = str(raw)
                    if not raw.strip():
                        raise AgentRunError(
                            "external agent produced empty output",
                            category="empty_output",
                            profile_id=profile.id,
                            stderr=stderr,
                            exit_code=exit_code,
                            output_bytes=len(raw.encode("utf-8", errors="replace")),
                        )
                    self._validate_response(profile, raw, response_validator)
                    validated[index] = raw
                    outputs_this_attempt.append(raw)
                    chunk_results[index] = AgentRunResult(
                        profile.id,
                        profile.revision,
                        profile.tier,
                        attempt_index,
                        profile.model,
                        profile.effort,
                        None,
                        "unverified",
                        profile.command_fingerprint(),
                        time.monotonic() - chunk_started,
                        None,
                        "",
                        0,
                        None if attempt_index == 1 else "degraded-success",
                        profile.priority,
                        RESPONSE_SCHEMA_VERSION,
                        output_bytes=len(raw.encode("utf-8", errors="replace")),
                    )
                    # Land per-chunk provenance the moment it validates, not
                    # only once the whole session completes.
                    self.chunk_provenance = tuple(chunk_results.values())
                    if on_chunk_validated is not None:
                        on_chunk_validated(index, raw, chunk_results[index])
                result = AgentRunResult(
                    profile.id,
                    profile.revision,
                    profile.tier,
                    attempt_index,
                    profile.model,
                    profile.effort,
                    None,
                    "unverified",
                    profile.command_fingerprint(),
                    time.monotonic() - attempt_started,
                    None,
                    "",
                    0,
                    None if not attempts else "degraded-success",
                    profile.priority,
                    RESPONSE_SCHEMA_VERSION,
                    output_bytes=sum(
                        len(output.encode("utf-8", errors="replace"))
                        for output in outputs_this_attempt
                    ),
                )
                attempts.append(result)
                self._health_record(profile, result)
                self.last_result = result
                self.attempts = tuple(attempts)
                self.chunk_provenance = tuple(chunk_results[index] for index in range(total_chunks))
                return tuple(validated[index] for index in range(total_chunks))
            except Exception as caught:
                if not isinstance(caught, AgentRunError):
                    caught = AgentRunError(
                        str(caught),
                        category=str(getattr(caught, "category", "process")),
                        profile_id=profile.id,
                        exit_code=getattr(caught, "exit_code", None),
                        stderr=getattr(caught, "stderr", ""),
                        output_bytes=int(getattr(caught, "output_bytes", 0) or 0),
                    )
                category = self._transition_category(profile, caught)
                self._last_error = caught
                result = AgentRunResult(
                    profile.id,
                    profile.revision,
                    profile.tier,
                    attempt_index,
                    profile.model,
                    profile.effort,
                    None,
                    "unavailable",
                    profile.command_fingerprint(),
                    time.monotonic() - attempt_started,
                    category,
                    sanitize_stderr(caught.stderr or caught),
                    caught.exit_code,
                    None,
                    profile.priority,
                    RESPONSE_SCHEMA_VERSION,
                    output_bytes=int(getattr(caught, "output_bytes", 0) or 0),
                )
                attempts.append(result)
                terminal = result
                self._health_record(profile, result)
                self._circuit_open_until[profile.id] = time.monotonic() + 60.0
                self._circuit_reason[profile.id] = category + (
                    f" (exit {caught.exit_code})" if caught.exit_code is not None else ""
                )
                if category not in ALLOWED_FALLBACK_CATEGORIES or category not in profile.fallback_on:
                    if category == "budget":
                        # The session-wide chain budget (deadline or call
                        # budget) ran out mid-attempt: the remaining profiles
                        # vanish for the same reason as a pre-attempt deadline
                        # break and get the same provenance-only skip records
                        # (issue #106). Other non-fallback categories end the
                        # chain as a deliberate per-profile decision and keep
                        # their pre-existing provenance shape.
                        self._record_skipped_profiles(
                            attempts, self.profiles[profile_idx + 1:], "session_budget"
                        )
                    break
        if terminal is None and attempts:
            # Every enabled profile was skipped (circuit-open / backoff) before
            # any real attempt: report the last skip record so the exhausted
            # error carries the per-profile reasons instead of a bare
            # "fallback exhausted". Category stays ``ineligible`` exactly as
            # the former ``last=None`` path reported it.
            terminal = attempts[-1]
        self._raise_exhausted(attempts, terminal)


__all__ = [
    "AgentProfile", "AgentRunError", "AgentRunResult", "ExternalAgentRouter",
    "ALLOWED_FALLBACK_CATEGORIES", "DISTILLER_SYSTEM_PROMPT", "FALLBACK_ON",
    "NON_FALLBACK_CATEGORIES", "ProfileHealth",
    "ProfileConfigError", "ROUTER_CONTRACT_VERSION", "RESPONSE_SCHEMA_VERSION",
    "ResponseValidator", "cache_identity", "child_environment", "classify_failure",
    "default_profiles", "effective_path", "fingerprint_argv",
    "profiles_from_config", "sanitize_stderr", "validate_profiles",
]
