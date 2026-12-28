"""fm_cache 略過 distiller 區塊時，結果必須與完整解析相同；毀損的內容不得被略過。"""

import pytest

from paulsha_hippo.moc import fm_cache

HEAD = "---\nslice_id: sl-1\ntitle: t\n"
TAIL = "aliases:\n  - 甲\nchecksum: x\n---\nbody\n"
DISTILLER = (
    "distiller:\n  profile_id: claude\n  tier: 1\n  observed_model: null\n  stderr: \"\"\n"
    "  attempts:\n    -\n      attempt_index: 1\n      stderr: agent timed out after 9s\n"
    "    -\n      attempt_index: 2\n      elapsed_seconds: 1.5\n  exit_code: 0\n"
)


@pytest.fixture
def parsed(monkeypatch):
    seen = []
    real = fm_cache.frontmatter_io.load_yaml
    monkeypatch.setattr(fm_cache.frontmatter_io, "load_yaml", lambda block: seen.append(block) or real(block))
    return seen


@pytest.mark.parametrize("text", [HEAD + DISTILLER + TAIL, HEAD + TAIL.replace("---\n", DISTILLER + "---\n", 1)])
def test_generated_distiller_block_is_skipped_without_changing_the_result(parsed, text):
    result = fm_cache._project(text)
    assert "distiller" not in parsed[-1]
    assert result == fm_cache._project(HEAD + TAIL)
    assert result["aliases"] == ["甲"]


@pytest.mark.parametrize("line", [
    "  stderr: a: b", "  stderr: [", "  stderr: \"a\\qb\"", "  when: 2026-99-99", "  x: &a 1", "  x: *a", "  x: a # b",
    "\tx: 1", "   x: 1",
    '  stderr: "bad\x00value"', '  stderr: "bad\x7fvalue"', '  stderr: "bad\x9bvalue"', '  stderr: "bad\ufffevalue"',
])
def test_unexpected_distiller_content_is_still_fully_parsed(parsed, line):
    text = HEAD + DISTILLER + line + "\n" + TAIL
    try:
        fm_cache._project(text)
    except Exception:  # get() 會把它當成非正規檔案，交回各呼叫端的 parser
        pass
    assert line in parsed[-1]


def test_block_written_by_the_real_dumper_is_skipped(parsed):
    # render() 寫出的單行 JSON 會在同一輪由 linker 經 frontmatter_io.dump 改寫成這個格式
    fm = {
        "slice_id": "sl-1", "title": "t",
        "distiller": {
            "profile_id": "claude", "tier": 1, "observed_model": None, "stderr": "",
            "attempts": [{"attempt_index": 1, "elapsed_seconds": 1.5, "stderr": "agent timed out after 9s"}],
            "chunk_provenance": [{"chunk_index": 0, "profile_id": "claude"}],
        },
        "aliases": ["甲"],
    }
    result = fm_cache._project(fm_cache.frontmatter_io.dump(fm, "body\n"))
    assert "distiller" not in parsed[-1]
    assert result["aliases"] == ["甲"]
