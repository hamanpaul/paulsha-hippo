import io, json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from paulsha_hippo import cli

_NOTE = (
    "---\nphase: review\nproject: proj\nslice_id: sl-aaaaaaaaaaaaaaaa\nartifact_kind: report\nversion: \"1\"\n"
    "created_at: \"2026-08-01 00:00:00\"\ncreated_by: codex\nsource_session: s0\ngate_required: false\n"
    "checksum: deadbeef\nmemory_layer: knowledge\nsource_agent: codex\ncaptured_at: \"2026-08-01 00:00:00\"\n"
    "supersedes: []\ndistilled_from: \"codex:s0\"\ntitle: \"Flash Layout\"\ntags:\n  - flash\n"
    "cites:\n  -\n    path: README-ARC.md\n    line: 108\n"
    "publication_id: pub1\nprovenance:\n  repo: \"r\"\n  commit: \"abc\"\n  path: \"/q.json\"\n  commit_source: hook\n"
    "distiller:\n  profile_id: claude\n  attempts: [{\"x\": 1}]\n---\n"
    "Layout 定義在 lds:35。\n\n第二段。\n"
)


def _seed(mr: Path) -> Path:
    p = mr / "knowledge" / "proj" / "flash-layout--sl-aaaaaaaaaaaaaaaa.md"
    p.parent.mkdir(parents=True); p.write_text(_NOTE, encoding="utf-8"); return p


def _run(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, buf.getvalue()


def _run_full(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


def test_agent_view_strips_machine_frontmatter(tmp_path):
    _seed(tmp_path)
    rc, out = _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent"])
    assert rc == 0
    assert out.startswith("# Flash Layout\n")
    assert "commit: abc(hook)" in out and "cites: README-ARC.md:108" in out
    for banned in ("distiller", "checksum", "publication_id", "attempts", "distilled_from"):
        assert banned not in out
    body = "Layout 定義在 lds:35。\n\n第二段。\n"
    assert out.endswith(body)
    assert len(out.encode("utf-8")) <= len(body.encode("utf-8")) + 400


def test_agent_view_records_read_event_with_offered_flag(tmp_path):
    p = _seed(tmp_path)
    wk = tmp_path / "runtime" / "wakeup"; wk.mkdir(parents=True)
    (wk / "claude-code__s1.offered.json").write_text(
        json.dumps({"by_path": {str(p): "sl-aaaaaaaaaaaaaaaa"}, "by_id": {"sl-aaaaaaaaaaaaaaaa": str(p)}}))
    rc, _ = _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent",
                  "--tool", "claude-code", "--session-id", "s1"])
    assert rc == 0
    ev = [json.loads(l) for l in (tmp_path / "runtime" / "ledger" / "memory_usage.jsonl").read_text().splitlines()]
    assert len(ev) == 1 and ev[0]["source"] == "read" and ev[0]["offered"] is True
    assert ev[0]["sl_id"] == "sl-aaaaaaaaaaaaaaaa" and ev[0]["project"] == "proj"


def test_no_tool_session_no_event_and_path_ref_works(tmp_path):
    p = _seed(tmp_path)
    rc, out = _run(["show", str(p), "--memory-root", str(tmp_path), "--agent"])
    assert rc == 0 and "# Flash Layout" in out
    assert not (tmp_path / "runtime" / "ledger" / "memory_usage.jsonl").exists()


def test_unknown_ref_exits_1(tmp_path):
    rc, _ = _run(["show", "sl-nope", "--memory-root", str(tmp_path), "--agent"])
    assert rc == 1


def test_ledger_write_failure_does_not_abort_print(tmp_path):
    """review round 1 / Important 1：read 歸因寫入失敗不可阻斷輸出。

    在 `<memory_root>/runtime/ledger` 放一個「檔案」（不是目錄），讓
    `usage_read.append_read_event` 內的 `mkdir(parents=True, exist_ok=True)`
    炸出 FileExistsError——`exist_ok=True` 只在最後一段路徑本來就是目錄時才
    生效，若是既存的非目錄檔案仍會拋例外，這在任何 uid（含 root）下都成立，
    比 chmod 更可靠。
    """
    p = _seed(tmp_path)
    wk = tmp_path / "runtime" / "wakeup"
    wk.mkdir(parents=True)
    (wk / "claude-code__s1.offered.json").write_text(
        json.dumps({"by_path": {str(p): "sl-aaaaaaaaaaaaaaaa"}, "by_id": {"sl-aaaaaaaaaaaaaaaa": str(p)}})
    )
    ledger_path = tmp_path / "runtime" / "ledger"
    ledger_path.write_text("not a dir", encoding="utf-8")

    rc, out, err = _run_full(
        ["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent",
         "--tool", "claude-code", "--session-id", "s1"]
    )

    assert rc == 0
    assert out.startswith("# Flash Layout\n")
    assert "warning" in err.lower()
    # 沒有部分寫入：runtime/ledger 仍是原本那個檔案，內容沒被動過。
    assert ledger_path.is_file() and ledger_path.read_text(encoding="utf-8") == "not a dir"


