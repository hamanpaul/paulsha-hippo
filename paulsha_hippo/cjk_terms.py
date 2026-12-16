# paulsha_hippo/cjk_terms.py
"""cjk-bigram-v1：中文相鄰雙字文件詞與查詢片語編譯器（#181 第 1 項，離線實驗用）。

不接入正式入口、不改索引。文件端把每個連續 CJK 段拆成相鄰雙字，每個雙字編為
`h` + 兩個字元的 4 位十六進位碼點（如「漢字」→ `h6f225b57`），段尾插入分隔詞，
使跨段不會形成片語。查詢端只取 CJK 段產生的片語；Latin 與其餘詞仍走原詞路徑。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .retrieval import _CJK_STOPWORDS, to_fts_query

REVISION = "cjk-bigram-v1"
# 文件端的段界分隔詞；查詢端永不產生，因此不會被任何片語命中。
SEPARATOR = "cjkbrk"
MAX_PHRASES = 64
MAX_CJK_CHARS = 256

_CJK_RUN = re.compile(r"[一-鿿]+")


class RawQuery(str):
    """有標記的實驗原始查詢；只能由 raw_query() 產生，compile_query 僅接受此型別。"""


def raw_query(text: str) -> RawQuery:
    """實驗入口把使用者原文包成 RawQuery 再進編譯器，禁止傳入已清洗或已編譯的 FTS 字串。"""
    return RawQuery(text or "")


@dataclass(frozen=True)
class CompiledQuery:
    original_match: str  # 原詞 MATCH，與 retrieval.to_fts_query 完全一致
    phrase_match: str  # 片語 MATCH；無片語或降級時為 ""
    revision: str
    fallback_reason: str | None  # None、"char_limit" 或 "phrase_limit"


def _bigram(a: str, b: str) -> str:
    return f"h{ord(a):04x}{ord(b):04x}"


def document_terms(text: str) -> list[str]:
    """回傳文件的有序衍生詞：每個 CJK 段的相鄰雙字（保留重複），段尾接分隔詞。"""
    terms: list[str] = []
    for run in _CJK_RUN.findall(text or ""):
        terms.extend(_bigram(run[i], run[i + 1]) for i in range(len(run) - 1))
        terms.append(SEPARATOR)
    return terms


def _run_phrases(run: str) -> list[str]:
    if len(run) <= 4:
        return ['"' + " ".join(_bigram(run[i], run[i + 1]) for i in range(len(run) - 1)) + '"']
    return [
        '"' + " ".join((_bigram(run[i], run[i + 1]), _bigram(run[i + 1], run[i + 2]))) + '"'
        for i in range(len(run) - 2)
    ]


def compile_query(raw: RawQuery) -> CompiledQuery:
    """把原始查詢編譯一次：原詞 MATCH 與 CJK 片語 MATCH。

    僅接受 raw_query() 標記的原文；預編譯 FTS 字串與 CompiledQuery 一律 TypeError，
    避免先清洗（如停用詞被剝除）後繞過 MAX_CJK_CHARS 計數。
    超過 MAX_CJK_CHARS 個原始中文字或 MAX_PHRASES 個不同片語時整題降級
    （phrase_match 為 ""，原因於 fallback_reason），不取前綴。
    """
    if not isinstance(raw, RawQuery):
        raise TypeError("compile_query 只接受 raw_query() 標記的原始查詢")
    original = to_fts_query(raw)
    runs = _CJK_RUN.findall(raw)
    if sum(len(run) for run in runs) > MAX_CJK_CHARS:
        return CompiledQuery(original, "", REVISION, "char_limit")
    phrases: dict[str, None] = {}
    for run in runs:
        # 單一中文字與停用詞段沿用原詞路徑，不產生片語。
        if len(run) < 2 or run in _CJK_STOPWORDS:
            continue
        for phrase in _run_phrases(run):
            phrases.setdefault(phrase, None)
            if len(phrases) > MAX_PHRASES:
                return CompiledQuery(original, "", REVISION, "phrase_limit")
    return CompiledQuery(original, " OR ".join(phrases), REVISION, None)
