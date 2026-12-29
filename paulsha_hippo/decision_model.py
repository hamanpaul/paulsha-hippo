"""用外部 decision model 為短清單候選排序；沒設定、不能送出或失敗時，由呼叫端沿用原本的 BM25 順序。

設定來自 ``<config root>/decision-model.env``（權限須為 0600，不進 repo），同名的行程環境變數優先。
送出內容只有這次的提問與候選筆記（各自遮蔽、截斷並掃描過）；收據只記 id、分數與結果，不記內文與 token。
"""
from __future__ import annotations

import json
import math
import os
import queue
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from paulsha_hippo import paths

ENV_FILE = "decision-model.env"
KEYS = ("HIPPO_DECISION_MODEL_URL", "HIPPO_DECISION_MODEL", "HIPPO_DECISION_MODEL_TOKEN",
        "HIPPO_DECISION_MODEL_PROJECTS", "HIPPO_DECISION_MODEL_DENY_TERMS", "HIPPO_DECISION_MODEL_TIMEOUT_SECONDS")
DEFAULT_TIMEOUT_S = 2.0
MAX_TIMEOUT_S = 8.0  # prompt hook 的宿主時限為 10 秒；超過就連原本的短清單都送不出去
MAX_CANDIDATES = 12
MAX_PROMPT_CHARS = 4000
INSTRUCTIONS = (
    "The query excerpt is a message an engineer just sent to a coding agent. The candidate passage is a note from "
    "the team's engineering memory. Would the agent reasonably rely on this note to answer or act on the message?")
CRITERIA = {
    "true": "The candidate passage contains a specific rule, constraint, fact, prior decision, known failure, or "
            "validated result that this message would reasonably rely on to choose, avoid, verify, or constrain an "
            "action.",
    "false": "The candidate passage only shares the repository or topic, is general background, is execution history "
             "without an actionable implication for this message, concerns another matter, or contains no specific "
             "claim this message would rely on.",
}
_LINE = re.compile(r"^(?:export\s+)?([A-Z_]+)\s*=\s*(.*)$")
_transport = None  # 測試替換點；None 時使用 h2_bench 的 HTTP transport


@dataclass(frozen=True)
class Settings:
    url: str
    model: str
    token: str = field(repr=False)
    projects: tuple[str, ...] = ()
    deny_terms: str = ""
    timeout_s: float = DEFAULT_TIMEOUT_S

    def allows(self, project: str) -> bool:
        return "*" in self.projects or project in self.projects

    def client(self, **kwargs: Any):
        from paulsha_hippo import h2_bench

        return h2_bench.JevClient(**{"transport": _transport, **kwargs}, model=self.model, endpoint=self.url,
                                  token=self.token)


def env_path() -> Path:
    return paths.hippo_config_root() / ENV_FILE


def load(environ: Mapping[str, str] | None = None) -> tuple[Settings | None, str | None]:
    """回傳 (設定, None) 或 (None, 不能用的原因)。"""
    env = os.environ if environ is None else environ
    if env.get("HIPPO_DECISION_MODEL", "").strip().lower() == "off":
        return None, "disabled"
    values: dict[str, str] = {}
    path = env_path()
    try:
        if path.stat().st_mode & 0o077:
            return None, "env-file-permissions"
        for line in path.read_text(encoding="utf-8").splitlines():
            match = _LINE.match(line.strip())
            if match and match[1] in KEYS:
                values[match[1]] = match[2].strip().strip("\"'")
    except FileNotFoundError:
        pass
    except (OSError, UnicodeDecodeError):
        return None, "env-file-unreadable"
    # 空字串也算覆寫，才能用環境變數撤銷檔案允許的專案。
    values.update({key: env[key].strip() for key in KEYS if key in env})
    if not values:
        return None, "not-configured"
    url, model, token = (values.get(key, "") for key in KEYS[:3])
    if model.lower() == "off":
        return None, "disabled"
    if not (url and model and token):
        return None, "incomplete"
    parts = urlsplit(url)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1")):
        return None, "insecure-url"
    try:
        timeout = float(values.get("HIPPO_DECISION_MODEL_TIMEOUT_SECONDS") or DEFAULT_TIMEOUT_S)
    except ValueError:
        timeout = math.nan
    if not 0 < timeout <= MAX_TIMEOUT_S:
        return None, "invalid-timeout"
    projects = tuple(p.strip() for p in values.get("HIPPO_DECISION_MODEL_PROJECTS", "").split(",") if p.strip())
    return Settings(url, model, token, projects, values.get("HIPPO_DECISION_MODEL_DENY_TERMS", ""), timeout), None


def task_client_kwargs(environ: Mapping[str, str]) -> dict[str, str] | None:
    """task-memory 重排的連線參數：完全沒設定時才沿用 TYPESAFE_API_KEY（空 dict）；停用、設定無效或都沒有時回 None。"""
    settings, reason = load(environ)
    if settings is not None:
        return {"model": settings.model, "endpoint": settings.url, "token": settings.token}
    return {} if reason == "not-configured" and environ.get("TYPESAFE_API_KEY") else None


