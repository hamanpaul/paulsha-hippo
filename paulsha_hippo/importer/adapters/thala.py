"""Thala 結案經驗的 adapter。payload 由 ``task_experience.submit`` 產生，欄位已是 session 的形狀。"""

from __future__ import annotations

from pathlib import Path

from .base import AdapterResult, build_session, read_payload, string_or_empty, string_or_none


def extract(queue_path: str | Path) -> AdapterResult:
    payload = read_payload(queue_path)
    return build_session(
        payload=payload,
        queue_path=queue_path,
        tool="thala",
        session_id=string_or_empty(payload.get("session_id")),
        default_capture_scope="session_end",
        ended_at=string_or_none(payload.get("ended_at")),
    )
