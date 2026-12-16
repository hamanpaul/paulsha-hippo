# tests/test_cjk_terms.py
"""#181 第 1 項：cjk-bigram-v1 離線 golden 與查詢編譯器（合成資料、記憶體內 FTS5）。"""
import hashlib
import re
import sqlite3

import pytest

from paulsha_hippo import cjk_terms
from paulsha_hippo.cjk_terms import (
    REVISION,
    SEPARATOR,
    CompiledQuery,
    compile_query,
    document_terms,
    raw_query,
)
from paulsha_hippo.retrieval import to_fts_query


def _bg(a, b):
    return f"h{ord(a):04x}{ord(b):04x}"


def _phrase(seg):
    return '"' + " ".join(_bg(seg[i], seg[i + 1]) for i in range(len(seg) - 1)) + '"'


def _expected_phrases(run):
    if len(run) < 2:
        return []
    if len(run) <= 4:
        return [_phrase(run)]
    return [_phrase(run[i:i + 3]) for i in range(len(run) - 2)]


def _expected_match(*runs):
    return " OR ".join(dict.fromkeys(p for run in runs for p in _expected_phrases(run)))


# 合成語料：id -> 文字。R1 反例 1、序列埠正例、分隔詞反例、Latin 識別符、泛用誘餌。
DOCS = [
    (1, "韌體更新失敗時先檢查序列埠 UART"),
    (2, "序列 UART 列埠 分開的兩段"),
    (3, "USB埠 供電設定"),
    (4, "v2.3 韌體 release_notes /etc/fw/update.conf"),
    (5, "我的是 的是 記憶"),
    (6, "泛用誘餌 的是 我的 記憶 系統"),
]

# 六個舊入口的查詢清洗鏈（A），以原始碼位置為準：
#   hook / recall：_shortlist_common.build_shortlist_and_record 先 to_fts_query(prompt)，
#     再由 moc.search.search 內 to_fts_query(query) 清洗一次（recall 為 cli._recall 的同一管線）。
#   freeze：shortlist_eval.freeze_queries 先 to_fts_query(text)，再經 moc.search.search 清洗一次。
#   cli_search：moc.cli 直接呼叫 moc.search.search(raw)，只清洗一次。
#   provider：task_memory_provider 的 search_fn（預設 moc.search.search），只清洗一次。
#   h2：h2_offline.retrieve_as_of 以 to_fts_query(task.text) 清洗一次。
ENTRIES = ("hook", "recall", "freeze", "cli_search", "provider", "h2")


def _chain(entry, raw):
    if entry in ("hook", "recall", "freeze"):
        return to_fts_query(to_fts_query(raw))
    return to_fts_query(raw)


# A golden：每題凍結輸入摘要（sha256 前 16 碼）、生成的 MATCH 與有序 ID 摘要（逗號串接 sha256 前 16 碼）。
# 六個入口在此語料上 MATCH 相同（to_fts_query 冪等），以 _chain 逐入口重播。
GOLDEN_A = [
    ('序列埠', 'd37f10b28ecc4c8a', '"序列埠"', 'e3b0c44298fc1c14'),
    ('更新失敗', 'd501fb5da3a11b23', '"更新失敗"', 'e3b0c44298fc1c14'),
    ('UART', 'bc9f3bc3db23318f', '"UART"', '17f8af97ad4a7f76'),
    ('咖啡', '720ec669f15b87b1', '"咖啡"', 'e3b0c44298fc1c14'),
    ('USB埠', 'b589b95dd5f558ac', '"USB" OR "埠"', 'e3b0c44298fc1c14'),
    ('release_notes', 'fe5741e132c521ad', '"release_notes"', '4b227777d4dd1fc6'),
    ('/etc/fw/update.conf', 'd0c8f78724550570', '"etc" OR "fw" OR "update" OR "conf"', '4b227777d4dd1fc6'),
    ('v2.3', '5fb50206bfe939d4', '"v2"', '4b227777d4dd1fc6'),
    ('的是', '5e1dc2a8336288ed', '"的是"', 'e96f71a6079688ae'),
    ('我的是', 'f58e9e78499e76bd', '"我的是"', 'ef2d127de37b942b'),
    ('序列 埠', '86f8c68f53a82374', '"序列" OR "埠"', 'd4735e3a265e16ee'),
    ('怎麼 怎麼', '97d8126554ac11c1', '', 'e3b0c44298fc1c14'),
    ('cjkbrk', 'e52933230d49c18e', '"cjkbrk"', 'e3b0c44298fc1c14'),
    ('AND OR', '86e10eba5f51884b', '', 'e3b0c44298fc1c14'),
]

