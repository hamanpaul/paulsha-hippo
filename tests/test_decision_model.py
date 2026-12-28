"""decision model 是短清單的主要排序；沒設定或用不了時必須沿用原本的 BM25 結果。"""
from __future__ import annotations

import json
import time

import pytest

from paulsha_hippo import decision_model as DM
from paulsha_hippo import paths
from paulsha_hippo.hooks import _shortlist_common as SC
from paulsha_hippo.moc import search as S

TOKEN = "tok-synthetic-do-not-log"
PROMPT = "SerialWrap 執行 注意事項"


def write_env(mode=0o600, **override):
    values = {"HIPPO_DECISION_MODEL_URL": "https://decision.example.test/v1", "HIPPO_DECISION_MODEL": "model-x",
              "HIPPO_DECISION_MODEL_TOKEN": TOKEN, "HIPPO_DECISION_MODEL_PROJECTS": "*", **override}
    path = paths.hippo_config_root() / "decision-model.env"
    path.write_text("# 註解\n\n" + "".join(f"{k}={v}\n" for k, v in values.items() if v is not None), encoding="utf-8")
    path.chmod(mode)
    return path


def seed(root, n=6, body="SerialWrap 執行 注意事項"):
    folder = root / "knowledge" / "proj"
    folder.mkdir(parents=True)
    for i in range(n):
        (folder / f"n{i}.md").write_text(
            f"---\nmemory_layer: knowledge\nslice_id: sl-{i:016x}\nproject: proj\ntitle: SerialWrap 筆記 {i}\n"
            f"captured_at: '2026-06-29T00:0{i}:00Z'\n---\n{body}{' 補充' * i}\n", encoding="utf-8")
    S.build_index(root, link_weights={})


@pytest.fixture
def project(monkeypatch):
    monkeypatch.setattr(SC, "resolve_project", lambda cwd, memory_root: "proj")


class Transport:
    """假服務：依標題給分，並記錄收到的請求。"""

    def __init__(self, score=lambda title: 0.5, status=200, delay=0.0, body=None):
        self.score, self.status, self.delay, self.body, self.calls = score, status, delay, body, []

    def __call__(self, url, headers, payload, timeout=None):
        self.calls.append((url, headers, payload))
        time.sleep(self.delay)
        title = payload["state"]["candidate_passage"]["title"]
        reply = self.body if self.body is not None else {
            "answers": {"relevant": {"noul": self.score(title)}}, "usage": {"input_tokens": 10}}
        return self.status, reply, {}


@pytest.fixture
def service(monkeypatch):
    def install(**kwargs):
        transport = Transport(**kwargs)
        monkeypatch.setattr(DM, "_transport", transport)
        return transport
    return install


def shortlist(root, session="s1", prompt=PROMPT, **kwargs):
    return SC.build_shortlist_and_record(root, "claude-code", session, cwd="/x", prompt=prompt, **kwargs)


def offered(root):
    lines = (root / "runtime/ledger/offered.jsonl").read_text(encoding="utf-8").splitlines()
    return [item["sl_id"] for item in json.loads(lines[-1])["offered"]]


def receipts(root):
    path = root / "runtime/ledger/decision_model.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def baseline(tmp_path):
    root = tmp_path / "baseline"
    seed(root)
    return shortlist(root), offered(root)


# ---- 設定 ----

def test_load_reads_env_file():
    write_env(HIPPO_DECISION_MODEL_TIMEOUT_SECONDS="1.5")
    settings, reason = DM.load({})
    assert reason is None
    assert (settings.model, settings.url, settings.token, settings.timeout_s) == (
        "model-x", "https://decision.example.test/v1", TOKEN, 1.5)
    assert TOKEN not in repr(settings)


def test_process_environment_overrides_file_and_can_turn_it_off():
    write_env()
    assert DM.load({"HIPPO_DECISION_MODEL": "model-y"})[0].model == "model-y"
    assert DM.load({"HIPPO_DECISION_MODEL": "off"}) == (None, "disabled")


