# tests/test_retrieval.py
import sqlite3
from paulsha_hippo.retrieval import to_fts_query, format_shortlist


def test_to_fts_query_neutralizes_fts5_specials():
    q = to_fts_query('fix the "bug" (AND* core)')
    # must not raise when used as a MATCH query against an fts5 table
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE t USING fts5(body)")
    conn.execute("INSERT INTO t VALUES ('fixing the bug in core')")
    rows = conn.execute("SELECT rowid FROM t WHERE t MATCH ?", [q]).fetchall()
    assert rows  # 'fix'/'bug'/'core' OR-match the row
    conn.close()


def test_to_fts_query_drops_short_latin_and_slashes():
    assert to_fts_query("/effort") == '"effort"'  # slash is not a token; 'effort' kept
    assert to_fts_query("a b c") == ""           # all 1-char latin dropped
    assert to_fts_query("") == ""


def test_to_fts_query_keeps_cjk_runs():
    q = to_fts_query("記憶系統 怎麼 retitle")
    assert '"記憶系統"' in q and '"retitle"' in q


def test_format_shortlist_lines():
    out = format_shortlist([
        {"title": "SerialWrap Exec", "summary": "抽象 UART 執行層", "path": "/m/knowledge/x/a.md"},
        {"title": "P4 Split", "summary": "實體 repo 拆分", "path": "/m/knowledge/x/b.md"},
    ])
    assert "/m/knowledge/x/a.md" in out and "/m/knowledge/x/b.md" in out
    assert "Read" in out  # contains the hint
    assert out.count("\n- ") == 2


def test_format_shortlist_empty_is_empty_string():
    assert format_shortlist([]) == ""


def test_format_shortlist_show_mode_appends_slice_id_and_command():
    out = format_shortlist([{"title": "T", "summary": "s", "path": "/m/k/a.md", "slice_id": "sl-1"}],
                           hint="show", show_command="/v/python -m paulsha_hippo show --memory-root /m --agent --tool claude-code --session-id s1")
    assert "hippo show" in out and out.rstrip().endswith("— /m/k/a.md — sl-1")
    assert "Read 開啟" not in out


def test_to_fts_query_drops_stopwords():
    q = to_fts_query("how do I fix the login bug")
    assert '"fix"' in q and '"login"' in q and '"bug"' in q
    assert '"how"' not in q and '"the"' not in q and '"do"' not in q
    # a stopword-only prompt yields no query -> caller injects nothing
    assert to_fts_query("please help me with this") == ""


def test_wire_budget_after_redaction():
    from paulsha_hippo.retrieval import (
        encode_claude_envelope,
        encode_copilot_envelope,
        pack_shortlist,
    )

    header = "> 記憶清單："
    hint = "> applied: `python3 -m paulsha_hippo usage mark-applied --slice-id <slice_id>`"

    # 1. 零項 -> 空輸出
    empty_res = pack_shortlist(
        [],
        header=header,
        hint=hint,
        redact=lambda s: s,
        encode=encode_claude_envelope,
        wire_limit=4096,
    )
    assert empty_res.wire_bytes == b""
    assert empty_res.accepted_ids == ()

    # 2. 中英夾雜、引號、反斜線、多行、遮蔽膨脹、否定條件在尾端、超長句
    rows = [
        {
            "slice_id": "sl-1000000000000001",
            "title": 'SerialWrap "引號" \\ 反斜線\n多行標題',
            "path": "/synthetic/memory/knowledge/proj/note-1.md",
            "body": '適用條件: 僅限本機\n行動: 使用 "UART\\COM1" 設定\n反例: 不可在生產環境執行',
        },
        {
            "slice_id": "sl-1000000000000002",
            "title": "TailNegation",
            "path": "/synthetic/memory/knowledge/proj/note-2.md",
            "body": "第一步檢查設定。\n" + ("細節補充 " * 80) + "\n但不可於 revB 硬體上執行。",
        },
        {
            "slice_id": "sl-1000000000000003",
            "title": "RedactionExpansion",
            "path": "/synthetic/memory/knowledge/proj/note-3.md",
            "body": "設定 token=TOK1234",
        },
    ]

    def expand_redact(text: str) -> str:
        # 遮蔽膨脹：將短字元擴張為超過 900 bytes 的佔位文字
        return text.replace("TOK1234", "R" * 920)

    for encoder in (encode_claude_envelope, encode_copilot_envelope):
        res = pack_shortlist(
            rows,
            header=header,
            hint=hint,
            redact=expand_redact,
            encode=encoder,
            wire_limit=4096,
        )
        assert res.wire_bytes != b""
        assert len(res.wire_bytes) <= 4096
        assert "sl-1000000000000001" in res.accepted_ids
        # 否定條件在尾端且原文超長時，不得截斷否定詞，必須退回「需詳細讀取」
        decoded_text = res.wire_bytes.decode("utf-8")
        assert "不可在生產環境執行" in decoded_text
        assert "需詳細讀取" in decoded_text
        assert "第一步檢查設定" not in decoded_text
        # 遮蔽膨脹列被降級或移除，未破壞 ID
        if "sl-1000000000000003" in res.accepted_ids:
            assert "R" * 920 not in decoded_text
        else:
            assert "sl-1000000000000003" in res.drop_reasons

    # 3. 精確邊界：wire_limit 剛好等於單列組包 bytes 時成功，少 1 byte 時降級或空回
    one_row = [
        {
            "slice_id": "sl-1000000000000004",
            "title": "Exact",
            "path": "/synthetic/memory/knowledge/proj/exact.md",
            "body": "精確邊界測試內容，保留完整條件。",
        }
    ]
    exact_res = pack_shortlist(
        one_row,
        header=header,
        hint=hint,
        redact=lambda s: s,
        encode=encode_copilot_envelope,
        wire_limit=4096,
    )
    exact_len = len(exact_res.wire_bytes)
    assert exact_len > 0
    fit_res = pack_shortlist(
        one_row,
        header=header,
        hint=hint,
        redact=lambda s: s,
        encode=encode_copilot_envelope,
        wire_limit=exact_len,
    )
    assert fit_res.wire_bytes == exact_res.wire_bytes
    assert fit_res.accepted_ids == ("sl-1000000000000004",)

    tight_res = pack_shortlist(
        one_row,
        header=header,
        hint=hint,
        redact=lambda s: s,
        encode=encode_copilot_envelope,
        wire_limit=exact_len - 1,
    )
    assert len(tight_res.wire_bytes) <= exact_len - 1
    if tight_res.wire_bytes:
        assert "需詳細讀取" in tight_res.wire_bytes.decode("utf-8")
        assert tight_res.accepted_ids == ("sl-1000000000000004",)
    else:
        assert tight_res.accepted_ids == ()


