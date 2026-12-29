"""
Janitor decision logic: decay and reactivation rules.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from paulsha_hippo.janitor.config import JanitorConfig
from paulsha_hippo.janitor.record_source import KnowledgeRecord

SCHEMA_VERSION = "1"
TTL_REEVALUATED = "ttl_reevaluated"
LINT_TITLE_UNTITLED = "title-untitled"
LINT_RAW_REMOTE_KEY = "raw-remote-key"

SourcePathCheck = Callable[[KnowledgeRecord], bool | None]
SourceCommitCheck = Callable[[KnowledgeRecord], bool | None]


def _default_source_path_exists(record: KnowledgeRecord) -> bool | None:
    """Default source path existence checker."""
    repo = record.provenance.get("repo")
    path = record.provenance.get("path")
    
    if not repo or not path:
        return None
    
    candidate = Path(repo) / path
    return candidate.exists()


def _parse_ts(value: str) -> datetime | None:
    """Parse ISO timestamp string to datetime."""
    try:
        # Replace Z with +00:00 for Python's fromisoformat
        normalized = value.replace('Z', '+00:00')
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed
    except (ValueError, AttributeError):
        return None


def _age_days(base: datetime, now: datetime) -> float:
    """Calculate age in days between base and now."""
    delta = now - base
    return delta.total_seconds() / 86400.0


def _ttl_base(
    record: KnowledgeRecord,
    lc_info: dict[str, Any],
    last_read_at: "str | None" = None,
    *,
    now: "datetime | None" = None,
) -> "tuple[datetime, str] | None":
    """Determine TTL base timestamp for a record and which input it came from.

    v5 requirement #9: ``max(captured_at, active_since_ts, valid last_read_at)``
    — a read only extends the retention clock of an already-active record
    (this is only ever called for active records; decayed records go through
    ``_decide_reactivation`` instead, so a read can never reactivate one).
    """
    captured_dt = _parse_ts(record.captured_at)
    if captured_dt is None:
        return None
    base_dt, source = captured_dt, "captured_at"

    # Anti-flap: if record is active and since_ts is newer, use that.
    # A ttl re-evaluation is not new evidence, so it keeps the original date.
    state = lc_info.get("state", "active")
    if state == "active" and lc_info.get("reason") != TTL_REEVALUATED:
        since_ts = lc_info.get("since_ts")
        if since_ts:
            since_dt = _parse_ts(since_ts)
            if since_dt and since_dt > base_dt:
                base_dt, source = since_dt, "active_since_ts"

    if last_read_at:
        read_dt = _parse_ts(last_read_at)
        if read_dt and (now is None or read_dt <= now) and read_dt > base_dt:
            base_dt, source = read_dt, "last_read_at"

    return base_dt, source


def _decide_decay(
    record: KnowledgeRecord,
    superseded_by: dict[str, str],
    config: JanitorConfig,
    now: datetime,
    lc_info: dict[str, Any],
    source_path_exists: SourcePathCheck,
    last_read_at: "str | None" = None,
    source_commit_exists: "SourceCommitCheck | None" = None,
    last_opened: "datetime | None" = None,
) -> dict[str, Any] | None:
    """Decide if record should decay.

    TTL counts back from ``last_opened`` (when the record's project was last
    opened), so notes of an idle project do not expire.

    v5 requirement #9: ``superseded``/``source_invalid`` stay strictly higher
    priority than ``ttl_expired`` (checked first, unconditionally on
    ``last_read_at``) so a read can never keep an otherwise-superseded or
    source-invalid record active.
    """
    # Priority 1: superseded
    if config.decay_superseded and record.record_id in superseded_by:
        return {
            "reason": "superseded",
            "detail": {"superseded_by": superseded_by[record.record_id]}
        }

    # Priority 2: source_invalid (path)
    if config.check_provenance_path:
        path_result = source_path_exists(record)
        if path_result is False:  # Only definite False triggers decay
            return {
                "reason": "source_invalid",
                "detail": {"check": "provenance_path"}
            }

    # Priority 2: source_invalid (commit) — behind the flag; only a definite
    # False (dangling commit in a resolvable repo) triggers decay, never an
    # unknown result (missing checker, unresolvable repo, `_unknown` commit).
    if config.check_provenance_commit and source_commit_exists is not None and source_commit_exists(record) is False:
        return {
            "reason": "source_invalid",
            "detail": {"check": "provenance_commit"}
        }

    # Priority 3: ttl_expired
    ttl_result = _ttl_base(record, lc_info, last_read_at, now=now)
    if ttl_result is None:
        return None
    ttl_base, ttl_source = ttl_result

    # Determine threshold
    threshold = config.default_decay_age_days

    last_opened = last_opened or now
    age = _age_days(ttl_base, last_opened)
    if age > threshold:
        return {
            "reason": "ttl_expired",
            "detail": {
                "age_days": age,
                "threshold_days": threshold,
                "ttl_base": ttl_base.isoformat(),
                "project_last_opened": last_opened.isoformat(),
                "source": ttl_source,
            }
        }

    return None


def _decide_reactivation(
    record: KnowledgeRecord,
    import_index: dict[str, list[dict[str, str]]],
    lc_info: dict[str, Any],
) -> dict[str, Any] | None:
    """Decide if decayed record should reactivate."""
    state = lc_info.get("state", "active")
    if state != "decayed":
        return None
    
    decay_since = lc_info.get("since_ts")
    decay_dt = _parse_ts(decay_since)
    if decay_dt is None:
        return None
    
    # Unknown source keys don't reactivate
    source_key = record.source_key
    if source_key.endswith(":_unknown") or source_key.startswith("_unknown"):
        return None
    
    # Check for reimport events
    events = import_index.get(source_key, [])
    if not isinstance(events, list):
        return None
    
    # Find latest event after decay
    latest = None
    latest_dt = None
    for event in events:
        if not isinstance(event, dict):
            continue
        recorded_at = event.get("recorded_at", "")
        recorded_dt = _parse_ts(recorded_at)
        if recorded_dt and recorded_dt > decay_dt:
            if latest is None or latest_dt is None or recorded_dt > latest_dt:
                latest = event
                latest_dt = recorded_dt
    
    if latest is None:
        return None
    
    return {
        "reason": "reimport",
        "detail": {
            "import_status": latest.get("status", ""),
            "import_ts": latest["recorded_at"]
        }
    }


def _project_last_opened(
    records: list[KnowledgeRecord], captured: "dict[str, str] | None", now: datetime
) -> dict[str, datetime]:
    """每個專案最後一次開啟的時間：本機 session 紀錄與該專案最新筆記取較晚者。

    其他電腦的 session 不在本機帳本，只能從同步過來的筆記得知。未來時間不採計。
    """
    result: dict[str, datetime] = {}
    for project, ts in [*(captured or {}).items(), *((r.project, r.captured_at) for r in records)]:
        opened = _parse_ts(ts)
        if opened and opened <= now and (project not in result or opened > result[project]):
            result[project] = opened
    return result


def _decayed_event(
    record: KnowledgeRecord,
    decision: dict[str, Any],
    now_str: str,
    config_hash: str
) -> dict[str, Any]:
    """Build decayed event."""
    return {
        "schema_version": SCHEMA_VERSION,
        "event_type": "decayed",
        "record_id": record.record_id,
        "ts": now_str,
        "reason": decision["reason"],
        "detail": decision.get("detail", {}),
        "original_ref": {
            "slice_id": record.record_id,
            "source_key": record.source_key,
            "provenance": dict(record.provenance)
        },
        "janitor_config_hash": config_hash
    }


def _reactivation_event(
    record: KnowledgeRecord,
    decision: dict[str, Any],
    now_str: str,
    config_hash: str
) -> dict[str, Any]:
    """Build reactivation event."""
    return {
        "schema_version": SCHEMA_VERSION,
        "event_type": "reactivation",
        "record_id": record.record_id,
        "ts": now_str,
        "reason": decision["reason"],
        "agent_ref": record.source_key,
        "detail": decision.get("detail", {}),
        "janitor_config_hash": config_hash
    }


def plan_scan(
    records: list[KnowledgeRecord],
    import_index: dict[str, list[dict[str, str]]],
    lc_state: dict[str, dict[str, str]],
    config: JanitorConfig,
    now: str,
    config_hash: str,
    source_path_exists: SourcePathCheck = _default_source_path_exists,
    last_read_map: "dict[str, str] | None" = None,
    source_commit_exists: "SourceCommitCheck | None" = None,
    project_last_opened: "dict[str, str] | None" = None,
) -> list[dict[str, Any]]:
    """
    Plan decay/reactivation events for records.

    Pure function that evaluates all records and returns event list.

    Args:
        records: List of knowledge records to evaluate
        import_index: Mapping of source_key -> list of import events
        lc_state: Lifecycle state mapping record_id -> {state, since_ts, reason}
        config: Janitor configuration
        now: Current timestamp string (ISO format)
        config_hash: Hash of janitor config
        source_path_exists: Callable to check if source path exists
        last_read_map: record_id -> ISO ``last_read_at`` (v5 requirement #9);
            only consulted for currently-active records, so a read can never
            reactivate an already-decayed record.
        source_commit_exists: Callable to check if the recorded provenance
            commit still exists (``check_provenance_commit``); ``None`` (no
            checker) or an unknown result never decays a record.
        project_last_opened: project -> ISO time of its last captured session;
            ``None`` means unknown, in which case expired records are not re-evaluated.

    Returns:
        List of event dictionaries (decayed or reactivation)
    """
    last_read_map = last_read_map or {}
    # Parse now with fallback
    now_dt = _parse_ts(now)
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)
    
    # Sort records for determinism
    sorted_records = sorted(records, key=lambda r: r.record_id)

    # Build superseded_by index
    superseded_by: dict[str, str] = {}
    for record in sorted_records:
        for old_id in record.supersedes:
            if old_id == record.record_id:
                continue
            if old_id not in superseded_by:
                superseded_by[old_id] = record.record_id
    
    last_opened = _project_last_opened(records, project_last_opened, now_dt)
    events: list[dict[str, Any]] = []
    
    for record in sorted_records:
        lc_info = lc_state.get(record.record_id, {})
        if not isinstance(lc_info, dict):
            lc_info = {}
        state = lc_info.get("state", "active")
        
        if state == "active":
            # Evaluate decay
            last_read_at = last_read_map.get(record.record_id)
            decision = _decide_decay(
                record, superseded_by, config, now_dt, lc_info, source_path_exists, last_read_at,
                source_commit_exists, last_opened.get(record.project),
            )
            if decision:
                events.append(_decayed_event(record, decision, now, config_hash))
        else:
            # Evaluate reactivation
            decision = _decide_reactivation(record, import_index, lc_info)
            reevaluate = (decision is None and project_last_opened is not None
                          and state == "decayed" and lc_info.get("reason") == "ttl_expired")
            if decision or reevaluate:
                # 以原本的日期重算；不帶讀取紀錄：讀取不能讓筆記恢復。
                expired = _decide_decay(record, superseded_by, config, now_dt, {}, source_path_exists, None,
                                        source_commit_exists, last_opened.get(record.project))
                if reevaluate and expired is None:
                    decision = {"reason": TTL_REEVALUATED,
                                "detail": {"threshold_days": config.default_decay_age_days}}
                elif expired and expired["reason"] != "ttl_expired":
                    decision = None  # 被取代或來源失效：恢復後下一輪又會淡出
            if decision:
                events.append(_reactivation_event(record, decision, now, config_hash))
    
    return events


def plan_lint(records: list[KnowledgeRecord]) -> list[dict[str, Any]]:
    """Return advisory lint findings for hygiene issues in knowledge records."""
    findings: list[dict[str, Any]] = []
    for record in sorted(records, key=lambda item: item.record_id):
        if record.title == "untitled":
            findings.append(
                {
                    "rule": LINT_TITLE_UNTITLED,
                    "record_id": record.record_id,
                    "path": str(record.path),
                    "project": record.project,
                }
            )
        # Remote-form project IDs are canonical metadata.  Filesystem placement
        # uses a separate collision-resistant directory key, so a slash in the
        # project ID is not itself a hygiene defect.  Keep the legacy
        # raw_remote_key summary field for schema compatibility, but do not emit
        # false-positive findings for valid rich IDs.
    return findings