def test_empty_environment_value_revokes_what_the_file_allows():
    write_env()
    assert DM.load({})[0].allows("proj")
    assert not DM.load({"HIPPO_DECISION_MODEL_PROJECTS": ""})[0].allows("proj")
    assert DM.load({"HIPPO_DECISION_MODEL_TOKEN": ""}) == (None, "incomplete")


@pytest.mark.parametrize("override, reason", [
    ({"HIPPO_DECISION_MODEL_TOKEN": None}, "incomplete"),
    ({"HIPPO_DECISION_MODEL": ""}, "incomplete"),
    ({"HIPPO_DECISION_MODEL_URL": None}, "incomplete"),
    ({"HIPPO_DECISION_MODEL_URL": "http://decision.example.test/v1"}, "insecure-url"),
    ({"HIPPO_DECISION_MODEL_TIMEOUT_SECONDS": "abc"}, "invalid-timeout"),
    ({"HIPPO_DECISION_MODEL_TIMEOUT_SECONDS": "nan"}, "invalid-timeout"),
])
def test_unusable_settings_report_why(override, reason):
    write_env(**override)
    assert DM.load({}) == (None, reason)


def test_missing_file_is_not_configured():
    assert DM.load({}) == (None, "not-configured")


def test_env_file_readable_by_others_is_refused():
    write_env(mode=0o644)
    assert DM.load({}) == (None, "env-file-permissions")


# ---- 正常路徑 ----

def test_model_order_decides_what_is_offered(tmp_path, project, service):
    _, before = baseline(tmp_path)
    seed(tmp_path)
    best = next(i for i in range(6) if f"sl-{i:016x}" not in before)
    write_env()
    transport = service(score=lambda title: 0.99 if title.endswith(str(best)) else 0.01)
    assert shortlist(tmp_path) != ""
    assert f"sl-{best:016x}" in offered(tmp_path)
    url, headers, payload = transport.calls[0]
    assert (url, headers["Authorization"], payload["model"]) == (
        "https://decision.example.test/v1", f"Bearer {TOKEN}", "model-x")
    [receipt] = receipts(tmp_path)
    assert receipt["status"] == "applied" and receipt["before"] == before and receipt["after"] == offered(tmp_path)


def test_receipt_never_contains_prompt_note_text_or_token(tmp_path, project, service):
    seed(tmp_path)
    write_env()
    service()
    shortlist(tmp_path)
    raw = (tmp_path / "runtime/ledger/decision_model.jsonl").read_text(encoding="utf-8")
    assert TOKEN not in raw and "注意事項" not in raw and "SerialWrap" not in raw


# ---- 回退：結果必須與沒有 decision model 時相同 ----

@pytest.mark.parametrize("env, svc, reason", [
    ({"HIPPO_DECISION_MODEL_PROJECTS": ""}, {}, "out-of-scope"),
    ({"HIPPO_DECISION_MODEL_PROJECTS": "other,another"}, {}, "out-of-scope"),
    ({}, {"status": 500}, "transport"),
    ({}, {"body": {"answers": {}}}, "invalid_output"),
    ({}, {"score": lambda title: 7}, "invalid_output"),
    ({"HIPPO_DECISION_MODEL_TIMEOUT_SECONDS": "0.2"}, {"delay": 1.5}, "timeout"),
    ({"HIPPO_DECISION_MODEL_DENY_TERMS": "/nonexistent/deny.txt"}, {}, "deny-terms-unreadable"),
])
def test_fallback_keeps_existing_order(tmp_path, project, service, env, svc, reason):
    _, before = baseline(tmp_path)
    seed(tmp_path)
    write_env(**env)
    service(**svc)
    started = time.monotonic()
    assert shortlist(tmp_path) != ""
    assert time.monotonic() - started < 1.4
    assert offered(tmp_path) == before
    [receipt] = receipts(tmp_path)
    assert (receipt["status"], receipt["reason"]) == ("fallback", reason)


