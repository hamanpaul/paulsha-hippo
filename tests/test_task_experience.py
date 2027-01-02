"""外部任務系統結案後送入經驗（議題 246）。"""
from __future__ import annotations

import io
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from paulsha_hippo import cli, task_experience
from paulsha_hippo.importer import title
from paulsha_hippo.importer.pipeline import PipelineError
from paulsha_hippo.importer.registry import default_registry_path
from paulsha_hippo.moc import frontmatter_io
from paulsha_hippo.task_memory_provider import TaskMemoryProviderError


def request(**changes) -> dict:
    return {
        "schema_version": "1", "producer": "thala", "task_id": "claim-1", "project": "github.com/acme/demo",
        "closed_at": "2027-01-02T12:00:00Z", "outcome": "merged", "commit": "c0ffee1", "goal": "修正重啟後的收取",
        "experience": ["審查退回：沒有處理中斷的寫入", "做法：先寫暫存檔再改名"], **changes,
    }


@pytest.fixture
def memory(tmp_path, monkeypatch):
    """已登記 github.com/acme/demo 的記憶庫。"""
    monkeypatch.setattr(title, "generate_title", lambda session, **_kwargs: ("收取的中斷處理", "offline"))
    root = tmp_path / "agents" / "memory"
    registry = default_registry_path(root)
    registry.parent.mkdir(parents=True)
    registry.write_text("schema_version: 1\nprojects:\n" + "".join(
        f'  - slug: "{name}"\n    roots: []\n    remotes:\n      - "github.com/acme/{name}"\n    aliases: []\n'
        for name in ("demo", "twin")), encoding="utf-8")
    return root


def files(memory, *parts) -> list:
    return sorted(path for path in memory.joinpath(*parts).rglob("*") if path.is_file())


def test_experience_reaches_the_inbox_once(memory):
    first = task_experience.submit(memory, request())
    assert (first["status"], first["project"]) == ("written", "demo")
    (inbox,) = files(memory, "inbox")
    meta, body = frontmatter_io.read(inbox.read_text(encoding="utf-8"))
    assert (meta["source_agent"], meta["project"]) == ("thala", "demo")
    assert meta["source_session"].startswith("claim-1--")
    for text in ("修正重啟後的收取", "已合併，commit c0ffee1", "沒有處理中斷的寫入", "先寫暫存檔再改名"):
        assert text in body
    assert files(memory, "runtime", "queue") == []

    before = inbox.read_bytes()
    assert task_experience.submit(memory, request())["status"] == "hash-duplicate"
    assert files(memory, "inbox") == [inbox] and inbox.read_bytes() == before


def test_new_content_replaces_the_previous_version(memory):
    task_experience.submit(memory, request())
    changed = request(experience=["改用交易"], closed_at="2027-01-03T12:00:00Z")
    assert task_experience.submit(memory, changed)["status"] == "updated"
    (inbox,) = files(memory, "inbox")
    assert "改用交易" in inbox.read_text(encoding="utf-8")


def test_secrets_are_redacted_in_the_inbox(memory):
    token = "ghp_" + "a" * 36
    task_experience.submit(memory, request(experience=[f"用 {token} 登入"]))
    (inbox,) = files(memory, "inbox")
    assert token not in inbox.read_text(encoding="utf-8")


@pytest.mark.parametrize("changes", [
    {"producer": "codex"}, {"producer": None}, {"task_id": "../escape"}, {"task_id": ""}, {"task_id": "a" * 121}, {"project": ""},
    {"closed_at": "昨天"}, {"closed_at": "2027-01-02T12:00:00"}, {"outcome": "failed"}, {"commit": "main"},
    {"goal": " "}, {"experience": []}, {"experience": [""]}, {"experience": "文字"},
    {"experience": ["x"] * (task_experience.MAX_ITEMS + 1)},
])
def test_invalid_request_leaves_nothing_behind(memory, changes):
    with pytest.raises(TaskMemoryProviderError) as error:
        task_experience.submit(memory, request(**changes))
    assert error.value.code == "invalid-request"
    assert files(memory) == []


@pytest.mark.parametrize("changes, code", [({"schema_version": "2"}, "unsupported-schema"),
                                           ({"project": "github.com/acme/other"}, "scope-mismatch")])
def test_unknown_schema_or_repo_is_refused(memory, changes, code):
    with pytest.raises(TaskMemoryProviderError) as error:
        task_experience.submit(memory, request(**changes))
    assert error.value.code == code
    assert files(memory) == []


@pytest.mark.parametrize("failure, code", [(PipelineError("x"), "provider-error"), (OSError("x"), "provider-error"),
                                           (TimeoutError("x"), "timeout"), (RuntimeError("x"), None)])
def test_failed_import_can_be_sent_again(memory, monkeypatch, failure, code):
    def fail(*_args, **_kwargs):
        raise failure

    with monkeypatch.context() as patch:
        patch.setattr(task_experience, "ingest_queue_item", fail)
        with pytest.raises(TaskMemoryProviderError if code else type(failure)) as error:
            task_experience.submit(memory, request())
    assert getattr(error.value, "code", None) == code
    assert files(memory, "runtime", "queue") == []
    assert task_experience.submit(memory, request())["status"] == "written"


def test_longest_task_id_and_text_about_hippo_are_accepted(memory):
    goal = "修正 name: atomize-knowledge-slice 的處理\n# Atomize Knowledge Slice"
    assert task_experience.submit(memory, request(task_id="a" * 120, goal=goal))["status"] == "written"


def test_simultaneous_submissions_do_not_disturb_each_other(memory):
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: task_experience.submit(memory, request())["status"], range(8)))
    assert sorted(results) == ["hash-duplicate"] * 7 + ["written"]
    assert len(files(memory, "inbox")) == 1 and files(memory, "runtime", "queue") == []


def test_same_task_id_in_another_repo_is_kept_apart(memory):
    other = request(project="https://github.com/acme/twin.git", experience=["另一個 repo"])
    assert task_experience.submit(memory, request())["status"] == "written"
    result = task_experience.submit(memory, other)
    assert (result["status"], result["project"], result["task_id"]) == ("written", "twin", "claim-1")
    assert len(files(memory, "inbox")) == 2
    # 同一個 repo 的不同寫法視為同一個任務。
    same = request(project="https://github.com/acme/demo.git")
    task_experience.submit(memory, same)
    assert len(files(memory, "inbox")) == 2


def test_older_result_does_not_replace_a_newer_one(memory):
    task_experience.submit(memory, request())
    older = request(experience=["舊內容"], closed_at="2027-01-01T12:00:00Z")
    assert task_experience.submit(memory, older)["status"] == "stale-skip"
    (inbox,) = files(memory, "inbox")
    assert "舊內容" not in inbox.read_text(encoding="utf-8")


def test_command_reads_stdin_and_prints_json_only(memory, monkeypatch):
    stdout, stderr = io.StringIO(), io.StringIO()
    monkeypatch.setattr(cli.sys, "stdin", io.BytesIO(json.dumps(request()).encode()))
    monkeypatch.setattr(cli.sys, "stdout", stdout)
    monkeypatch.setattr(cli.sys, "stderr", stderr)
    assert cli.main(["task-memory", "submit", "--memory-root", str(memory)]) == 0
    assert json.loads(stdout.getvalue()) == {"schema_version": "1", "task_id": "claim-1", "status": "written",
                                             "project": "demo"}
    assert stderr.getvalue() == ""