GOLDEN_IDS = {raw: (sha, match, digest) for raw, sha, match, digest in GOLDEN_A}


def _digest(ids):
    return hashlib.sha256(",".join(str(i) for i in ids).encode()).hexdigest()[:16]


def _orig_table(rows=DOCS):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE docs USING fts5(body, tokenize='unicode61')")
    conn.executemany("INSERT INTO docs(rowid, body) VALUES (?, ?)", rows)
    return conn


def _derived_table(rows=DOCS):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE docs_cjk USING fts5(body, tokenize='unicode61')")
    conn.executemany(
        "INSERT INTO docs_cjk(rowid, body) VALUES (?, ?)",
        [(rid, " ".join(document_terms(text))) for rid, text in rows],
    )
    return conn


def _ids(conn, table, match):
    if not match:
        return []
    sql = f"SELECT rowid FROM {table} WHERE {table} MATCH ? ORDER BY bm25({table}), rowid"
    return [r[0] for r in conn.execute(sql, [match])]


# ---------- R1：反例與基準（A） ----------

def test_r1_counterexample_reproduces_on_original_table():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE t USING fts5(body, tokenize='unicode61')")
    conn.execute("INSERT INTO t(rowid, body) VALUES (1, '韌體更新失敗時先檢查序列埠 UART')")
    assert _ids(conn, "t", to_fts_query("序列埠")) == []
    assert _ids(conn, "t", to_fts_query("更新失敗")) == []
    assert _ids(conn, "t", to_fts_query("UART")) == [1]
    assert _ids(conn, "t", to_fts_query("咖啡")) == []


GOLDEN_CASES = [(e, raw) for e in ENTRIES for raw, _, _, _ in GOLDEN_A]


@pytest.mark.parametrize("entry,raw", GOLDEN_CASES)
def test_a_golden_frozen_per_entry(entry, raw):
    sha, match, digest = GOLDEN_IDS[raw]
    assert hashlib.sha256(raw.encode()).hexdigest()[:16] == sha
    assert _chain(entry, raw) == match
    assert _digest(_ids(_orig_table(), "docs", _chain(entry, raw))) == digest


# ---------- A′：只調整呼叫位置，原文在搜尋邊界編譯一次，逐入口重播需相符 ----------

@pytest.mark.parametrize("entry,raw", GOLDEN_CASES)
def test_a_prime_replays_each_entry_order(entry, raw):
    conn = _orig_table()
    compiled = compile_query(raw_query(raw))
    assert compiled.original_match == _chain(entry, raw)
    assert _ids(conn, "docs", compiled.original_match) == _ids(conn, "docs", _chain(entry, raw))


def test_query_is_compiled_once_per_raw_input(monkeypatch):
    calls = []
    real = cjk_terms.to_fts_query

    def counting(raw):
        calls.append(raw)
        return real(raw)

    monkeypatch.setattr(cjk_terms, "to_fts_query", counting)
    compile_query(raw_query("序列埠 UART"))
    assert calls == ["序列埠 UART"]


# ---------- 邊界契約：只收 raw_query 標記的原文 ----------

@pytest.mark.parametrize("bad", [
    '"序列埠"',  # 預編譯 FTS 字串（to_fts_query 輸出）
    '"序列埠" OR "UART"',
    "序列埠",  # 未標記的純字串
])
def test_compile_query_rejects_untagged_or_precompiled_input(bad):
    with pytest.raises(TypeError):
        compile_query(bad)


def test_compile_query_rejects_compiled_object():
    compiled = compile_query(raw_query("序列埠"))
    assert isinstance(compiled, CompiledQuery)
    with pytest.raises(TypeError):
        compile_query(compiled)