def test_envelope_serialization_format_and_pipe_buf():
    from paulsha_hippo.retrieval import (
        effective_wire_limit,
        encode_claude_envelope,
        encode_copilot_envelope,
        pack_shortlist,
    )

    claude_raw = encode_claude_envelope("中文 \"引號\" \\ 反斜線\n換行")
    assert not claude_raw.startswith(b"\xef\xbb\xbf")  # no BOM
    assert claude_raw.endswith(b"\n") and claude_raw.count(b"\n") == 1
    claude_text = claude_raw.decode("utf-8")
    assert "中文" in claude_text  # ensure_ascii=False
    assert ": " not in claude_text and ", " not in claude_text  # compact JSON
    assert claude_text.startswith('{"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":')

    copilot_raw = encode_copilot_envelope("中文內容")
    assert not copilot_raw.startswith(b"\xef\xbb\xbf")
    assert copilot_raw.endswith(b"\n") and copilot_raw.count(b"\n") == 1
    assert copilot_raw.decode("utf-8") == '{"additionalContext":"中文內容"}\n'

    assert effective_wire_limit(None) == 4096
    assert effective_wire_limit(512) == 512
    assert effective_wire_limit(8192) == 4096

    # JSON escaping 膨脹（大量引號／反斜線）超出 PIPE_BUF=512 時不能裁掉 ID，應降級或整列移除
    escaped_rows = [
        {
            "slice_id": "sl-escape0000000001",
            "title": "EscapeTest",
            "path": "/synthetic/memory/knowledge/proj/esc.md",
            "body": ('"\\' * 160),
        }
    ]
    res = pack_shortlist(
        escaped_rows,
        header="> H",
        hint="> A",
        redact=lambda s: s,
        encode=encode_claude_envelope,
        wire_limit=effective_wire_limit(512),
    )
    assert len(res.wire_bytes) <= 512
    assert res.accepted_ids == ("sl-escape0000000001",)
    assert "需詳細讀取" in res.wire_bytes.decode("utf-8")

    # 必要提示放不下時整包空回
    too_small = pack_shortlist(
        [{"slice_id": "sl-1", "title": "T", "path": "/synthetic/memory/knowledge/a.md", "body": "ok"}],
        header="> " + ("H" * 200),
        hint="> A",
        redact=lambda s: s,
        encode=encode_claude_envelope,
        wire_limit=120,
    )
    assert too_small.wire_bytes == b""
    assert too_small.accepted_ids == ()
    assert too_small.drop_reasons == {"sl-1": "wire_budget_exceeded"}


