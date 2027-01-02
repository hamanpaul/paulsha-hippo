"""外部任務系統回報筆記使用情形（議題 249）。"""
from __future__ import annotations

import io
import json

import pytest

from paulsha_hippo import cli, task_experience, task_note_usage
from paulsha_hippo.task_memory_provider import _NOTE_ID_RE, TaskMemoryProviderError
from test_task_experience import files, memory, request  # noqa: F401 - fixture

A, B = "sl-00000000000000aa", "sl-00000000000000bb"


def item(note, job, usage):
    return {"note_id": note, "job": job, "usage": usage}


def lines(root) -> list[str]:
    path = root / "runtime" / "ledger" / "task-note-usage.jsonl"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def counts(root, note) -> dict:
    (row,) = [row for row in task_note_usage.summary(root) if row["note_id"] == note]
    return {key: value for key, value in row.items() if value and key != "note_id"}


def test_usage_is_counted_per_note_across_tasks_and_repos(memory):
    task_experience.submit(memory, request(note_usage=[item(A, "build@1", "applied"), item(B, "build@1", None),
                                                       item(A, "review@1", "not_relevant")]))
    task_experience.submit(memory, request(task_id="claim-2", note_usage=[item(A, "build@1", "applied")]))
    task_experience.submit(memory, request(project="github.com/acme/twin", note_usage=[item(B, "build@1", "stale_or_wrong")]))
    assert [row["note_id"] for row in task_note_usage.summary(memory)] == [A, B]
    assert counts(memory, A) == {"provided": 3, "applied": 2, "not_relevant": 1}
    assert counts(memory, B) == {"provided": 2, "stale_or_wrong": 1, "unreported": 1}


def test_resending_is_idempotent_and_a_correction_replaces(memory):
    first = [item(A, "build@1", "applied"), item(B, "build@1", None)]
    task_experience.submit(memory, request(note_usage=first))
    # 順序不同、經驗的內容相同。
    assert task_experience.submit(memory, request(note_usage=first[::-1]))["status"] == "hash-duplicate"
    assert len(lines(memory)) == 1
    task_experience.submit(memory, request(note_usage=[item(A, "build@1", "stale_or_wrong")]))
    assert counts(memory, A) == {"provided": 1, "stale_or_wrong": 1}
    assert [row["note_id"] for row in task_note_usage.summary(memory)] == [A]
    # 沒帶欄位時保留先前的紀錄，帶空清單則清除。
    task_experience.submit(memory, request())
    assert counts(memory, A) == {"provided": 1, "stale_or_wrong": 1}
    task_experience.submit(memory, request(note_usage=[]))
    assert task_note_usage.summary(memory) == []


@pytest.mark.parametrize("usage", [
    "text", [item(A, "j", "liked")], [item("", "j", None)], [item("s" * 257, "j", None)], [item(A, "", None)], [item(A, 1, None)],
    [{"note_id": A, "job": "j"}], [{**item(A, "j", None), "title": "x"}], [item(A, "j", None)] * 2,
    [item(A, str(index), None) for index in range(task_note_usage.MAX_ITEMS + 1)], [None], None,
])
def test_invalid_usage_rejects_the_whole_request(memory, usage):
    with pytest.raises(TaskMemoryProviderError) as error:
        task_experience.submit(memory, request(note_usage=usage))
    assert error.value.code == "invalid-request"
    assert files(memory, "inbox") == [] and lines(memory) == []


def test_older_content_does_not_replace_newer_usage(memory):
    newer = request(closed_at="2027-01-03T12:00:00Z", experience=["新的做法"], note_usage=[item(A, "j", "applied")])
    task_experience.submit(memory, newer)
    assert task_experience.submit(memory, request(note_usage=[item(A, "j", None)]))["status"] == "stale-skip"
    assert counts(memory, A) == {"provided": 1, "applied": 1}


def test_every_note_id_that_provide_can_send_is_accepted(memory):
    longest = "n" * 256
    assert _NOTE_ID_RE.fullmatch(longest)
    task_experience.submit(memory, request(note_usage=[item(longest, "j", None)]))
    assert counts(memory, longest) == {"provided": 1, "unreported": 1}


def test_requests_without_usage_leave_no_record(memory):
    assert task_experience.submit(memory, request())["status"] == "written"
    assert lines(memory) == [] and task_note_usage.summary(memory) == []


def test_an_interrupted_line_is_ignored_and_repaired_by_resending(memory):
    task_experience.submit(memory, request(task_id="claim-2", note_usage=[item(B, "j", None)]))
    path = memory / "runtime" / "ledger" / "task-note-usage.jsonl"
    path.write_text(path.read_text(encoding="utf-8") + '{"producer": "thala", "pro', encoding="utf-8")
    task_experience.submit(memory, request(note_usage=[item(A, "j", "applied")]))
    assert counts(memory, A) == {"provided": 1, "applied": 1} and counts(memory, B) == {"provided": 1, "unreported": 1}


def test_cli_submits_and_lists_usage(memory, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request(note_usage=[item(A, "j", "applied")]))))
    assert cli.main(["task-memory", "submit", "--memory-root", str(memory), "--timeout-seconds", "60"]) == 0
    capsys.readouterr()
    assert cli.main(["task-memory", "usage", "--memory-root", str(memory)]) == 0
    (row,) = json.loads(capsys.readouterr().out)
    assert (row["note_id"], row["provided"], row["applied"], row["unreported"]) == (A, 1, 1, 0)
