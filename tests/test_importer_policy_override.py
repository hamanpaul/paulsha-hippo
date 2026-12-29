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
from paulsha_hippo.importer.config import ProjectsConfig
from paulsha_hippo.importer.project_resolver import resolve_project
from paulsha_hippo.importer.sanitizer import SanitizationError, sanitize_session
from paulsha_hippo.policy import check_boundary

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
    # cwd 被遮蔽後不得把佔位字串當成 project 名稱。
    assert decision["project"] == "_unknown"
    assert "project: _unknown\n" in rendered

    candidate = backfill.prepare_reextract(
        Path(decision["archive_path"]), memory_root, allow_title_backend=False
    )
    assert CUSTOMER not in candidate["rendered"]
    assert "project: _unknown\n" in candidate["rendered"]


def test_resolve_project_treats_redacted_cwd_as_unknown():
    redacted = sanitize_session(
        {"tool": "codex", "session_id": "s1", "cwd": "/w/" + "AKIA" + "0123456789ABCDEF" + "/fw"}
    )["cwd"]
    assert redacted.startswith("[REDACTED LINE: ")
    assert resolve_project(cwd=redacted, projects=ProjectsConfig(projects=())) == "_unknown"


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