def test_not_configured_makes_no_call_and_writes_no_receipt(tmp_path, project, service):
    _, before = baseline(tmp_path)
    seed(tmp_path)
    transport = service()
    shortlist(tmp_path)
    assert offered(tmp_path) == before and transport.calls == [] and receipts(tmp_path) == []


def test_unexpected_error_never_breaks_the_hook(tmp_path, project, monkeypatch):
    _, before = baseline(tmp_path)
    seed(tmp_path)
    write_env()
    monkeypatch.setattr(DM, "rank", lambda *a, **k: 1 / 0)
    assert shortlist(tmp_path) != "" and offered(tmp_path) == before


# ---- 送出前掃描 ----

def test_blocked_prompt_is_never_sent(tmp_path, project, service):
    seed(tmp_path)
    write_env()
    transport = service()
    assert shortlist(tmp_path, prompt=PROMPT + " 10.1.2.3") != ""
    assert transport.calls == [] and receipts(tmp_path)[0]["reason"] == "blocked"


def test_blocked_notes_are_not_sent_and_keep_their_place(tmp_path, project, service):
    deny = tmp_path / "deny.txt"
    deny.write_text("secret-customer\n", encoding="utf-8")
    seed(tmp_path)
    note = tmp_path / "knowledge/proj/n5.md"
    note.write_text(note.read_text(encoding="utf-8") + "SECRET-Customer\n", encoding="utf-8")
    write_env(HIPPO_DECISION_MODEL_DENY_TERMS=str(deny))
    transport = service()
    shortlist(tmp_path)
    assert transport.calls and all("筆記 5" not in c[2]["state"]["candidate_passage"]["title"] for c in transport.calls)


# ---- 不做白工 ----

def test_no_call_when_everything_would_be_offered_anyway(tmp_path, project, service):
    seed(tmp_path, n=3)
    write_env()
    transport = service()
    assert shortlist(tmp_path) != "" and transport.calls == []


def test_no_call_after_early_stop(tmp_path, project, service, monkeypatch):
    seed(tmp_path)
    write_env()
    transport = service()
    monkeypatch.setattr(SC, "OFFER_STOP_AFTER_EVENTS", 0)
    assert shortlist(tmp_path) == "" and transport.calls == []


def test_token_is_not_forwarded_on_redirect():
    from paulsha_hippo import h2_bench
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            self.end_headers()

        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _, _ = h2_bench._urllib_transport(
            f"http://127.0.0.1:{server.server_port}/", {"Authorization": "Bearer x"}, {}, timeout=5)
    finally:
        server.shutdown()
        server.server_close()
    assert status == 302 and seen == []


def test_push_shadow_still_measures_bm25_rank(tmp_path, project, service, monkeypatch):
    from paulsha_hippo import push_shadow, runtime_flags

    _, before = baseline(tmp_path)
    seed(tmp_path)
    flags = runtime_flags.HygieneFlags(push_shadow=push_shadow.PushShadowConfig(enabled=True, time_budget_ms=1000))
    monkeypatch.setattr(SC, "load_flags", lambda: flags)
    best = next(i for i in range(6) if f"sl-{i:016x}" not in before)
    write_env()
    service(score=lambda title: 0.99 if title.endswith(str(best)) else 0.01)
    shortlist(tmp_path)
    event = json.loads((tmp_path / "runtime/ledger/push_shadow.jsonl").read_text(encoding="utf-8"))
    ranks = {item["sl_id"]: item["rank"] for item in event["before"]}
    assert ranks[f"sl-{best:016x}"] >= 3


# ---- doctor 與 task-memory 共用同一份設定 ----

def test_doctor_reports_state_without_token(tmp_path, monkeypatch):
    from tests.test_storage_placement import _run_doctor, _store

    memory = _store(tmp_path / "memory")
    assert "decision model：未使用（not-configured）" in _run_doctor(memory, tmp_path, monkeypatch)
    write_env()
    out = _run_doctor(memory, tmp_path, monkeypatch)
    assert "decision model：model-x @ decision.example.test" in out and TOKEN not in out