def test_default_view_prints_whole_file_byte_for_byte_and_no_read_event(tmp_path):
    """review round 1 / Important 2(a)：無 --agent 印整檔，不記 read 事件。"""
    _seed(tmp_path)
    rc, out = _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path)])
    assert rc == 0
    assert out.encode("utf-8") == _NOTE.encode("utf-8")
    assert not (tmp_path / "runtime" / "ledger" / "memory_usage.jsonl").exists()


def test_tool_without_session_id_exits_2(tmp_path):
    """review round 1 / Important 2(b)：只給 --tool 不給 --session-id。"""
    _seed(tmp_path)
    rc, out, err = _run_full(
        ["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent", "--tool", "claude-code"]
    )
    assert rc == 2
    assert out == ""
    assert "--tool" in err and "--session-id" in err


def test_session_id_without_tool_exits_2(tmp_path):
    """review round 1 / Important 2(b)：只給 --session-id 不給 --tool。"""
    _seed(tmp_path)
    rc, out, err = _run_full(
        ["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent", "--session-id", "s1"]
    )
    assert rc == 2
    assert out == ""
    assert "--tool" in err and "--session-id" in err


def test_ambiguous_ref_exits_nonzero_prints_nothing(tmp_path):
    """review round 1 / Important 2(c)：兩筆 note 命中同一個 ref → ambiguous。"""
    kb = tmp_path / "knowledge"
    (kb / "proj1").mkdir(parents=True)
    (kb / "proj2").mkdir(parents=True)
    (kb / "proj1" / "a--sl-bbbbbbbbbbbbbbbb.md").write_text(_NOTE, encoding="utf-8")
    (kb / "proj2" / "b--sl-bbbbbbbbbbbbbbbb.md").write_text(_NOTE, encoding="utf-8")

    rc, out, err = _run_full(["show", "sl-bbbbbbbbbbbbbbbb", "--memory-root", str(tmp_path), "--agent"])

    assert rc != 0
    assert out == ""
    assert "show: sl-bbbbbbbbbbbbbbbb: ambiguous (2 match)" in err


# --- T11b：印出前經 check_boundary 遮蔽（issue #136 fix 3b 的遺漏，比照 followups 的
# fail-closed 慣例：hooks/_shortlist_common._redact）---------------------------------


def test_agent_view_fails_closed_when_check_boundary_raises(tmp_path, monkeypatch):
    """policy.check_boundary 炸掉：--agent 模式不得印出任何內容，rc=1，stderr 有 warning。"""
    import paulsha_hippo.policy as pol

    def _boom(*a, **k):
        raise RuntimeError("policy unavailable")

    monkeypatch.setattr(pol, "check_boundary", _boom)
    _seed(tmp_path)
    rc, out, err = _run_full(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent"])
    assert rc == 1
    assert out == ""
    assert "warning" in err.lower()


def test_default_view_fails_closed_when_check_boundary_raises(tmp_path, monkeypatch):
    """policy.check_boundary 炸掉：無 --agent 的預設模式一樣不得印出任何內容，rc=1。"""
    import paulsha_hippo.policy as pol

    def _boom(*a, **k):
        raise RuntimeError("policy unavailable")

    monkeypatch.setattr(pol, "check_boundary", _boom)
    _seed(tmp_path)
    rc, out, err = _run_full(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path)])
    assert rc == 1
    assert out == ""
    assert "warning" in err.lower()


def test_agent_view_prints_redacted_text_when_check_boundary_alters_it(tmp_path, monkeypatch):
    """policy.check_boundary 回傳的 .text 與原文不同 → 印出的必須是遮蔽後的文字。"""
    import types

    import paulsha_hippo.policy as pol

    def _fake(boundary, text, **kwargs):
        assert boundary == "external_to_raw"
        assert kwargs["project_slug"] == "proj"
        return types.SimpleNamespace(text="[REDACTED]\n")

    monkeypatch.setattr(pol, "check_boundary", _fake)
    _seed(tmp_path)
    rc, out = _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent"])
    assert rc == 0
    assert out == "[REDACTED]\n"