def test_pack_shortlist_safety_and_redaction_failures(tmp_path):
    from paulsha_hippo import policy
    from paulsha_hippo.retrieval import encode_claude_envelope, pack_shortlist

    allowed = tmp_path / "knowledge"
    allowed.mkdir()
    secret_tok = "sk-" + "Q" * 24  # 執行期組合，避免檔案內留憑證樣式字面值

    rows = [
        {"slice_id": "", "title": "NoID", "path": str(allowed / "a.md"), "body": "ok"},
        {"slice_id": "bad id;rm", "title": "BadID", "path": str(allowed / "b.md"), "body": "ok"},
        {"slice_id": "sl-out001", "title": "Escape", "path": str(tmp_path / "outside.md"), "body": "ok"},
        {"slice_id": "sl-pol001", "title": "Policy", "path": str(allowed / "c.md"), "body": "ok", "policy_rejected": True},
        {
            "slice_id": "sl-redacted01",
            "title": f"SecretTitle {secret_tok}",
            "path": str(allowed / "d.md"),
            "body": "單行正常內容",
        },
        {
            "slice_id": "sl-ok001",
            "title": "Valid `backtick` $(safe-display)",
            "path": str(allowed / "e.md"),
            "body": "適用條件: 本機\n行動: 安全顯示",
        },
    ]

    pol = policy.load_default_policy()
    res = pack_shortlist(
        rows,
        header="> H",
        hint="> A",
        redact=lambda s: policy.check_boundary("external_to_raw", s, project_slug="proj", session_ref="s1", policy=pol).text,
        encode=encode_claude_envelope,
        wire_limit=4096,
        allowed_root=allowed,
    )
    assert res.accepted_ids == ("sl-ok001",)
    assert res.drop_reasons["row[0]"] == "missing_slice_id"
    assert res.drop_reasons["row[1]"] == "missing_slice_id"
    assert res.drop_reasons["sl-out001"] == "path_out_of_bounds"
    assert res.drop_reasons["sl-pol001"] == "policy_rejected"
    assert res.drop_reasons["sl-redacted01"] == "redaction_corrupted_required_fields"

    # 遮蔽器失效（拋例外或非空輸入回空字串）-> 整包空回
    def boom(_text: str) -> str:
        raise RuntimeError("redactor down")

    fail_exc = pack_shortlist(
        [rows[-1]], header="> H", hint="> A", redact=boom, encode=encode_claude_envelope, wire_limit=4096
    )
    assert fail_exc.wire_bytes == b"" and fail_exc.accepted_ids == ()
    assert fail_exc.drop_reasons == {"sl-ok001": "redactor_failed"}

    fail_empty = pack_shortlist(
        [rows[-1]], header="> H", hint="> A", redact=lambda _s: "", encode=encode_claude_envelope, wire_limit=4096
    )
    assert fail_empty.wire_bytes == b"" and fail_empty.accepted_ids == ()
    assert fail_empty.drop_reasons == {"sl-ok001": "redactor_failed"}


def test_pack_shortlist_conflicts_and_exact_pack_budget():
    from paulsha_hippo.retrieval import (
        PACK_MAX_BYTES,
        encode_copilot_envelope,
        pack_shortlist_detailed,
    )

    # 衝突、結構不明、精確 3072 pack 上限（依序加入且不超額）
    rows = [
        {
            "slice_id": "sl-conflict01",
            "title": "ConflictNote",
            "path": "/synthetic/memory/knowledge/proj/c.md",
            "body": "適用條件: always_on\n反例: always_on",
        },
        {
            "slice_id": "sl-pack01",
            "title": "PackOne",
            "path": "/synthetic/memory/knowledge/proj/p1.md",
            "body": "A" * 780,
        },
        {
            "slice_id": "sl-pack02",
            "title": "PackTwo",
            "path": "/synthetic/memory/knowledge/proj/p2.md",
            "body": "B" * 780,
        },
        {
            "slice_id": "sl-pack03",
            "title": "PackThree",
            "path": "/synthetic/memory/knowledge/proj/p3.md",
            "body": "C" * 780,
        },
        {
            "slice_id": "sl-pack04",
            "title": "PackFour",
            "path": "/synthetic/memory/knowledge/proj/p4.md",
            "body": "D" * 780,
        },
    ]
    res = pack_shortlist_detailed(
        rows,
        header="> H",
        hint="> A",
        redact=lambda s: s,
        encode=encode_copilot_envelope,
        wire_limit=4096,
    )
    assert res.row_statuses["sl-conflict01"] == "downgraded:conflict"
    assert len(res.rendered_context.encode("utf-8")) <= PACK_MAX_BYTES
    assert len(res.wire_bytes) <= 4096
    # PackFour 超出 3072 時會先退回「需詳細讀取」，再檢核 3072
    assert any(st.startswith("downgraded:") for st in res.row_statuses.values())


