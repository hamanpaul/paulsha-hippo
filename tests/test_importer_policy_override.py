"""議題 131：importer 欄位淨化與 check_boundary 使用同一份有效 policy。

樣本一律為虛構值（RFC 5737 位址、example 網域）；override 只寫在 tmp_path 內的設定目錄。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from paulsha_hippo import recovery
from paulsha_hippo.importer import backfill, cli as importer_cli, pipeline
from paulsha_hippo.importer.sanitizer import SanitizationError, sanitize_session
from paulsha_hippo.policy import PolicyError, check_boundary, load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
CONN = "postgresql://svc:P%40ssw0rd-9x@192.0.2.40:5432/orders"
CUSTOMER = "acme-example"
DB_RULE = {
    "id": "db_conn_string",
    "detector": "regex",
    "pattern": r"(?i)\b(?:postgresql|mysql|mongodb)://[^\s/]*:[^\s/]*@",
    "severity": "high",
    "description": "含帳密的連線字串",
}
CUSTOMER_RULE = {
    "id": "customer",
    "detector": "regex",
    "pattern": f"(?i){CUSTOMER}",
    "severity": "high",
    "description": "虛構客戶名",
}


@pytest.fixture
def override_file(tmp_path, monkeypatch) -> Path:
    config = tmp_path / "cfg" / ".config" / "paulshaclaw"
    config.mkdir(parents=True)
    monkeypatch.setenv("PSC_CONFIG_ROOT", str(config))
    return config / "policy.override.yaml"


def _write_override(path: Path, **override: object) -> None:
    path.write_text(json.dumps({"policy_version": "0.1.0", **override}), encoding="utf-8")


def _payload(**extra: object) -> dict[str, object]:
    return {
        "tool": "codex",
        "session_id": "s1",
        "capture_id": "cap-1",
        "capture_scope": "turn",
        "ended_at": "2026-01-02T03:04:05Z",
        "turn_count": 2,
        "user_prompts": [f"check {CONN}"],
        "assistant_messages": [f"connected to {CONN}"],
        **extra,
    }


def _enqueue(memory_root: Path, payload: dict[str, object]) -> Path:
    queue = memory_root / "runtime" / "queue"
    queue.mkdir(parents=True, exist_ok=True)
    item = queue / f"codex__{payload['session_id']}__{payload['capture_id']}.json"
    item.write_text(json.dumps(payload), encoding="utf-8")
    return item


def test_sanitize_session_matches_check_boundary_for_append_and_disable_rules(override_file):
    pat = "token=ghp_" + "A1b2C3d4" * 5
    _write_override(override_file, append_regex_rules=[DB_RULE], disable_rules=["github_pat"])

    for text in (f"db = {CONN}", pat):
        boundary = check_boundary(
            "external_to_raw", text, project_slug="p", session_ref="codex:s1"
        ).text
        sanitized = sanitize_session({"tool": "codex", "session_id": "s1", "user_prompts": [text]})
        assert sanitized["user_prompts"] == [boundary]

    assert boundary == pat  # disable_rules 在兩條路徑同樣生效


def test_override_edit_applies_to_next_session_in_same_process(override_file):
    session = {"tool": "codex", "session_id": "s1", "user_prompts": [CONN]}
    assert sanitize_session(session)["user_prompts"] == [CONN]

    _write_override(override_file, append_regex_rules=[DB_RULE])

    assert sanitize_session(session)["user_prompts"] == ["[REDACTED LINE: db_conn_string x1]"]


def test_ingest_redacts_every_session_field_with_override_rules(tmp_path, override_file, monkeypatch):
    _write_override(override_file, append_regex_rules=[DB_RULE, CUSTOMER_RULE])
    title_prompts: list[str] = []

    def runner(prompt, command, timeout):
        title_prompts.append(prompt)
        raise RuntimeError("offline")

    monkeypatch.setattr("paulsha_hippo.importer.title._default_runner", runner)
    memory_root = tmp_path / "memory"
    payload = _payload(
        session_title=f"fix {CUSTOMER}",
        cwd=f"/work/{CUSTOMER}/fw",
        repo=f"/work/{CUSTOMER}/fw",
        commit=f"{CUSTOMER}-commit",
        git_branch=f"feature/{CUSTOMER}",
        touched_files=[f"/work/{CUSTOMER}/fw/a.c"],
        referenced_artifacts=[f"docs/{CUSTOMER}.md"],
    )
    raw = _enqueue(memory_root, payload)
    raw_bytes = raw.read_bytes()

    decision = pipeline.ingest_queue_item(raw, memory_root=memory_root)

    assert decision["status"] == "written"
    assert Path(decision["archive_path"]).read_bytes() == raw_bytes  # raw 維持 byte-preserved
    rendered = Path(decision["inbox_path"]).read_text(encoding="utf-8")
    ledger = (memory_root / "runtime" / "ledger" / "import.jsonl").read_text(encoding="utf-8")
    assert title_prompts
    for text in (rendered, ledger, *title_prompts):
        assert CONN not in text
        assert "postgre" not in text
        assert CUSTOMER not in text
    assert "## Summary\n[REDACTED LINE: db_conn_string x1]" in rendered
    # 未登錄的專案：名稱只能由被遮蔽的 cwd 推得，不寫出。
    assert decision["project"] == "_unknown"
    assert "project: _unknown\n" in rendered

    candidate = backfill.prepare_reextract(
        Path(decision["archive_path"]), memory_root, allow_title_backend=False
    )
    assert CUSTOMER not in candidate["rendered"]
    assert "project: _unknown\n" in candidate["rendered"]


def _title_backend(monkeypatch, output: str) -> list[str]:
    calls: list[str] = []

    def runner(prompt, command, timeout):
        calls.append(prompt)
        return output

    monkeypatch.setattr("paulsha_hippo.importer.title._default_runner", runner)
    return calls


def _title_cache(memory_root: Path) -> str:
    cache = memory_root / "runtime" / "cache" / "title"
    return "".join(path.read_text(encoding="utf-8") for path in cache.glob("*.json"))


def _inbox_title(decision: dict[str, object]) -> str:
    rendered = Path(str(decision["inbox_path"])).read_text(encoding="utf-8")
    [line] = [line for line in rendered.splitlines() if line.startswith("title: ")]
    return line


@pytest.mark.parametrize(
    "output",
    [f"fix {CUSTOMER}", f"0123456789 {CUSTOMER}"],
    ids=["within-limit", "match-crosses-20-char-cut"],
)
def test_backend_title_is_redacted_before_cache_and_inbox(tmp_path, override_file, monkeypatch, output):
    _write_override(override_file, append_regex_rules=[CUSTOMER_RULE])
    calls = _title_backend(monkeypatch, output)
    memory_root = tmp_path / "memory"

    decision = pipeline.ingest_queue_item(
        _enqueue(memory_root, _payload(user_prompts=["fix it"], assistant_messages=["ok"])),
        memory_root=memory_root,
    )

    assert len(calls) == 1  # inbox 用的是第二次 preview 從 cache 取回的標題
    for text in (_inbox_title(decision), _title_cache(memory_root)):
        assert "[REDACTED LINE: " in text
        assert CUSTOMER[:9] not in text


def test_existing_cached_title_is_redacted_when_read(tmp_path, override_file, monkeypatch):
    calls = _title_backend(monkeypatch, f"fix {CUSTOMER}")
    memory_root = tmp_path / "memory"
    payload = _payload(user_prompts=["fix it"], assistant_messages=["ok"])
    first = pipeline.ingest_queue_item(_enqueue(memory_root, payload), memory_root=memory_root)
    assert CUSTOMER in _inbox_title(first)
    assert CUSTOMER in _title_cache(memory_root)

    _write_override(override_file, append_regex_rules=[CUSTOMER_RULE])
    candidate = backfill.prepare_reextract(Path(first["archive_path"]), memory_root)

    assert len(calls) == 1
    assert "title: \"[REDACTED LINE: " in candidate["rendered"]
    assert CUSTOMER not in candidate["rendered"]


def test_fallback_title_redacts_match_formed_by_joining_lines(tmp_path, override_file):
    _write_override(
        override_file, append_regex_rules=[{**CUSTOMER_RULE, "pattern": "(?i)acme example"}]
    )
    memory_root = tmp_path / "memory"
    decision = pipeline.ingest_queue_item(
        _enqueue(memory_root, _payload(user_prompts=["acme\nexample crash"])), memory_root=memory_root
    )
    assert _inbox_title(decision).startswith('title: "[REDACTED LINE: ')


def _register_project(override_file: Path, **project: object) -> None:
    config = override_file.parents[2] / ".agents" / "config"
    config.mkdir(parents=True)
    (config / "projects.yaml").write_text(
        json.dumps({"projects": {"fw": {"slug": "fw", **project}}}), encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("registered", "payload", "pattern", "expected"),
    [
        pytest.param(
            {"roots": [f"/work/{CUSTOMER}/src"]}, {"cwd": f"/work/{CUSTOMER}/src/a"},
            None, "fw", id="registered-root",
        ),
        pytest.param(
            {"remotes": [f"git.example.com/{CUSTOMER}/src"]},
            {"cwd": f"/work/{CUSTOMER}/src", "remote_url": f"https://git.example.com/{CUSTOMER}/src.git"},
            None, "fw", id="registered-remote",
        ),
        pytest.param({}, {"cwd": f"/work/{CUSTOMER}"}, None, "_unknown", id="derived-name-matches"),
        # 規則靠路徑前綴才命中：目錄名單獨看不會命中，但仍是被遮蔽內容的一部分。
        pytest.param({}, {"cwd": f"/work/{CUSTOMER}"}, "/work/[^/]+", "_unknown", id="derived-name-is-fragment"),
        pytest.param({}, {"cwd": "/work/app", "repo": f"{CUSTOMER}/app"}, None, "app", id="clean-cwd"),
    ],
)
def test_project_attribution_never_exposes_redacted_path(
    tmp_path, override_file, registered, payload, pattern, expected
):
    rule = {**CUSTOMER_RULE, "pattern": pattern} if pattern else CUSTOMER_RULE
    _write_override(override_file, append_regex_rules=[rule])
    _register_project(override_file, **registered)
    memory_root = tmp_path / "memory"

    decision = pipeline.ingest_queue_item(
        _enqueue(memory_root, _payload(**payload)), memory_root=memory_root
    )
    rendered = Path(decision["inbox_path"]).read_text(encoding="utf-8")
    ledger = (memory_root / "runtime" / "ledger" / "import.jsonl").read_text(encoding="utf-8")
    recovered = backfill.prepare_reextract(
        Path(decision["archive_path"]), memory_root, allow_title_backend=False
    )["rendered"]

    assert decision["project"] == expected
    for text in (rendered, recovered):
        assert f"project: {expected}\n" in text
    for text in (rendered, recovered, ledger):
        assert CUSTOMER not in text


def test_matching_git_remote_is_withheld_from_project_and_provenance(tmp_path, override_file):
    _write_override(override_file, append_regex_rules=[CUSTOMER_RULE])
    repo = tmp_path / "checkout"
    for args in (
        ["init", "-q", str(repo)],
        ["-C", str(repo), "remote", "add", "origin", f"https://git.example.com/{CUSTOMER}/fw.git"],
    ):
        subprocess.run(["git", *args], check=True)
    memory_root = tmp_path / "memory"

    decision = pipeline.ingest_queue_item(
        _enqueue(memory_root, _payload(cwd=str(repo))), memory_root=memory_root
    )
    recovered = backfill.prepare_reextract(
        Path(decision["archive_path"]), memory_root, allow_title_backend=False
    )["rendered"]

    assert decision["project"] == "_unknown"
    assert "discovery" not in decision
    for text in (Path(decision["inbox_path"]).read_text(encoding="utf-8"), recovered):
        assert "project: _unknown\n" in text
        assert "  repo: _unknown\n" in text
        assert CUSTOMER not in text


_SENTINEL = "do-not-log-example"
BROKEN_OVERRIDES = {
    "invalid-regex": json.dumps(
        {"append_regex_rules": [{**DB_RULE, "pattern": f"({_SENTINEL}"}]}
    ),
    "invalid-yaml": f"append_regex_rules: [{{id: {_SENTINEL}\n",
    "empty-file": "",
    "rules-as-mapping": json.dumps({"append_regex_rules": {_SENTINEL: DB_RULE}}),
    "rule-not-mapping": json.dumps({"append_regex_rules": [_SENTINEL]}),
    "unsupported-detector": json.dumps(
        {"append_regex_rules": [{**DB_RULE, "detector": _SENTINEL}]}
    ),
    "misspelled-field": json.dumps({"append_regex_rule": [{**DB_RULE, "description": _SENTINEL}]}),
    "project-default-not-mapping": json.dumps({"project_defaults": [_SENTINEL]}),
    "duplicate-rule-id": json.dumps(
        {"append_regex_rules": [{**DB_RULE, "description": _SENTINEL}, DB_RULE]}
    ),
    "duplicate-field": f'{{"append_regex_rules": [{json.dumps(DB_RULE)}], "append_regex_rules": []}}',
    "disable-rules-not-list": json.dumps({"disable_rules": _SENTINEL}),
}


@pytest.mark.parametrize("content", BROKEN_OVERRIDES.values(), ids=BROKEN_OVERRIDES)
def test_broken_override_keeps_queue_item_and_reports_error(tmp_path, override_file, content, capsys):
    override_file.write_text(content, encoding="utf-8")
    memory_root = tmp_path / "memory"
    item = _enqueue(memory_root, _payload())
    before = item.read_bytes()
    argv = ["ingest", "--queue-item", str(item), "--memory-root", str(memory_root)]

    assert importer_cli.main(argv) == 1

    assert item.read_bytes() == before
    for derived in ("inbox", "archive", "runtime/ledger", "runtime/cache"):
        assert not (memory_root / derived).exists()
    log = (memory_root / "log" / "hooks.log").read_text(encoding="utf-8")
    assert log.count("\n") == 1
    assert str(item) in log
    assert str(override_file) in log
    for text in (log, capsys.readouterr().err):
        assert _SENTINEL not in text
        assert CONN not in text

    # 修好 override 後，同一筆佇列項目可以直接重跑。
    _write_override(override_file, append_regex_rules=[DB_RULE])
    assert importer_cli.main(argv) == 0
    assert not item.exists()
    rendered = next((memory_root / "inbox").rglob("*.md")).read_text(encoding="utf-8")
    assert "[REDACTED LINE: db_conn_string x1]" in rendered
    assert CONN not in rendered


def test_dangling_override_symlink_is_not_treated_as_absent(override_file, tmp_path):
    override_file.symlink_to(tmp_path / "missing.yaml")
    with pytest.raises(SanitizationError):
        sanitize_session({"tool": "codex", "session_id": "s1", "user_prompts": [CONN]})


def test_duplicate_override_field_is_rejected_without_yaml(override_file, monkeypatch):
    override_file.write_text(BROKEN_OVERRIDES["duplicate-field"], encoding="utf-8")
    monkeypatch.setitem(sys.modules, "yaml", None)  # 走 loader 的 JSON 路徑
    with pytest.raises(PolicyError, match="duplicate"):
        load_policy()


def test_dry_run_ingest_failure_does_not_write_log(tmp_path, override_file):
    override_file.write_text(BROKEN_OVERRIDES["invalid-regex"], encoding="utf-8")
    memory_root = tmp_path / "memory"
    item = _enqueue(memory_root, _payload())

    assert importer_cli.main(
        ["ingest", "--queue-item", str(item), "--memory-root", str(memory_root), "--dry-run"]
    ) == 1
    assert not (memory_root / "log").exists()


def test_session_end_hook_with_broken_override_leaves_visible_error(tmp_path, override_file):
    """hook 以 stderr=DEVNULL 啟動 importer，錯誤必須留在 hooks.log。"""
    override_file.write_text(BROKEN_OVERRIDES["invalid-regex"], encoding="utf-8")
    memory_root = tmp_path / "memory"
    completed = subprocess.run(
        [sys.executable, str(REPO_ROOT / "paulsha_hippo" / "hooks" / "claude_session_end.py")],
        input=json.dumps({"session_id": "s1", "user_prompts": [f"check {CONN}"]}),
        text=True,
        capture_output=True,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path / "home"),
            "PYTHONPATH": str(REPO_ROOT),
            "PSC_CONFIG_ROOT": str(override_file.parent),
            "HIPPO_CONFIG_ROOT": os.environ["HIPPO_CONFIG_ROOT"],
            "PSC_MEMORY_ROOT": str(memory_root),
            "HIPPO_HOOK_PYTHON": sys.executable,
        },
        check=False,
    )
    assert completed.returncode == 0

    [item] = (memory_root / "runtime" / "queue").glob("claude-code__s1__*.json")
    log = memory_root / "log" / "hooks.log"
    deadline = time.monotonic() + 30
    text = ""
    while str(item) not in text and time.monotonic() < deadline:
        time.sleep(0.1)
        text = log.read_text(encoding="utf-8") if log.exists() else ""
    assert str(item) in text
    assert not (memory_root / "inbox").exists()


def test_recovery_config_pin_tracks_effective_override(tmp_path, override_file):
    before = recovery._pins(tmp_path, [])["config_hash"]
    _write_override(override_file, append_regex_rules=[DB_RULE])
    assert recovery._pins(tmp_path, [])["config_hash"] != before