def test_raw_counting_blocks_stopword_bypass():
    # 先清洗會剩 "序列埠"（停用詞被剝除）；原文 258 字必須在原文上計數並降級。
    raw = "怎麼 " * 130 + "序列埠"
    assert to_fts_query(raw) == '"序列埠"'
    compiled = compile_query(raw_query(raw))
    assert compiled.phrase_match == ""
    assert compiled.fallback_reason == "char_limit"


def test_empty_query_compiles_to_nothing():
    assert compile_query(raw_query("")) == CompiledQuery("", "", REVISION, None)


# ---------- 文件詞（B 的衍生表） ----------

def test_document_terms_ordered_with_repeats_and_separator():
    # 漢=U+6F22, 字=U+5B57, 字漢 = 5b57 6f22
    assert document_terms("漢字漢字") == ["h6f225b57", "h5b576f22", "h6f225b57", SEPARATOR]


def test_document_terms_cross_run_is_separated():
    terms = document_terms("序列 UART 列埠")
    assert terms == [_bg("序", "列"), SEPARATOR, _bg("列", "埠"), SEPARATOR]


def test_document_terms_ignores_latin_and_single_char_runs():
    assert document_terms("UART v2.3") == []
    assert document_terms("埠") == [SEPARATOR]


def test_document_terms_keeps_stopword_runs():
    # 文件端不做 stopword 刪除；查詢端才套用停用詞規則。
    assert document_terms("怎麼") == [_bg("怎", "麼"), SEPARATOR]
    assert document_terms("的是") == [_bg("的", "是"), SEPARATOR]


# ---------- 查詢編譯矩陣（R2） ----------

PHRASE_MATRIX = [
    # 固定 R1 例句：13 字單段 → 11 個相鄰三字窗
    ("韌體更新失敗時先檢查序列埠 UART", _expected_match("韌體更新失敗時先檢查序列埠"), None),
    # 4 字與 5 字切換：4 字為單一全段片語，5 字起改三字窗
    ("更新失敗", _expected_match("更新失敗"), None),
    ("更新失敗時", _expected_match("更新失敗時"), None),
    # USB埠：單一中文字只走原詞，不產生片語
    ("USB埠", "", None),
    # 重複詞：同一片語只計一次
    ("序列埠 序列埠", _expected_match("序列埠"), None),
    # 單字與原詞
    ("埠", "", None),
    # 長問句：全段去停用詞後仍以三字窗編譯
    ("請問韌體更新失敗時要先檢查序列埠的 UART 設定嗎",
     _expected_match("請問韌體更新失敗時要先檢查序列埠的", "設定嗎"), None),
    # 泛用誘餌：只取整段片語，不拆成泛用雙字 OR
    ("我的是", _expected_match("我的是"), None),
    # 分隔詞與符號：段與段之間不得成片語
    ("序列 埠", _expected_match("序列"), None),
    ("序列-埠", _expected_match("序列"), None),
    ("序列、埠", _expected_match("序列"), None),
    # 停用詞整段不編譯，原詞路徑也不產生
    ("怎麼", "", None),
    ("如何 怎麼", "", None),
    # Latin、版本、路徑與錯誤碼不進片語
    ("fw_update_v2 release_notes", "", None),
    # 上限：66 個不同片語（剛好 64 段窗）仍可編譯
    ("".join(chr(0x4E00 + i) for i in range(66)),
     _expected_match("".join(chr(0x4E00 + i) for i in range(66))), None),
    # 上限：67 個不同中文字 → 65 個片語 → 整題降級，不取前綴
    ("".join(chr(0x4E00 + i) for i in range(67)), "", "phrase_limit"),
    # 上限：256 字（重複字，片語數遠低於 64）仍可編譯
    ("序列" * 128, _expected_match("序列" * 128), None),
    # 上限：第 257 字 → 整題降級
    ("序列" * 128 + "埠", "", "char_limit"),
]


@pytest.mark.parametrize("raw,phrase,reason", PHRASE_MATRIX)
def test_cjk_phrase_matrix(raw, phrase, reason):
    compiled = compile_query(raw_query(raw))
    assert compiled.phrase_match == phrase
    assert compiled.fallback_reason == reason
    assert compiled.revision == REVISION
    assert compiled.original_match == to_fts_query(raw)


