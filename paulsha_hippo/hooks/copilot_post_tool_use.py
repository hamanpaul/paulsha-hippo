#!/usr/bin/env python3
"""GitHub Copilot CLI postToolUse(view) hook：記 read attribution（見 usage_read）。

實測 payload（2026-07-11 payload probe；官方 hooks reference 同形）：
  {"sessionId": ..., "cwd": ..., "toolName": "view",
   "toolArgs": "{\\"path\\": \\"...\\", \\"view_range\\": [1, 5]}", "toolResult": {...}}
`toolArgs` 是 JSON 字串。工具過濾在腳本內做，不依賴平台 matcher。
任何錯誤都不記事件，exit 0。
"""
from __future__ import annotations

import json
import sys

import _bootstrap  # sibling module; hooks dir is on sys.path[0]

_bootstrap.ensure_repo_on_path()

TOOL = "copilot-cli"


def main() -> int:
    from paulsha_hippo.hooks._wakeup_common import log_warn, memory_root, read_payload
    from paulsha_hippo.usage_read import record_file_read

    root = memory_root()
    payload = read_payload(root, TOOL)
    try:
        if payload.get("toolName") != "view":
            return 0
        tool_args = payload.get("toolArgs")
        if isinstance(tool_args, str):
            try:
                tool_args = json.loads(tool_args)
            except ValueError:
                return 0
        file_path = tool_args.get("path") if isinstance(tool_args, dict) else None
        session_id = str(payload.get("session_id") or payload.get("sessionId") or "unknown")
        record_file_read(root, TOOL, session_id, file_path)
    except Exception as exc:
        log_warn(root, TOOL, f"post_tool_use failed: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
