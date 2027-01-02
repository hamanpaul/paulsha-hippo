"""外部任務系統結案後送入的經驗（議題 246）。

每個任務轉成一份 session 交給既有的 importer，之後的遮蔽、去重、蒸餾與發布都和 agent 的 session
相同。輸入格式見 ``docs/task-memory-provider.md``。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from . import task_note_usage
from .importer.pipeline import PipelineError, ingest_queue_item
from .importer.project_resolver import normalize_remote
from .task_memory_provider import TaskMemoryProvider, TaskMemoryProviderError

PRODUCER = "thala"
OUTCOMES = {"merged": "已合併", "withdrawn": "已撤回"}
MAX_ITEMS = 50
_TASK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,119}")  # 封存檔名還會加上約 100 字
_COMMIT_RE = re.compile(r"[0-9a-f]{7,64}")


def submit(memory_root: str | Path, request: Mapping[str, Any]) -> dict[str, Any]:
    """匯入一個任務的經驗。同一個任務重送相同內容時，狀態為 ``hash-duplicate``。

    repo 必須已登記在 project registry，和 ``provide`` 相同；否則筆記會落到 ``_unknown``，沒有人查得到。
    """
    root = Path(memory_root).expanduser()
    payload = _payload(request)
    # 沒有帶這個欄位時，先前的紀錄保持不變。
    note_usage = None
    if "note_usage" in request and (note_usage := task_note_usage.validate(request["note_usage"])) is None:
        raise TaskMemoryProviderError("invalid-request")
    TaskMemoryProvider(memory_root=root)._resolve_project(payload["remote_url"])
    queue = root / "runtime" / "queue"
    name = f"{PRODUCER}__{payload['session_id']}__{uuid.uuid4().hex}.json"
    queue_path, temporary = queue / name, queue / f".{name}.tmp"
    try:
        queue.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(temporary, queue_path)
        decision = ingest_queue_item(queue_path, memory_root=root)
    except (PipelineError, OSError) as exc:
        raise TaskMemoryProviderError("timeout" if isinstance(exc, TimeoutError) else "provider-error") from exc
    finally:
        # 成功時 importer 已移走。失敗時由呼叫端重送，不留給沒有人處理的佇列。
        for path in (temporary, queue_path):
            path.unlink(missing_ok=True)
    # 比已收下的舊時（例如送出端還原過備份）不取代較新的紀錄。
    if note_usage is not None and decision["status"] in ("written", "updated", "hash-duplicate"):
        try:
            task_note_usage.record(
                root, producer=PRODUCER, project=normalize_remote(payload["remote_url"]),
                task_id=request["task_id"], closed_at=payload["ended_at"], items=note_usage)
        except OSError as exc:
            raise TaskMemoryProviderError("provider-error") from exc
    return {"schema_version": "1", "task_id": request["task_id"], "status": decision["status"],
            "project": decision.get("project")}


def _payload(request: Mapping[str, Any]) -> dict[str, Any]:
    if str(request.get("schema_version")) != "1":
        raise TaskMemoryProviderError("unsupported-schema")
    task_id, project, goal = (request.get(key) for key in ("task_id", "project", "goal"))
    commit, experience = request.get("commit"), request.get("experience")
    if (
        request.get("producer") != PRODUCER
        or request.get("outcome") not in OUTCOMES
        or not isinstance(task_id, str) or not _TASK_ID_RE.fullmatch(task_id)
        or not isinstance(project, str) or not project
        or not isinstance(goal, str) or not goal.strip()
        or not (commit is None or isinstance(commit, str) and _COMMIT_RE.fullmatch(commit))
        or not isinstance(experience, list) or not 1 <= len(experience) <= MAX_ITEMS
        or any(not isinstance(item, str) or not item.strip() for item in experience)
    ):
        raise TaskMemoryProviderError("invalid-request")
    closed_at = request.get("closed_at")
    try:
        if datetime.fromisoformat(str(closed_at).replace("Z", "+00:00")).tzinfo is None:
            raise ValueError("timezone required")
    except ValueError:
        raise TaskMemoryProviderError("invalid-request") from None
    result = OUTCOMES[request["outcome"]] + (f"，commit {commit}" if commit else "")
    return {
        "tool": PRODUCER,
        # 任務 ID 只在送出的系統內唯一，加上 repo 才不會與別處的同名任務互相取代。
        "session_id": f"{task_id}--{hashlib.sha256(normalize_remote(project).encode()).hexdigest()[:8]}",
        "ended_at": closed_at,
        "remote_url": project,
        "commit": commit,
        # 目標不放 user_prompts：談到 Hippo 自己的任務會被當成自捕捉而略過。
        "assistant_messages": [f"目標：{goal}\n\n結果：{result}\n\n" + "\n\n".join(experience)],
    }
