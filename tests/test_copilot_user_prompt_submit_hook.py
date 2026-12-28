# tests/test_copilot_user_prompt_submit_hook.py —（條件 task：matrix verdict=supported 才存在）
# capability matrix 2026-07-11 復測：官方 key `userPromptSubmitted` probe FIRED、
# additionalContext 注入實測通過 → copilot prompt-time 接線（Task 6 Step 6）。
import json, subprocess, sys
from pathlib import Path

HOOK = Path("paulsha_hippo/hooks/copilot_user_prompt_submit.py").resolve()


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


def test_copilot_prompt_hook_injects_and_attributes_tool(tmp_path):
    _seed(tmp_path)
    proj_cwd = tmp_path / "proj"; proj_cwd.mkdir(exist_ok=True)
    # 實測 payload 形（payload_probe 2026-07-11）：sessionId / timestamp / cwd / prompt
    out = _run(tmp_path, {"sessionId": "cp1", "cwd": str(proj_cwd),
                          "prompt": "SerialWrap 執行"})
    ctx = out.get("additionalContext", "")
    assert "a.md" in ctx and "show --memory-root" in ctx
    led = (tmp_path / "runtime" / "ledger" / "offered.jsonl").read_text(encoding="utf-8")
    ev = json.loads(led.splitlines()[0])
    assert ev["tool"] == "copilot-cli" and ev["session_id"] == "cp1"


def test_copilot_prompt_hook_error_emits_empty_exit0(tmp_path):
    out = _run(tmp_path, {"sessionId": "cp2", "cwd": "/nonexistent", "prompt": "x"})
    assert out.get("additionalContext", "") == ""


def test_bounded_wire_is_not_a_host_ack(tmp_path):
    _seed(tmp_path)
    config = tmp_path / "hippo-config"
    config.mkdir(exist_ok=True)
    (config / "config.yaml").write_text("shortlist:\n  bounded_delivery: true\n", encoding="utf-8")
    env = {"PSC_MEMORY_ROOT": str(tmp_path), "HIPPO_CONFIG_ROOT": str(config),
           "PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path.cwd()),
           "HIPPO_EPHEMERAL_ROOTS": "", "HIPPO_BOUNDED_DELIVERY_VERSION": "1",
           "HIPPO_BOUNDED_DELIVERY_HARD_TIMEOUT": "1",
           "HIPPO_BOUNDED_DELIVERY_NO_MIXED_WRITERS": "1",
           "HIPPO_BOUNDED_DELIVERY_FIFO": "1",
           "HIPPO_BOUNDED_DELIVERY_TIMEOUT_SECONDS": "5"}
    proj_cwd = tmp_path / "proj"
    proj_cwd.mkdir()
    proc = subprocess.run([sys.executable, "-u", str(HOOK)], input=json.dumps({
        "sessionId": "bounded-copilot", "cwd": str(proj_cwd), "prompt": "SerialWrap UART"}),
        capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    wire = json.loads(proc.stdout)
    assert "a.md" in wire["additionalContext"]
    event = json.loads((tmp_path / "runtime/ledger/offered.jsonl").read_text().splitlines()[0])
    assert event["tool"] == "copilot-cli" and event["attempt_id"]
    assert event["version"] == "1"
    from paulsha_hippo.hooks import _shortlist_common as SC
    offer = event["offered"][0]
    mapping = json.loads(SC._offered_map_path(tmp_path, "copilot-cli", "bounded-copilot").read_text())
    assert mapping["by_id"][offer["sl_id"]] == offer["path"]
    assert offer["sl_id"] in wire["additionalContext"]
    assert offer["path"] in wire["additionalContext"]
    assert not (tmp_path / "runtime/ledger/memory_usage.jsonl").exists()


def test_unknown_suppresses_flag_off(tmp_path):
    _seed(tmp_path)
    from paulsha_hippo.hooks import _shortlist_common as SC
    state = SC._delivery_state_path(tmp_path, "copilot-cli", "blocked-session")
    SC._write_delivery_state(state, {"status": "unknown", "attempt_id": "attempt"})
    proj = tmp_path / "proj"; proj.mkdir()
    out = _run(tmp_path, {"sessionId": "blocked-session", "cwd": str(proj), "prompt": "SerialWrap"})
    assert out["additionalContext"] == ""
    assert not (tmp_path / "runtime/ledger/offered.jsonl").exists()


def test_copilot_bounded_missing_capability_or_session_fails_closed(tmp_path):
    _seed(tmp_path)
    config = tmp_path / "hippo-config"; config.mkdir(exist_ok=True)
    (config / "config.yaml").write_text("shortlist:\n  bounded_delivery: true\n", encoding="utf-8")
    base = {"HIPPO_CONFIG_ROOT": str(config)}
    proj = tmp_path / "proj"; proj.mkdir()
    for payload, env in [
        ({"sessionId": "copilot-no-cap", "cwd": str(proj), "prompt": "SerialWrap"}, base),
        ({"cwd": str(proj), "prompt": "SerialWrap"}, {
            **base, "HIPPO_BOUNDED_DELIVERY_VERSION": "1",
            "HIPPO_BOUNDED_DELIVERY_HARD_TIMEOUT": "1",
            "HIPPO_BOUNDED_DELIVERY_NO_MIXED_WRITERS": "1",
            "HIPPO_BOUNDED_DELIVERY_FIFO": "1",
            "HIPPO_BOUNDED_DELIVERY_TIMEOUT_SECONDS": "5"}),
    ]:
        out = _run(tmp_path, payload, env)
        assert out["additionalContext"] == ""
    assert not (tmp_path / "runtime/ledger/offered.jsonl").exists()
    assert not list((tmp_path / "runtime/wakeup/delivery").glob("*.json"))
    hook_log = tmp_path / "log/hooks.log"
    assert hook_log.exists() and "host capability declaration missing" in hook_log.read_text()
