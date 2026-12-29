"""Fail-closed field sanitizer for importer-derived artifacts."""

from __future__ import annotations

from functools import partial
from typing import Callable

from paulsha_hippo import paths
from paulsha_hippo.policy import EffectivePolicy, load_policy, redact_lines

from .adapters.base import NormalizedSession


class SanitizationError(RuntimeError):
    """No derived artifact may be created when sanitization cannot complete."""


def _effective_policy() -> EffectivePolicy:
    """與 `check_boundary` 相同的有效 policy（含使用者 override）。

    每個 session 載入一次、不跨 session 快取：長時間執行的行程會吃到最新的 override。
    錯誤訊息只留例外類別與檔案路徑，YAML 錯誤原文可能帶出規則內容。
    """
    try:
        return load_policy()
    except Exception as exc:  # noqa: BLE001 - fail-closed boundary
        raise SanitizationError(
            f"policy unavailable ({type(exc).__name__}); derived artifact withheld; "
            f"check {paths.config_path('policy.override.yaml')}"
        ) from exc


def _sanitize_text(value: str, *, policy: EffectivePolicy, session_ref: str) -> str:
    try:
        return redact_lines(
            value,
            policy=policy,
            session_ref=session_ref,
            boundary="raw_to_distilled",
        ).text
    except Exception as exc:  # noqa: BLE001 - fail-closed boundary
        raise SanitizationError("field sanitizer unavailable; derived artifact withheld") from exc


def text_sanitizer(session: NormalizedSession) -> Callable[[str], str]:
    """載入一次有效 policy，回傳此 session 專用的文字淨化函式。"""
    session_ref = f"{session.get('tool', '')}:{session.get('session_id', '')}"
    return partial(_sanitize_text, policy=_effective_policy(), session_ref=session_ref)


def sanitize_session(
    session: NormalizedSession, sanitize: Callable[[str], str] | None = None
) -> NormalizedSession:
    """Return a sanitized copy while leaving the byte-preserved raw payload untouched."""
    sanitize = sanitize or text_sanitizer(session)
    sanitized: NormalizedSession = dict(session)
    for key in ("assistant_summary", "session_title", "cwd", "repo", "commit", "git_branch"):
        value = sanitized.get(key)
        if isinstance(value, str):
            sanitized[key] = sanitize(value)  # type: ignore[literal-required]
    for key in ("user_prompts", "assistant_messages", "touched_files", "referenced_artifacts"):
        values = sanitized.get(key)
        if isinstance(values, list):
            sanitized[key] = [  # type: ignore[literal-required]
                sanitize(str(value)) for value in values
            ]
    messages = sanitized.get("assistant_messages") or []
    sanitized["assistant_summary"] = messages[-1] if messages else ""
    return sanitized
