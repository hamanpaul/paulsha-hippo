#!/usr/bin/env python3
"""Claude Code UserPromptSubmit hook: inject task-relevant memory shortlist.

Reads stdin JSON (UserPromptSubmit payload), resolves project from cwd, searches
the prompt against the project's bm25 index, and emits a top-k shortlist (title ·
summary · absolute path) as additionalContext. Any error -> empty context, exit 0.
"""
from __future__ import annotations

import json
import sys

import _bootstrap  # sibling module; hooks dir is on sys.path[0]

_bootstrap.ensure_repo_on_path()

TOOL = "claude-code"


def main() -> int:
    from paulsha_hippo.hooks._shortlist_common import (
        build_shortlist_and_record, bounded_delivery_capable, delivery_suppressed,
        emit_shortlist, envelope_encoder_for_tool,
    )
    from paulsha_hippo.hooks._wakeup_common import log_warn, memory_root, read_payload
    from paulsha_hippo.runtime_flags import load_flags

    root = memory_root()
    payload = read_payload(root, TOOL)
    session_id = str(payload.get("session_id") or "unknown")
    # Same-version wrapper suppression precedes the flag split: an unresolved attempt
    # cannot fall through to the legacy injector when an operator closes the flag.
    try:
      if session_id != "unknown" and delivery_suppressed(root, TOOL, session_id):
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": ""}}))
        return 0
      flags = load_flags()
    except Exception as exc:
        log_warn(root, TOOL, f"delivery state unavailable; suppressing hook: {exc}")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ""}}))
        return 0
    if flags.bounded_delivery:
        if not bounded_delivery_capable():
            log_warn(root, TOOL, "bounded delivery disabled: host capability declaration missing")
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit", "additionalContext": ""}}))
            return 0
        try:
            result = emit_shortlist(root, TOOL, session_id, payload.get("cwd"),
                                    str(payload.get("prompt") or ""),
                                    encode=envelope_encoder_for_tool(TOOL), fd=1)
        except Exception as exc:
            log_warn(root, TOOL, f"bounded delivery failed closed: {exc}")
            return 0
        if result.reason:
            log_warn(root, TOOL, f"bounded delivery unavailable: {result.reason}")
        if result.status in ("emitted", "unknown"):
            return 0  # emit_shortlist owns fd 1; never print a second envelope.
        if result.status == "not_emitted":
            return 0
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": ""}}))
        return 0
    context = ""
    try:
        cwd = payload.get("cwd")
        prompt = str(payload.get("prompt") or "")
        context = build_shortlist_and_record(root, TOOL, session_id, cwd, prompt)
    except Exception as exc:
        log_warn(root, TOOL, f"user_prompt_submit failed: {exc}")
        context = ""

    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit", "additionalContext": context}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