def test_read_or_parse_failure_reports_distinct_message_not_boundary(tmp_path):
    """review round 1（Important）：讀檔失敗（非合法 UTF-8）要落在讀取／解析路徑，
    不可被 fail-closed 的 boundary try 一起吃掉、誤標成 boundary 檢查失敗。
    """
    kb = tmp_path / "knowledge" / "proj"
    kb.mkdir(parents=True)
    p = kb / "broken--sl-cccccccccccccccc.md"
    p.write_bytes(b"---\ntitle: ok\n---\n\xff\xfe\x00broken utf-8 body\n")

    rc, out, err = _run_full(["show", "sl-cccccccccccccccc", "--memory-root", str(tmp_path), "--agent"])

    assert rc != 0
    assert out == ""
    assert "讀取或解析" in err
    assert "boundary" not in err


def test_show_passes_session_id_as_session_ref_to_check_boundary(tmp_path, monkeypatch):
    """給了 --session-id／--tool 時，check_boundary 的 session_ref 要用 --session-id，
    不是 note 自身的 slice_id。
    """
    import paulsha_hippo.policy as pol

    seen = {}
    real = pol.check_boundary

    def _spy(boundary, text, **kwargs):
        seen["session_ref"] = kwargs["session_ref"]
        return real(boundary, text, **kwargs)

    monkeypatch.setattr(pol, "check_boundary", _spy)
    _seed(tmp_path)
    rc, out = _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent",
                    "--tool", "claude-code", "--session-id", "s-explicit"])
    assert rc == 0
    assert seen["session_ref"] == "s-explicit"


def _related_store(tmp_path, *, active=1):
    from paulsha_hippo.moc import search

    target = tmp_path / "knowledge" / "proj" / "uart-lock--sl-bbbbbbbbbbbbbbbb.md"
    note = _seed(tmp_path)
    note.write_text(note.read_text().replace(
        "distiller:\n", 'related:\n  - "[[uart-lock--sl-bbbbbbbbbbbbbbbb]]"\n  - "[[BC-19]]"\ndistiller:\n', 1))
    target.write_text(_NOTE.replace("aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb").replace("Flash Layout", "UART lock").replace("publication_id: pub1\n", "")
                      .replace("Layout 定義在 lds:35。", "## 規則\n\n持有 UART 時不可再開 tty。"), encoding="utf-8")
    search.build_index(tmp_path, {})
    import sqlite3
    with sqlite3.connect(tmp_path / "runtime" / "indexes" / "retrieval.db") as conn:
        conn.execute("UPDATE slice_meta SET active=? WHERE slice_id='sl-bbbbbbbbbbbbbbbb'", (active,))
    return note


def test_agent_view_lists_related_notes_with_summary(tmp_path):
    _related_store(tmp_path)
    rc, out = _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent"])
    assert rc == 0
    assert "- [UART lock] — 持有 UART 時不可再開 tty。 — sl-bbbbbbbbbbbbbbbb\n" in out
    assert "BC-19" not in out
    assert "相關筆記" not in _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path)])[1]


def test_agent_view_omits_retired_related_notes(tmp_path):
    _related_store(tmp_path, active=0)
    rc, out = _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent"])
    assert rc == 0 and "相關筆記" not in out


def test_related_notes_are_read_from_the_current_root(tmp_path):
    import shutil

    old = tmp_path / "old"
    _related_store(old)
    new = tmp_path / "new"
    shutil.copytree(old, new)  # 索引仍記著 old 的絕對路徑
    stale = old / "knowledge" / "proj" / "uart-lock--sl-bbbbbbbbbbbbbbbb.md"
    stale.write_text(stale.read_text().replace("持有 UART 時不可再開 tty。", "舊 root 的內容。"), encoding="utf-8")
    out = _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(new), "--agent"])[1]
    assert "持有 UART 時不可再開 tty。" in out and "舊 root 的內容。" not in out


def test_related_wikilink_alias_is_supported(tmp_path):
    note = _related_store(tmp_path)
    note.write_text(note.read_text().replace("sl-bbbbbbbbbbbbbbbb]]", "sl-bbbbbbbbbbbbbbbb|UART 鎖]]"), encoding="utf-8")
    assert "- [UART lock]" in _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path), "--agent"])[1]


def test_related_note_ignores_a_same_named_file_in_cwd(tmp_path, monkeypatch):
    _related_store(tmp_path / "root")
    monkeypatch.chdir(tmp_path)
    Path("sl-bbbbbbbbbbbbbbbb").write_text("外部檔案的內容。", encoding="utf-8")
    out = _run(["show", "sl-aaaaaaaaaaaaaaaa", "--memory-root", str(tmp_path / "root"), "--agent"])[1]
    assert "持有 UART 時不可再開 tty。" in out and "外部檔案的內容" not in out


_SID = "sl-aaaaaaaaaaaaaaaa"


def _show(root, ref):
    return _run_full(["show", str(ref), "--memory-root", str(root), "--agent",
                      "--tool", "claude-code", "--session-id", "s1"])