def test_fallback_keeps_original_match_and_never_truncates():
    raw = "".join(chr(0x4E00 + i) for i in range(67))
    compiled = compile_query(raw_query(raw))
    assert compiled.phrase_match == ""
    assert compiled.original_match == to_fts_query(raw)


# FTS5 保留語法與注入形式：只能經原詞路徑（綁定參數）或片語編譯輸出，不得影響 MATCH 結構。
RESERVED_RAWS = [
    "body:序列埠",
    '"序列埠"*',
    "序列埠 AND NOT 埠",
    "(序列埠) OR NEAR(序列埠 埠)",
    "序列埠 ^ * : - + \"",
    "序列埠); DROP TABLE docs; --",
]
PHRASE_SHAPE = re.compile(r'^(?:"h[0-9a-f]{8}(?: h[0-9a-f]{8})*"(?: OR "h[0-9a-f]{8}(?: h[0-9a-f]{8})*")*)?$')


@pytest.mark.parametrize("raw", RESERVED_RAWS)
def test_reserved_syntax_yields_only_compiled_phrases(raw):
    compiled = compile_query(raw_query(raw))
    assert PHRASE_SHAPE.match(compiled.phrase_match)
    assert compiled.phrase_match == _expected_match("序列埠")
    # 執行在 FTS5 上不得語法錯誤
    assert _ids(_derived_table(), "docs_cjk", compiled.phrase_match) == [1]
    assert isinstance(_ids(_orig_table(), "docs", compiled.original_match), list)


def test_empty_and_symbol_only_inputs_do_not_search():
    for raw in ("", "   ", "!!!", "/ - _"):
        compiled = compile_query(raw_query(raw))
        assert compiled.phrase_match == ""
        assert compiled.original_match == to_fts_query(raw)


def test_separator_never_produced_by_queries():
    # cjkbrk 是文件端分隔詞；查詢端的 Latin 原詞可以是 cjkbrk，但片語路徑不得產生它。
    compiled = compile_query(raw_query("cjkbrk"))
    assert compiled.phrase_match == ""
    assert SEPARATOR not in compiled.phrase_match
    assert _ids(_derived_table(), "docs_cjk", compiled.phrase_match) == []


# ---------- B：衍生表命中（正例、分隔、控制組） ----------

def test_b_hits_both_chinese_positives_without_cross_run_false_hit():
    orig, derived = _orig_table(), _derived_table()
    for q in ("序列埠", "更新失敗"):
        assert 1 in _ids(derived, "docs_cjk", compile_query(raw_query(q)).phrase_match)
    # 「序列 UART 列埠」被分隔詞切開，不得誤中「序列埠」
    assert 2 not in _ids(derived, "docs_cjk", compile_query(raw_query("序列埠")).phrase_match)
    assert 2 not in _ids(orig, "docs", compile_query(raw_query("序列埠")).original_match)


def test_b_decoy_does_not_match_whole_question():
    derived = _derived_table()
    # 文件 6 含「的是」，但不含「我的是」相鄰結構，不得以泛用雙字命中
    assert _ids(derived, "docs_cjk", compile_query(raw_query("我的是")).phrase_match) == [5]


NON_CJK_CONTROL = ["UART", "release_notes", "v2.3", "/etc/fw/update.conf", "fw_update_v2", "USB埠", "埠"]


@pytest.mark.parametrize("raw", NON_CJK_CONTROL)
def test_non_cjk_control_group_strictly_unchanged(raw):
    orig, derived = _orig_table(), _derived_table()
    compiled = compile_query(raw_query(raw))
    # 無 CJK 片語（單字或 Latin／識別符）→ 衍生路徑不產生任何命中，原詞排序逐位相同
    assert compiled.phrase_match == ""
    assert _ids(derived, "docs_cjk", compiled.phrase_match) == []
    assert _ids(orig, "docs", compiled.original_match) == _ids(orig, "docs", to_fts_query(raw))


def test_chinese_control_without_corpus_hit_stays_empty():
    orig, derived = _orig_table(), _derived_table()
    compiled = compile_query(raw_query("咖啡"))
    assert _ids(orig, "docs", compiled.original_match) == []
    assert _ids(derived, "docs_cjk", compiled.phrase_match) == []