def test_fixed_pool_no_backfill_and_legacy_bit_exact(tmp_path, monkeypatch):
    from paulsha_hippo import runtime_flags as rf
    from paulsha_hippo.hooks import _shortlist_common as SC
    from paulsha_hippo.moc import search as S

    mr = tmp_path / "mr"
    k = mr / "knowledge" / "proj"
    k.mkdir(parents=True)
    outside = tmp_path / "secret.md"
    outside.write_text("---\nslice_id: sl-escape99\ntitle: Escape\n---\noutside\n", encoding="utf-8")

    (k / "01.md").write_text(
        "---\nmemory_layer: knowledge\nslice_id: sl-pool000000000001\nproject: proj\n"
        "title: SafeFirst\ncaptured_at: '2026-06-29T00:00:00Z'\n---\n適用條件: 本機\n行動: 安全建議\n",
        encoding="utf-8",
    )
    link_file = k / "02.md"
    link_file.symlink_to(outside)  # symlink 越界出 knowledge/ -> 必須整筆移除
    (k / "03.md").write_text(
        "---\nmemory_layer: knowledge\nslice_id: sl-pool000000000003\nproject: proj\n"
        "policy_rejected: true\ntitle: RejectedThird\ncaptured_at: '2026-06-29T00:00:00Z'\n---\n拒絕\n",
        encoding="utf-8",
    )
    (k / "04.md").write_text(
        "---\nmemory_layer: knowledge\nslice_id: sl-pool000000000004\nproject: proj\n"
        "title: FourthNeverBackfilled\ncaptured_at: '2026-06-29T00:00:00Z'\n---\n第四筆不得補位\n",
        encoding="utf-8",
    )

    claim = [
        {"slice_id": "sl-pool000000000001", "path": str(k / "01.md"), "title": "SafeFirst"},
        {"slice_id": "sl-pool000000000002", "path": str(link_file), "title": "SymlinkEscape"},
        {"slice_id": "sl-pool000000000003", "path": str(k / "03.md"), "title": "RejectedThird"},
        {"slice_id": "sl-pool000000000004", "path": str(k / "04.md"), "title": "FourthNeverBackfilled"},
    ]
    res = SC.pack_bounded_shortlist(
        mr, "claude-code", "sid-pool", "proj", claim, flags=rf.HygieneFlags(bounded_delivery=True)
    )
    assert res.accepted_ids == ("sl-pool000000000001",)
    assert res.drop_reasons == {
        "sl-pool000000000002": "path_out_of_bounds",
        "sl-pool000000000003": "policy_rejected",
    }
    assert "sl-pool000000000004" not in res.accepted_ids
    assert "sl-pool000000000004" not in res.drop_reasons

    # 旗標預設關閉時，原有 format_shortlist 與 build_shortlist_and_record 維持原契約與逐位元輸出
    legacy_hits = [{"title": "SafeFirst", "summary": "安全建議", "path": str(k / "01.md"), "slice_id": "sl-pool000000000001"}]
    assert format_shortlist(legacy_hits, hint="read") == (
        "> 與當前任務相關的記憶（相關項用 Read 開啟下列絕對路徑取全文）：\n"
        f"- [SafeFirst] — 安全建議 — {k / '01.md'} — sl-pool000000000001"
    )
    S.build_index(mr, link_weights={})
    monkeypatch.setattr(SC, "resolve_project", lambda cwd, memory_root: "proj")
    monkeypatch.setattr(SC, "load_flags", lambda: rf.HygieneFlags())
    legacy_out = SC.build_shortlist_and_record(mr, "claude-code", "sid-legacy", cwd="/x", prompt="SafeFirst")
    assert "SafeFirst" in legacy_out
    assert "show --memory-root" in legacy_out


