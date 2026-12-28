#!/usr/bin/env python3
"""Claude Code PostToolUse(Read) hook：記 read attribution（見 usage_read）。

任何錯誤都不記事件，exit 0。
"""
from __future__ import annotations

import sys

import _bootstrap  # sibling module; hooks dir is on sys.path[0]

_bootstrap.ensure_repo_on_path()

TOOL = "claude-code"


def main() -> int:
    from paulsha_hippo.hooks._wakeup_common import log_warn, memory_root, read_payload
    from paulsha_hippo.usage_read import record_file_read

    root = memory_root()
    payload = read_payload(root, TOOL)
    try:
        if payload.get("tool_name") != "Read":
            return 0
        file_path = (payload.get("tool_input") or {}).get("file_path")
        session_id = str(payload.get("session_id") or payload.get("sessionId") or "unknown")
        record_file_read(root, TOOL, session_id, file_path)
    except Exception as exc:
        log_warn(root, TOOL, f"post_tool_use failed: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