def status_line() -> str:
    settings, reason = load()
    if settings is None:
        return f"- decision model：未使用（{reason}），短清單採原本的排序"
    scope = ", ".join(settings.projects) or "無（HIPPO_DECISION_MODEL_PROJECTS 未設定，不會送出）"
    return f"- decision model：{settings.model} @ {urlsplit(settings.url).hostname}；專案：{scope}"


class _Fallback(Exception):
    """改用原本排序的原因。"""


def _score(requests: Mapping[str, dict], settings: Settings) -> tuple[dict[str, float], int]:
    """並行評分，總時間以 timeout_s 為上限。用 daemon thread：逾時的請求不得拖住 hook 結束。"""
    from paulsha_hippo import h2_bench

    done: queue.SimpleQueue = queue.SimpleQueue()

    def one(key: str, request: dict) -> None:
        try:
            body, _wall, _attempts = settings.client(max_attempts=1, timeout=settings.timeout_s).judge(request)
            done.put((key, *h2_bench.read_noul(body), None))
        except Exception as exc:  # noqa: BLE001 - 任何失敗都改用原本的排序
            done.put((key, 0.0, 0, getattr(exc, "kind", type(exc).__name__)))

    deadline = time.monotonic() + settings.timeout_s
    for key, request in requests.items():
        threading.Thread(target=one, args=(key, request), daemon=True).start()
    scores, tokens = {}, 0
    for _ in requests:
        try:
            key, value, used, error = done.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            raise _Fallback("timeout") from None
        if error:
            raise _Fallback(error)
        scores[key] = value
        tokens += used
    return scores, tokens


def rank(root: Path, *, tool: str, session_id: str, project: str, prompt: str,
         candidates: Sequence[Mapping[str, Any]], settings: Settings, keep: int) -> list[str] | None:
    """回傳前 MAX_CANDIDATES 則候選的新順序（slice_id）；不能用時回 None。每次都寫一筆收據。"""
    started = time.monotonic()
    pool = list(candidates)[:MAX_CANDIDATES]
    before = [str(c["slice_id"]) for c in pool]
    receipt: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(), "tool": tool, "session_id": session_id, "project": project,
        "model": settings.model, "status": "fallback", "reason": None, "before": before[:keep], "after": before[:keep],
        "scores": {}, "input_tokens": 0}
    order = None
    try:
        order, scores, tokens = _rank(root, project, prompt, pool, settings)
        receipt.update(status="applied", after=order[:keep], scores=scores, input_tokens=tokens)
    except _Fallback as exc:
        receipt["reason"] = str(exc)
    receipt["wall_ms"] = round((time.monotonic() - started) * 1000)
    try:
        from paulsha_hippo.push_shadow import _append_line

        _append_line(Path(root) / "runtime" / "ledger" / "decision_model.jsonl",
                     json.dumps(receipt, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 收據寫不進去不影響推薦
    return order


def _rank(root: Path, project: str, prompt: str, pool: list, settings: Settings) -> tuple[list[str], dict, int]:
    if not settings.allows(project):
        raise _Fallback("out-of-scope")
    from paulsha_hippo import h2_bench, h2_offline, shared_knowledge
    from paulsha_hippo.task_memory_payload import redact_secret_text
    from paulsha_hippo.task_memory_provider import _read_note

    deny: tuple[str, ...] = ()
    if settings.deny_terms:
        try:
            deny = h2_offline.load_deny_terms(Path(settings.deny_terms).expanduser())
        except (OSError, UnicodeDecodeError):
            deny = ()
        if not deny:
            raise _Fallback("deny-terms-unreadable")
    query = redact_secret_text(prompt).replace(str(Path.home()), "~")[:MAX_PROMPT_CHARS]
    if h2_offline.deny_scan(query, deny):
        raise _Fallback("blocked")
    cards, unreadable, shared = [], 0, shared_knowledge.shared_root(Path(root))
    for position, hit in enumerate(pool, start=1):
        try:
            note = _read_note(Path(root), hit, shared_root=shared)
            title, view = str(note["summary"]), note["content"].strip()[: h2_offline.BODY_VIEW_CHARS]
            blocked = bool(h2_offline.deny_scan(f"{title}\n{view}", deny))
        except Exception:  # noqa: BLE001 - 讀不到的筆記不送出，留在原位
            title, view, blocked, unreadable = "", "", True, unreadable + 1
        cards.append({"rank": position, "title": title, "body_view": view, "blocked": blocked})
    requests = {}
    for card in cards:
        if not card["blocked"]:
            request = h2_bench.build_noul_request({"title": "", "body": query}, card)
            request["questions"]["relevant"].update(instructions=INSTRUCTIONS, criteria=dict(CRITERIA))
            requests[h2_bench.cid(card)] = request
    if len(requests) < 2:
        raise _Fallback("notes-unreadable" if unreadable else "notes-blocked")
    scores, tokens = _score(requests, settings)
    ids = {h2_bench.cid(card): str(hit["slice_id"]) for card, hit in zip(cards, pool)}
    order = [ids[key] for key in h2_bench.slot_order({"candidates": cards}, scores)]
    return order, {ids[key]: value for key, value in scores.items()}, tokens
