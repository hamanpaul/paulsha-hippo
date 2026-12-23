"""codex 注入的 AGENTS.md／environment_context 不得進入蒸餾。"""

import json

import pytest

from paulsha_hippo.atomizer import splitter
from paulsha_hippo.atomizer.config import load_config
from paulsha_hippo.lib.session_readers import read_codex_rollout, strip_injected_context

AGENTS = "# AGENTS.md instructions for /repo/x\n\n<INSTRUCTIONS>\n# 專案說明\n\n## 分支政策\n- 不得直推 main\n</INSTRUCTIONS>"
ENV = "<environment_context>\n  <cwd>/repo/x</cwd>\n</environment_context>"


def _rollout(tmp_path, *messages):
    path = tmp_path / "rollout.jsonl"
    path.write_text("\n".join(
        json.dumps({"type": "response_item", "payload": {
            "type": "message", "role": role,
            "content": [{"type": "input_text", "text": text} for text in texts]}})
        for role, texts in messages), encoding="utf-8")
    return path


def test_rollout_reader_drops_injected_messages_and_keeps_user_text(tmp_path):
    out = read_codex_rollout(_rollout(
        tmp_path, ("user", [AGENTS, ENV]), ("user", ["修掉登入錯誤"]), ("assistant", ["已修正"])))
    assert out["user_prompts"] == ["修掉登入錯誤"]
    assert out["assistant_messages"] == ["已修正"]


def test_splitter_strips_injected_context_from_already_captured_sessions():
    body = f"# Session s\n\n## Summary\n已修正\n\n## Prompts\n1. {AGENTS}\n2. {ENV}\n3. 修掉登入錯誤\n"
    text = "\n".join(splitter.split(body, load_config(override_path=None)[0]))
    assert "分支政策" not in text and "environment_context" not in text
    assert "已修正" in text and "修掉登入錯誤" in text


@pytest.mark.parametrize("text", [
    "AGENTS.md instructions 要怎麼寫？",
    "# AGENTS.md instructions for /repo\n\n<INSTRUCTIONS>\n被截斷，沒有結尾",
    "請解釋 `<environment_context>` 是什麼",
    "# AGENTS.md\n\n這份是我自己寫的筆記",
])
def test_lookalikes_are_untouched(text):
    assert strip_injected_context(text) == text


def test_text_after_the_block_is_kept():
    assert strip_injected_context(f"{AGENTS}\n接著請修這個 bug") == "接著請修這個 bug"


def test_unclosed_block_does_not_swallow_following_prompts():
    unclosed = AGENTS.removesuffix("\n</INSTRUCTIONS>")
    text = f"1. {unclosed}\n2. {ENV}\n3. 結尾標記長這樣：\n</INSTRUCTIONS>\n請說明\n"
    out = strip_injected_context(text)
    assert "分支政策" in out and "請說明" in out and "結尾標記長這樣" in out
    env = f"1. <environment_context>\n  <cwd>/x</cwd>\n2. 請看：\n</environment_context>\n"
    assert strip_injected_context(env) == env


def test_numbered_lists_inside_instructions_do_not_end_the_block():
    block = AGENTS.replace("- 不得直推 main", "1. 先開分支\n2. 再開 PR")
    assert strip_injected_context(f"1. {block}\n2. 修 bug") == "2. 修 bug"
