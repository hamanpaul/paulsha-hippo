# tests/test_user_prompt_submit_hook.py
import json, subprocess, sys
from pathlib import Path

HOOK = Path("paulsha_hippo/hooks/claude_user_prompt_submit.py").resolve()


def _seed(mr: Path):
    from paulsha_hippo.moc import search as S
    k = mr / "knowledge" / "proj"; k.mkdir(parents=True)
    (k / "a.md").write_text(
        "---\nmemory_layer: knowledge\nslice_id: sl-aaaaaaaaaaaaaaaa\nproject: proj\n"
        "title: SerialWrap\ncaptured_at: '2026-06-29T00:00:00Z'\n---\n抽象 UART 執行層\n",
        encoding="utf-8")
    S.build_index(mr, link_weights={})


def _run(mr: Path, payload: dict, extra_env: dict | None = None) -> dict:
    # pytest tmp_path 位於系統暫存目錄：本測試驗注入鏈，不驗 #117 暫存 checkout 判定，故停用暫存根。
    env = {"PSC_MEMORY_ROOT": str(mr), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path.cwd()),
           "HIPPO_EPHEMERAL_ROOTS": ""}
    env.update(extra_env or {})
    p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload),
                       capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout) if p.stdout.strip() else {}


def test_relevant_prompt_injects_shortlist(tmp_path, monkeypatch):
    _seed(tmp_path)
    # resolve_project depends on cwd; point cwd at a dir whose folder name == 'proj'
    proj_cwd = tmp_path / "proj"; proj_cwd.mkdir(exist_ok=True)
    out = _run(tmp_path, {"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                          "cwd": str(proj_cwd), "prompt": "SerialWrap 執行"})
    ctx = out.get("hookSpecificOutput", {}).get("additionalContext", "")
    assert "a.md" in ctx and "show --memory-root" in ctx


def test_error_or_unknown_emits_empty_and_exit0(tmp_path):
    out = _run(tmp_path, {"hook_event_name": "UserPromptSubmit", "session_id": "s2",
                          "cwd": "/nonexistent", "prompt": "anything"})
    assert out.get("hookSpecificOutput", {}).get("additionalContext", "") == ""


def test_bounded_wire_is_not_a_host_ack(tmp_path):
    _seed(tmp_path)
    config = tmp_path / "hippo-config"
    config.mkdir(exist_ok=True)
    (config / "config.yaml").write_text("shortlist:\n  bounded_delivery: true\n", encoding="utf-8")
    env = {"PSC_MEMORY_ROOT": str(tmp_path), "HIPPO_CONFIG_ROOT": str(config),
           "PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path.cwd(),),
           "HIPPO_EPHEMERAL_ROOTS": "", "HIPPO_BOUNDED_DELIVERY_VERSION": "1",
           "HIPPO_BOUNDED_DELIVERY_HARD_TIMEOUT": "1",
           "HIPPO_BOUNDED_DELIVERY_NO_MIXED_WRITERS": "1",
           "HIPPO_BOUNDED_DELIVERY_FIFO": "1",
           "HIPPO_BOUNDED_DELIVERY_TIMEOUT_SECONDS": "5"}
    proj_cwd = tmp_path / "proj"
    proj_cwd.mkdir()
    proc = subprocess.run([sys.executable, "-u", str(HOOK)], input=json.dumps({
        "session_id": "bounded-claude", "cwd": str(proj_cwd), "prompt": "SerialWrap UART"}),
        capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    wire = json.loads(proc.stdout)
    assert wire["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "a.md" in wire["hookSpecificOutput"]["additionalContext"]
    event = json.loads((tmp_path / "runtime/ledger/offered.jsonl").read_text().splitlines()[0])
    assert event["attempt_id"] and event["version"] == "1"
    from paulsha_hippo.hooks import _shortlist_common as SC
    offer = event["offered"][0]
    mapping = json.loads(SC._offered_map_path(tmp_path, "claude-code", "bounded-claude").read_text())
    assert mapping["by_id"][offer["sl_id"]] == offer["path"]
    assert offer["sl_id"] in wire["hookSpecificOutput"]["additionalContext"]
    assert offer["path"] in wire["hookSpecificOutput"]["additionalContext"]
    usage = tmp_path / "runtime/ledger/memory_usage.jsonl"
    assert not usage.exists()  # a local pipe write is not a host read receipt.


def test_unknown_suppresses_flag_off_and_missing_capability_fails_closed(tmp_path):
    _seed(tmp_path)
    from paulsha_hippo.hooks import _shortlist_common as SC
    state = SC._delivery_state_path(tmp_path, "claude-code", "blocked-session")
    SC._write_delivery_state(state, {"status": "unknown", "attempt_id": "attempt"})
    proj = tmp_path / "proj"; proj.mkdir()
    out = _run(tmp_path, {"session_id": "blocked-session", "cwd": str(proj), "prompt": "SerialWrap"})
    assert out["hookSpecificOutput"]["additionalContext"] == ""
    assert not (tmp_path / "runtime/ledger/offered.jsonl").exists()


def test_bounded_missing_capability_or_session_fails_closed(tmp_path):
    _seed(tmp_path)
    config = tmp_path / "hippo-config"; config.mkdir(exist_ok=True)
    (config / "config.yaml").write_text("shortlist:\n  bounded_delivery: true\n", encoding="utf-8")
    base = {"HIPPO_CONFIG_ROOT": str(config)}
    proj = tmp_path / "proj"; proj.mkdir()
    for payload, env in [
        ({"session_id": "claude-no-cap", "cwd": str(proj), "prompt": "SerialWrap"}, base),
        ({"cwd": str(proj), "prompt": "SerialWrap"}, {
            **base, "HIPPO_BOUNDED_DELIVERY_VERSION": "1",
            "HIPPO_BOUNDED_DELIVERY_HARD_TIMEOUT": "1",
            "HIPPO_BOUNDED_DELIVERY_NO_MIXED_WRITERS": "1",
            "HIPPO_BOUNDED_DELIVERY_FIFO": "1",
            "HIPPO_BOUNDED_DELIVERY_TIMEOUT_SECONDS": "5"}),
    ]:
        out = _run(tmp_path, payload, env)
        assert out["hookSpecificOutput"]["additionalContext"] == ""
    assert not (tmp_path / "runtime/ledger/offered.jsonl").exists()
    assert not list((tmp_path / "runtime/wakeup/delivery").glob("*.json"))
    hook_log = tmp_path / "log/hooks.log"
    assert hook_log.exists() and "host capability declaration missing" in hook_log.read_text()