def test_offline_control_group_fixture_and_hashes():
    """固定離線對照組包 fixture（供 #181、#183 使用）：含設定與實際 wire 之 SHA-256。"""
    import hashlib
    import json
    from paulsha_hippo import policy
    from paulsha_hippo.retrieval import (
        PACK_MAX_BYTES,
        ROW_MAX_BYTES,
        WIRE_MAX_BYTES,
        effective_wire_limit,
        encode_claude_envelope,
        encode_copilot_envelope,
        pack_shortlist_detailed,
        shortlist_header,
    )

    pol = policy.load_default_policy()
    root = "/synthetic/hippo-memory"
    session_id = "00000000-0000-0000-0000-000000000182"
    show_cmd = (
        "/synthetic/venv/bin/python -m paulsha_hippo show "
        f"--memory-root {root} --agent --tool claude-code --session-id {session_id}"
    )
    header = shortlist_header(hint="show", show_command=show_cmd)
    hint = (
        "> 若上列某條記憶實際影響了你的做法，回報 applied（--slice-id 值＝"
        "該筆記 frontmatter 的 slice_id）："
        "`/synthetic/venv/bin/python -m paulsha_hippo usage mark-applied "
        f"--memory-root {root} --session-id {session_id} --tool claude-code --slice-id <slice_id>`"
    )

    rows = [
        {
            "slice_id": "sl-1820000000000001",
            "title": "UART Pinmux Init",
            "path": f"{root}/knowledge/proj/note-01.md",
            "body": "適用條件: 僅限板端除錯\n行動: 啟動前檢查 pinmux UART2\n反例: 不可用於量產開機流程",
        },
        {
            "slice_id": "sl-1820000000000002",
            "title": "Hook Output Budget",
            "path": f"{root}/knowledge/proj/note-02.md",
            "body": "第一段說明。\n第二段未標註細節。\n不可略過 PIPE_BUF 檢查。",
        },
        {
            "slice_id": "sl-1820000000000003",
            "title": "Read Attribution",
            "path": f"{root}/knowledge/proj/note-03.md",
            "body": "使用 show 指令可省約 70% token。",
        },
    ]

    cfg = {
        "fixture_version": 1,
        "presentation": "structured",
        "envelope": "claude-code",
        "hint": "show",
        "pipe_buf": 4096,
        "row_max_bytes": ROW_MAX_BYTES,
        "pack_max_bytes": PACK_MAX_BYTES,
        "wire_max_bytes": WIRE_MAX_BYTES,
        "synthetic_root": root,
        "session_id": session_id,
        "executable": "/synthetic/venv/bin/python -m paulsha_hippo",
        "policy_version": pol.policy_version,
        "rows": rows,
    }
    cfg_sha256 = hashlib.sha256(
        json.dumps(cfg, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert cfg_sha256 == "582f628b648e49c525ae2c0318c133d356948feb280eb7e02404fca8c64eb6df"

    redact = lambda s: policy.check_boundary(
        "external_to_raw", s, project_slug="proj", session_ref=session_id, policy=pol
    ).text

    structured = pack_shortlist_detailed(
        rows,
        header=header,
        hint=hint,
        redact=redact,
        encode=encode_claude_envelope,
        wire_limit=effective_wire_limit(4096),
        presentation="structured",
    )
    assert len(structured.wire_bytes) <= 4096
    assert structured.accepted_ids == (
        "sl-1820000000000001",
        "sl-1820000000000002",
        "sl-1820000000000003",
    )
    assert structured.row_statuses == {
        "sl-1820000000000001": "accepted",
        "sl-1820000000000002": "downgraded:unclear_structure",
        "sl-1820000000000003": "accepted",
    }
    wire_sha256 = hashlib.sha256(structured.wire_bytes).hexdigest()
    assert wire_sha256 == "57e948b0422b9c06ea6f588d577055b69313406a422278cbce69fc848fa190a1"

    # 基準組（同一意圖、同一候選、同一額度）：首行無法保留尾端反例/否定時必須降級
    baseline = pack_shortlist_detailed(
        rows,
        header=header,
        hint=hint,
        redact=redact,
        encode=encode_claude_envelope,
        wire_limit=effective_wire_limit(4096),
        presentation="baseline",
    )
    assert baseline.accepted_ids == structured.accepted_ids
    assert baseline.row_statuses == {
        "sl-1820000000000001": "downgraded:negation_unpreserved",
        "sl-1820000000000002": "downgraded:negation_unpreserved",
        "sl-1820000000000003": "accepted",
    }
    assert len(baseline.wire_bytes) <= 4096

    # Copilot 與不同 PIPE_BUF 兼容驗證
    copilot = pack_shortlist_detailed(
        rows,
        header=header,
        hint=hint,
        redact=redact,
        encode=encode_copilot_envelope,
        wire_limit=effective_wire_limit(4096),
        presentation="structured",
    )
    assert len(copilot.wire_bytes) <= 4096
    assert copilot.accepted_ids == structured.accepted_ids

    tight_512 = pack_shortlist_detailed(
        rows,
        header=header,
        hint=hint,
        redact=redact,
        encode=encode_copilot_envelope,
        wire_limit=effective_wire_limit(512),
        presentation="structured",
    )
    assert len(tight_512.wire_bytes) <= 512
    assert tight_512.accepted_ids == ()  # header + hint 本身超過 512 bytes → 必要提示放不下空回

    tight_1024 = pack_shortlist_detailed(
        rows,
        header=header,
        hint=hint,
        redact=redact,
        encode=encode_claude_envelope,
        wire_limit=effective_wire_limit(1024),
        presentation="structured",
    )
    assert len(tight_1024.wire_bytes) <= 1024
    assert 0 < len(tight_1024.accepted_ids) <= 3


def test_structured_section_labels_fullwidth_english_synonyms_and_headings():
    from paulsha_hippo.retrieval import assess_candidate_content

    cases = [
        {
            "title": "FullwidthColon",
            "body": "適用條件：僅限本機\n行動：執行檢查\n反例：不可用於量產",
        },
        {
            "title": "EnglishLabels",
            "body": "Applies when: only when local\nActions: run check\nAvoid: do not run in prod",
        },
        {
            "title": "SynonymLabels",
            "body": "限制：不可超過 896 bytes\n步驟：檢查額度\n禁忌：禁止硬截斷",
        },
        {
            "title": "HeadingSections",
            "body": "## 適用條件\n僅限本機\n## 不適用\n不可用於量產",
        },
        {
            "title": "HeadingEnglishNegation",
            "body": "## Do not\n- Never run on prod\n## Applies  when\nonly if isolated",
        },
    ]
    for row in cases:
        _, summary, downgrade = assess_candidate_content(row, presentation="structured")
        assert downgrade is None, f"{row['title']} unexpectedly downgraded: {downgrade}"
        assert "需詳細讀取" not in summary


def test_baseline_incomplete_restrictions_and_fenced_code_blocks(tmp_path):
    from paulsha_hippo.hooks._shortlist_common import read_safe_source
    from paulsha_hippo.retrieval import GUIDANCE_FALLBACK_TEXT, assess_candidate_content

    # 1. 非首行含不含 _NEGATION_RE 關鍵字的適用條件/反例：baseline 必須降級，structured 完整保留
    no_neg_kw_row = {
        "title": "DaemonRestart",
        "body": "行動: 重啟 daemon\n適用條件: revC 硬體且已關閉 watchdog\n反例: revB 硬體",
    }
    _, base_summary, base_reason = assess_candidate_content(no_neg_kw_row, presentation="baseline")
    assert base_summary == GUIDANCE_FALLBACK_TEXT
    assert base_reason is not None and base_reason.startswith("downgraded:")

    _, struct_summary, struct_reason = assess_candidate_content(no_neg_kw_row, presentation="structured")
    assert struct_reason is None
    assert "revC 硬體且已關閉 watchdog" in struct_summary
    assert "revB 硬體" in struct_summary

    # 標題式反例若只有無否定詞的項目，baseline 不可把反例內容當正面摘要輸出
    heading_anti_row = {
        "title": "AntiHeading",
        "body": "## 反例\nrevB 硬體",
    }
    _, anti_base_summary, anti_base_reason = assess_candidate_content(heading_anti_row, presentation="baseline")
    assert anti_base_summary == GUIDANCE_FALLBACK_TEXT
    assert anti_base_reason is not None and anti_base_reason.startswith("downgraded:")

    heading_anti_with_summary = {
        "title": "AntiHeadingSummary",
        "summary": "revB 硬體",
        "body": "## 反例\nrevB 硬體",
    }
    _, anti_sum2, anti_reason2 = assess_candidate_content(heading_anti_with_summary, presentation="baseline")
    assert anti_sum2 == GUIDANCE_FALLBACK_TEXT
    assert anti_reason2 is not None and anti_reason2.startswith("downgraded:")

    # 2. fenced code block 不得進入 informative_lines 並洩漏到 baseline 或 structured 輸出
    fence_only = {
        "title": "FenceOnly",
        "body": "```bash\necho 'SECRET_CMD'\n```",
    }
    fence_with_lead = {
        "title": "FenceWithLead",
        "summary": "先執行檢查",
        "body": "先執行檢查\n```python\nif not ok:\n    leak_internal()\n```",
    }
    tilde_fence = {
        "title": "TildeFence",
        "body": "~~~sh\nrm -rf /tmp/x\n~~~",
    }
    for row in (fence_only, fence_with_lead, tilde_fence):
        for mode in ("baseline", "structured"):
            _, summary, reason = assess_candidate_content(row, presentation=mode)
            assert summary == GUIDANCE_FALLBACK_TEXT
            assert reason == "downgraded:unclear_structure"
            assert "SECRET_CMD" not in summary and "leak_internal" not in summary

    # read_safe_source 遇到純 code fence 亦不得將 ```bash 抽為 summary
    mr = tmp_path / "mr"
    k = mr / "knowledge" / "proj"
    k.mkdir(parents=True)
    fenced_md = k / "fenced.md"
    fenced_md.write_text(
        "---\nslice_id: sl-fence01\ntitle: FenceNote\n---\n```bash\necho hi\n```\n",
        encoding="utf-8",
    )
    safe_row = read_safe_source(mr, {"slice_id": "sl-fence01", "path": str(fenced_md), "title": "FenceNote"})
    assert "```" not in safe_row["summary"]


def test_read_safe_source_and_pack_fail_closed_and_classification_level(tmp_path):
    from paulsha_hippo import runtime_flags as rf
    from paulsha_hippo.hooks import _shortlist_common as SC
    from paulsha_hippo.retrieval import encode_claude_envelope, pack_shortlist

    mr = tmp_path / "mr"
    k = mr / "knowledge" / "proj"
    k.mkdir(parents=True)

    no_fm = k / "no-fm.md"
    no_fm.write_text("沒有 frontmatter 的檔案\n", encoding="utf-8")

    bad_yaml = k / "bad-yaml.md"
    bad_yaml.write_text(
        "---\nslice_id: sl-badyaml01\npolicy_rejected: true\nactive: false\nbad: [unclosed\n---\n內容\n",
        encoding="utf-8",
    )

    secret_level = k / "secret-level.md"
    secret_level.write_text(
        "---\nslice_id: sl-secretlvl01\ntitle: SecretLvl\nclassification_level: secret\n---\n機密內容\n",
        encoding="utf-8",
    )

    ok_file = k / "ok.md"
    ok_file.write_text(
        "---\nslice_id: sl-okhit01\ntitle: OkFile\n---\n安全單行內容\n",
        encoding="utf-8",
    )

    res_no_fm = SC.read_safe_source(mr, {"slice_id": "sl-nofm01", "path": str(no_fm), "title": "NoFM"})
    assert res_no_fm["pre_drop_reason"] == "invalid_frontmatter"

    res_bad_yaml = SC.read_safe_source(mr, {"slice_id": "sl-badyaml01", "path": str(bad_yaml), "title": "BadYAML"})
    assert res_bad_yaml["pre_drop_reason"] == "invalid_frontmatter"

    res_secret_lvl = SC.read_safe_source(
        mr, {"slice_id": "sl-secretlvl01", "path": str(secret_level), "title": "SecretLvl"}
    )
    assert res_secret_lvl["pre_drop_reason"] == "policy_rejected"

    res_hit_denied = SC.read_safe_source(
        mr,
        {"slice_id": "sl-okhit01", "path": str(ok_file), "title": "OkFile", "policy_status": "denied"},
    )
    assert res_hit_denied["pre_drop_reason"] == "policy_rejected"

    # pack_bounded_shortlist 僅取前 3 筆，驗證 fail-closed 整批排除
    packed = SC.pack_bounded_shortlist(
        mr,
        "claude-code",
        "sid-failclosed",
        "proj",
        [
            {"slice_id": "sl-nofm01", "path": str(no_fm), "title": "NoFM"},
            {"slice_id": "sl-badyaml01", "path": str(bad_yaml), "title": "BadYAML"},
            {"slice_id": "sl-secretlvl01", "path": str(secret_level), "title": "SecretLvl"},
        ],
        flags=rf.HygieneFlags(bounded_delivery=True),
    )
    assert packed.wire_bytes == b""
    assert packed.accepted_ids == ()
    assert packed.drop_reasons == {
        "sl-nofm01": "invalid_frontmatter",
        "sl-badyaml01": "invalid_frontmatter",
        "sl-secretlvl01": "policy_rejected",
    }

    # pack_shortlist 直接檢查 classification_level 與 policy_status
    direct = pack_shortlist(
        [
            {
                "slice_id": "sl-clslvl01",
                "title": "ClsLvl",
                "path": str(ok_file),
                "body": "ok",
                "classification_level": "secret",
            },
            {
                "slice_id": "sl-pstat01",
                "title": "PStat",
                "path": str(ok_file),
                "body": "ok",
                "policy_status": "rejected",
            },
        ],
        header="> H",
        hint="> A",
        redact=lambda s: s,
        encode=encode_claude_envelope,
        wire_limit=4096,
        allowed_root=k.parent,
    )
    assert direct.accepted_ids == ()
    assert direct.drop_reasons == {
        "sl-clslvl01": "policy_rejected",
        "sl-pstat01": "policy_rejected",
    }


def test_required_fields_intact_checks_structural_positions(tmp_path):
    from paulsha_hippo.retrieval import encode_claude_envelope, pack_shortlist

    allowed = tmp_path / "knowledge" / "proj"
    allowed.mkdir(parents=True)
    # 實際 Hippo 檔名為 <title>--<slice_id>.md，locator 本身即包含 title 與 slice_id 子字串
    row = {
        "slice_id": "sl-struct01",
        "title": "MyNoteTitle",
        "path": str(allowed / "MyNoteTitle--sl-struct01.md"),
        "body": "正常單行內容",
    }

    # 1. 破壞開頭 - [<title>]，但 locator 仍含 MyNoteTitle
    res_bad_title = pack_shortlist(
        [row],
        header="> H",
        hint="> A",
        redact=lambda s: s.replace("[MyNoteTitle]", "[CORRUPTED]"),
        encode=encode_claude_envelope,
        wire_limit=4096,
        allowed_root=allowed.parent,
    )
    assert res_bad_title.accepted_ids == ()
    assert res_bad_title.drop_reasons == {"sl-struct01": "redaction_corrupted_required_fields"}

    # 2. 破壞尾端 — <slice_id>，但 locator 仍含 sl-struct01
    res_bad_sid = pack_shortlist(
        [row],
        header="> H",
        hint="> A",
        redact=lambda s: s.replace(" — sl-struct01", " — [MASKED]"),
        encode=encode_claude_envelope,
        wire_limit=4096,
        allowed_root=allowed.parent,
    )
    assert res_bad_sid.accepted_ids == ()
    assert res_bad_sid.drop_reasons == {"sl-struct01": "redaction_corrupted_required_fields"}

    # 3. 破壞 locator
    res_bad_loc = pack_shortlist(
        [row],
        header="> H",
        hint="> A",
        redact=lambda s: s.replace("MyNoteTitle--sl-struct01.md", "[REDACTED].md"),
        encode=encode_claude_envelope,
        wire_limit=4096,
        allowed_root=allowed.parent,
    )
    assert res_bad_loc.accepted_ids == ()
    assert res_bad_loc.drop_reasons == {"sl-struct01": "redaction_corrupted_required_fields"}


def test_row_allowed_root_cannot_relax_caller_allowed_root(tmp_path):
    from paulsha_hippo.retrieval import encode_claude_envelope, pack_shortlist

    caller_root = tmp_path / "knowledge"
    proj_root = caller_root / "proj"
    other_root = caller_root / "other"
    proj_root.mkdir(parents=True)
    other_root.mkdir(parents=True)

    rows = [
        {
            "slice_id": "sl-relax01",
            "title": "RelaxAttempt",
            "path": "/etc/passwd",
            "allowed_root": "/",
            "body": "ok",
        },
        {
            "slice_id": "sl-emptybound01",
            "title": "EmptyRowBound",
            "path": str(proj_root / "a.md"),
            "allowed_root": "",
            "body": "ok",
        },
        {
            "slice_id": "sl-tight01",
            "title": "TighterRowBound",
            "path": str(other_root / "b.md"),
            "allowed_root": str(proj_root),
            "body": "ok",
        },
        {
            "slice_id": "sl-bothok01",
            "title": "BothBoundsPass",
            "path": str(proj_root / "ok.md"),
            "allowed_root": str(caller_root),
            "body": "單行安全內容",
        },
    ]
    res = pack_shortlist(
        rows,
        header="> H",
        hint="> A",
        redact=lambda s: s,
        encode=encode_claude_envelope,
        wire_limit=4096,
        allowed_root=caller_root,
    )
    assert res.accepted_ids == ("sl-bothok01",)
    assert res.drop_reasons == {
        "sl-relax01": "path_out_of_bounds",
        "sl-emptybound01": "path_out_of_bounds",
        "sl-tight01": "path_out_of_bounds",
    }


def test_baseline_multiline_negation_or_colon_lead_downgraded():
    from paulsha_hippo.retrieval import (
        GUIDANCE_FALLBACK_TEXT,
        assess_candidate_content,
        encode_claude_envelope,
        pack_shortlist_detailed,
    )

    multiline_cases = [
        {
            "slice_id": "sl-ml01",
            "title": "CJKNegationLead",
            "path": "/synthetic/memory/knowledge/proj/ml1.md",
            "body": "不可用於以下環境：\n- 量產機\n- revB 硬體",
        },
        {
            "slice_id": "sl-ml02",
            "title": "EngNegationColonLead",
            "path": "/synthetic/memory/knowledge/proj/ml2.md",
            "body": "Do not run on:\n- staging\n- production",
        },
        {
            "slice_id": "sl-ml03",
            "title": "EngNegationNoColonLead",
            "path": "/synthetic/memory/knowledge/proj/ml3.md",
            "body": "Do not run on\n- staging\n- production",
        },
        {
            "slice_id": "sl-ml04",
            "title": "ColonListLead",
            "path": "/synthetic/memory/knowledge/proj/ml4.md",
            "body": "必須先檢查下列項目：\n- 狀態 A\n- 狀態 B",
        },
    ]
    for row in multiline_cases:
        _, summary, reason = assess_candidate_content(row, presentation="baseline")
        assert summary == GUIDANCE_FALLBACK_TEXT, f"{row['title']} should downgrade"
        assert reason is not None and reason.startswith("downgraded:")

    packed = pack_shortlist_detailed(
        multiline_cases[:3],
        header="> H",
        hint="> A",
        redact=lambda s: s,
        encode=encode_claude_envelope,
        wire_limit=4096,
        presentation="baseline",
    )
    assert packed.accepted_ids == ("sl-ml01", "sl-ml02", "sl-ml03")
    for sid in ("sl-ml01", "sl-ml02", "sl-ml03"):
        assert packed.row_statuses[sid] == "downgraded:incomplete_restrictions"
    decoded = packed.wire_bytes.decode("utf-8")
    assert decoded.count(GUIDANCE_FALLBACK_TEXT) == 3

    # 單行否定（無後續項目）在 baseline 仍完整保留
    _, single_sum, single_reason = assess_candidate_content(
        {"title": "SingleNeg", "body": "不可直接於量產機重啟"},
        presentation="baseline",
    )
    assert single_reason is None
    assert single_sum == "不可直接於量產機重啟"


def test_echoed_title_with_negation_not_falsely_downgraded():
    from paulsha_hippo.retrieval import (
        assess_candidate_content,
        encode_claude_envelope,
        pack_shortlist_detailed,
    )

    eng_row = {
        "slice_id": "sl-echotitle01",
        "title": "Do Not Force Push",
        "path": "/synthetic/memory/knowledge/proj/force-push.md",
        "body": "# Do Not Force Push\nApplies when: shared branch\nAction: use --force-with-lease",
    }
    _, eng_sum, eng_reason = assess_candidate_content(eng_row, presentation="structured")
    assert eng_reason is None
    assert "適用條件: shared branch" in eng_sum
    assert "行動: use --force-with-lease" in eng_sum

    cjk_row = {
        "slice_id": "sl-echotitle02",
        "title": "不可直接 force push",
        "path": "/synthetic/memory/knowledge/proj/cjk-force.md",
        "body": "# 不可直接 force push\n適用條件: 共用分支\n行動: 使用 --force-with-lease",
    }
    _, cjk_sum, cjk_reason = assess_candidate_content(cjk_row, presentation="structured")
    assert cjk_reason is None
    assert "適用條件: 共用分支" in cjk_sum
    assert "行動: 使用 --force-with-lease" in cjk_sum

    packed = pack_shortlist_detailed(
        [eng_row, cjk_row],
        header="> H",
        hint="> A",
        redact=lambda s: s,
        encode=encode_claude_envelope,
        wire_limit=4096,
        presentation="structured",
    )
    assert packed.accepted_ids == ("sl-echotitle01", "sl-echotitle02")
    assert packed.row_statuses == {
        "sl-echotitle01": "accepted",
        "sl-echotitle02": "accepted",
    }


def test_offline_fixture_ignores_psc_config_override(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "psc-cfg"
    cfg_dir.mkdir()
    (cfg_dir / "policy.override.yaml").write_text(
        "disable_rules:\n"
        "  - openai_key\n"
        "append_regex_rules:\n"
        "  - id: custom_extra\n"
        "    detector: regex\n"
        "    pattern: 'UART'\n"
        "    severity: high\n"
        "    description: 'test override'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PSC_CONFIG_ROOT", str(cfg_dir))
    test_offline_control_group_fixture_and_hashes()
    test_pack_shortlist_safety_and_redaction_failures(tmp_path)