def _assert_refused(root, ref):
    rc, out, err = _show(root, ref)
    assert rc == 1 and out == "" and "not found" in err
    assert not (root / "runtime" / "ledger" / "memory_usage.jsonl").exists()


def test_path_ref_outside_knowledge_is_refused(tmp_path):
    root = tmp_path / "memory"
    _seed(root)
    outside = tmp_path / "outside.md"
    outside.write_text(_NOTE, encoding="utf-8")
    raw = root / "inbox" / "raw.md"
    raw.parent.mkdir()
    raw.write_text(_NOTE, encoding="utf-8")
    for ref in (outside, raw, root / "knowledge" / ".." / "inbox" / "raw.md"):
        _assert_refused(root, ref)


def test_note_symlinked_out_of_knowledge_is_refused(tmp_path):
    root = tmp_path / "memory"
    note = _seed(root)
    outside = tmp_path / "outside.md"
    note.rename(outside)
    note.symlink_to(outside)
    for ref in (_SID, note):
        _assert_refused(root, ref)
    note.unlink()
    note.symlink_to(note)  # 自我循環的連結
    _assert_refused(root, _SID)


@pytest.mark.parametrize("indexed", [False, True])
@pytest.mark.parametrize("layout", ["root-symlink", "knowledge-symlink"])
def test_symlinked_layouts_stay_readable(tmp_path, layout, indexed):
    """memory root 或 knowledge 本身是 symlink 都是支援的佈局（docs/storage-layout.md）。"""
    from paulsha_hippo.moc import search

    store, root = tmp_path / "store", tmp_path / "memory"
    real = _seed(store)
    if layout == "root-symlink":
        root.symlink_to(store, target_is_directory=True)
    else:
        root.mkdir()
        (root / "knowledge").symlink_to(store / "knowledge", target_is_directory=True)
    if indexed:
        search.build_index(root, {})
    for ref in (_SID, root / "knowledge" / "proj" / real.name, real):
        rc, out, _err = _show(root, ref)
        assert rc == 0 and out.startswith("# Flash Layout\n"), ref


def test_id_ref_ignores_a_same_named_file_in_cwd(tmp_path, monkeypatch):
    _seed(tmp_path / "root")
    monkeypatch.chdir(tmp_path)
    Path(_SID).write_text("外部檔案的內容。", encoding="utf-8")
    rc, out, _err = _show(tmp_path / "root", _SID)
    assert rc == 0 and out.startswith("# Flash Layout\n")


def test_note_swapped_for_a_symlink_after_resolve_is_not_read(tmp_path, monkeypatch):
    """ref 解析通過後、讀檔前，筆記或其上層目錄被換成連到庫外的 symlink，也不得輸出外部內容。"""
    from paulsha_hippo import show as show_mod

    real_resolve = show_mod.resolve_ref
    for swap_parent in (False, True):
        root = tmp_path / f"memory-{swap_parent}"
        note = _seed(root)
        outside = tmp_path / f"outside-{swap_parent}"
        outside.mkdir()
        (outside / note.name).write_text(_NOTE.replace("第二段。", "庫外內容"), encoding="utf-8")

        def _swap(memory_root, ref):
            path = real_resolve(memory_root, ref)
            note.unlink()
            if swap_parent:
                note.parent.rmdir()
                note.parent.symlink_to(outside, target_is_directory=True)
            else:
                note.symlink_to(outside / note.name)
            return path

        monkeypatch.setattr(show_mod, "resolve_ref", _swap)
        rc, out, err = _show(root, _SID)
        assert rc == 1 and out == "" and "庫外內容" not in err


def test_note_symlinked_within_knowledge_stays_readable(tmp_path):
    root = tmp_path / "memory"
    note = _seed(root)
    target = root / "knowledge" / "other" / "moved.md"
    target.parent.mkdir()
    note.rename(target)
    note.symlink_to(target)
    rc, out, _err = _show(root, _SID)
    assert rc == 0 and out.startswith("# Flash Layout\n")


def test_related_note_swapped_for_a_symlink_is_not_summarised(tmp_path, monkeypatch):
    from paulsha_hippo import show as show_mod

    _related_store(tmp_path)
    real_resolve = show_mod._resolve_id
    outside = tmp_path / "outside.md"
    outside.write_text("庫外內容。\n", encoding="utf-8")

    def _swap(memory_root, sid):
        path = real_resolve(memory_root, sid)
        if sid != _SID:
            path.unlink()
            path.symlink_to(outside)
        return path

    monkeypatch.setattr(show_mod, "_resolve_id", _swap)
    rc, out, _err = _show(tmp_path, _SID)
    assert rc == 0 and "庫外內容" not in out