@pytest.mark.parametrize("env, expected", [
    ({"TYPESAFE_API_KEY": "legacy"}, {}),
    ({}, None),
    ({"TYPESAFE_API_KEY": "legacy", "HIPPO_DECISION_MODEL": "off"}, None),
])
def test_task_memory_client_without_env_file(env, expected):
    assert DM.task_client_kwargs(env) == expected


@pytest.mark.parametrize("mode, override", [
    (0o644, {}), (0o600, {"HIPPO_DECISION_MODEL_TOKEN": None}),
    (0o600, {"HIPPO_DECISION_MODEL_URL": "http://decision.example.test/v1"})])
def test_rejected_settings_never_fall_back_to_the_legacy_endpoint(mode, override):
    write_env(mode=mode, **override)
    assert DM.task_client_kwargs({"TYPESAFE_API_KEY": "legacy"}) is None


def test_task_memory_client_prefers_env_file():
    write_env()
    assert DM.task_client_kwargs({"TYPESAFE_API_KEY": "legacy"}) == {
        "model": "model-x", "endpoint": "https://decision.example.test/v1", "token": TOKEN}


# ---- 與原本推薦的邊界一致 ----

def test_blocked_note_keeps_its_original_position(tmp_path, project, service):
    _, before = baseline(tmp_path)
    seed(tmp_path)
    second = next(p for p in (tmp_path / "knowledge/proj").iterdir() if before[1] in p.read_text(encoding="utf-8"))
    title = next(line for line in second.read_text(encoding="utf-8").splitlines() if line.startswith("title: "))[7:]
    deny = tmp_path / "deny.txt"
    deny.write_text(title.lower() + "\n", encoding="utf-8")
    write_env(HIPPO_DECISION_MODEL_DENY_TERMS=str(deny))
    transport = service(score=lambda t: int(t[-1]) / 10)
    shortlist(tmp_path)
    assert receipts(tmp_path)[0]["status"] == "applied" and offered(tmp_path)[1] == before[1]
    assert title not in [c[2]["state"]["candidate_passage"]["title"] for c in transport.calls]


def test_engaged_session_past_the_stop_threshold_still_uses_the_model(tmp_path, project, service, monkeypatch):
    seed(tmp_path)
    write_env()
    transport = service()
    monkeypatch.setattr(SC, "OFFER_STOP_AFTER_EVENTS", 0)
    ledger = tmp_path / "runtime/ledger/memory_usage.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"tool": "claude-code", "session_id": "s1", "source": "read", "sl_id": "sl-x"}) + "\n",
                      encoding="utf-8")
    assert shortlist(tmp_path) != "" and transport.calls


def test_later_prompts_never_offer_beyond_the_fallback_pool(tmp_path, project, service, monkeypatch):
    monkeypatch.setattr(SC, "SHORTLIST_FETCH_K", 5)
    seed(tmp_path / "baseline", n=9)
    seed(tmp_path, n=9)
    for _ in range(3):
        shortlist(tmp_path / "baseline")
    write_env()
    service(score=lambda t: int(t[-1]) / 10)
    for _ in range(3):
        shortlist(tmp_path)

    def every(root):
        lines = (root / "runtime/ledger/offered.jsonl").read_text(encoding="utf-8").splitlines()
        return {item["sl_id"] for line in lines for item in json.loads(line)["offered"]}
    assert every(tmp_path) == every(tmp_path / "baseline")


def test_unreadable_notes_are_reported_separately_from_blocked(tmp_path, project, service, monkeypatch):
    seed(tmp_path)
    write_env()
    transport = service()
    from paulsha_hippo import task_memory_provider

    def unreadable(root, hit):
        raise task_memory_provider.TaskMemoryProviderError("scope-mismatch")
    monkeypatch.setattr(task_memory_provider, "_read_note", unreadable)
    assert shortlist(tmp_path) != "" and transport.calls == []
    assert receipts(tmp_path)[0]["reason"] == "notes-unreadable"
