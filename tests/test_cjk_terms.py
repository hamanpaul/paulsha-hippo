# tests/test_cjk_terms.py
"""#181 第 1 項：cjk-bigram-v1 離線 golden 與查詢編譯器（合成資料、記憶體內 FTS5）。"""
import sqlite3

import pytest

from paulsha_hippo import cjk_terms
from paulsha_hippo.cjk_terms import REVISION, SEPARATOR, compile_query, document_terms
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

# A golden：舊路徑 to_fts_query → 原文字 FTS5 表（unicode61），逐題凍結的 MATCH 與有序 ID。
GOLDEN_A = [
    ("序列埠", '"序列埠"', []),
    ("更新失敗", '"更新失敗"', []),
    ("UART", '"UART"', [1, 2]),
    ("咖啡", '"咖啡"', []),
    ("USB埠", '"USB" OR "埠"', []),
    ("release_notes", '"release_notes"', [4]),
    ("v2.3", '"v2"', [4]),
    ("的是", '"的是"', [5, 6]),
    ("我的是", '"我的是"', [5]),
    ("序列 埠", '"序列" OR "埠"', [2]),
]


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


@pytest.mark.parametrize("raw,expected_match,expected_ids", GOLDEN_A)
def test_a_golden_match_and_order_frozen(raw, expected_match, expected_ids):
    conn = _orig_table()
    assert to_fts_query(raw) == expected_match
    assert _ids(conn, "docs", to_fts_query(raw)) == expected_ids


# ---------- A′：只調整呼叫位置，逐入口重播需相符 ----------

@pytest.mark.parametrize("raw,expected_match,expected_ids", GOLDEN_A)
def test_a_prime_replays_a_golden(raw, expected_match, expected_ids):
    conn = _orig_table()
    compiled = compile_query(raw)
    assert compiled.original_match == expected_match
    assert _ids(conn, "docs", compiled.original_match) == expected_ids


def test_query_is_compiled_once_per_raw_input(monkeypatch):
    calls = []
    real = cjk_terms.to_fts_query

    def counting(raw):
        calls.append(raw)
        return real(raw)

    monkeypatch.setattr(cjk_terms, "to_fts_query", counting)
    compile_query("序列埠 UART")
    assert calls == ["序列埠 UART"]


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


# ---------- 查詢編譯矩陣（R2） ----------

PHRASE_MATRIX = [
    # 固定 R1 例句：13 字單段 → 11 個相鄰三字窗
    ("韌體更新失敗時先檢查序列埠 UART", _expected_match("韌體更新失敗時先檢查序列埠"), None),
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
    compiled = compile_query(raw)
    assert compiled.phrase_match == phrase
    assert compiled.fallback_reason == reason
    assert compiled.revision == REVISION
    assert compiled.original_match == to_fts_query(raw)


def test_fallback_keeps_original_match_and_never_truncates():
    raw = "".join(chr(0x4E00 + i) for i in range(67))
    compiled = compile_query(raw)
    assert compiled.phrase_match == ""
    assert compiled.original_match == to_fts_query(raw)


# ---------- B：衍生表命中（正例、分隔、控制組） ----------

def test_b_hits_both_chinese_positives_without_cross_run_false_hit():
    orig, derived = _orig_table(), _derived_table()
    for q in ("序列埠", "更新失敗"):
        assert 1 in _ids(derived, "docs_cjk", compile_query(q).phrase_match)
    # 「序列 UART 列埠」被分隔詞切開，不得誤中「序列埠」
    assert 2 not in _ids(derived, "docs_cjk", compile_query("序列埠").phrase_match)
    assert 2 not in _ids(orig, "docs", compile_query("序列埠").original_match)


def test_b_decoy_does_not_match_whole_question():
    derived = _derived_table()
    # 文件 6 含「的是」，但不含「我的是」相鄰結構，不得以泛用雙字命中
    assert _ids(derived, "docs_cjk", compile_query("我的是").phrase_match) == [5]


@pytest.mark.parametrize("raw", ["咖啡", "release_notes", "UART", "v2.3", "USB埠"])
def test_control_group_not_regressed_by_b(raw):
    orig, derived = _orig_table(), _derived_table()
    a = _ids(orig, "docs", to_fts_query(raw))
    compiled = compile_query(raw)
    b_extra = _ids(derived, "docs_cjk", compiled.phrase_match)
    assert set(a) <= set(_ids(orig, "docs", compiled.original_match)) | set(b_extra)
    if raw == "咖啡":
        assert a == [] and b_extra == []
