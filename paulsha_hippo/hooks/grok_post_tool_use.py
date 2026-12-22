#!/usr/bin/env python3
"""Grok Build PostToolUse hook：只記 read attribution（見 usage_read），不印任何 stdout。

Grok 會讀 PostToolUse 的 stdout，並可能拿它取代模型看到的工具輸出，因此永不 print。
stdin 同時接受 camelCase 與 snake_case；tool_input 可以是物件或 JSON 字串。
路徑鍵依序看 target_file、file_path、path。任何錯誤都不記事件，exit 0。
"""
from __future__ import annotations

import json
import sys

import _bootstrap  # sibling module; hooks dir is on sys.path[0]

_bootstrap.ensure_repo_on_path()

TOOL = "grok"
_READ_TOOLS = {"read_file", "hashline_read"}
_PATH_KEYS = ("target_file", "file_path", "path")


def main() -> int:
    from paulsha_hippo.hooks._wakeup_common import log_warn, memory_root, read_payload
    from paulsha_hippo.usage_read import record_file_read

    root = memory_root()
    payload = read_payload(root, TOOL)
    try:
        if (payload.get("tool_name") or payload.get("toolName")) not in _READ_TOOLS:
            return 0
        tool_input = payload.get("tool_input")
        if tool_input is None:
            tool_input = payload.get("toolInput")
        if isinstance(tool_input, str):
            try:
                tool_input = json.loads(tool_input)
            except ValueError:
                return 0
        if not isinstance(tool_input, dict):
            return 0
        file_path = next((value for key in _PATH_KEYS
                          if isinstance(value := tool_input.get(key), str) and value.strip()), None)
        session_id = str(payload.get("session_id") or payload.get("sessionId") or "unknown")
        record_file_read(root, TOOL, session_id, file_path)
    except Exception as exc:
        log_warn(root, TOOL, f"post_tool_use failed: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
