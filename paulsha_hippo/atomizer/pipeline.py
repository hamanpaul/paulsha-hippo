from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..agent_profiles import AgentRunResult
from ..ledger import processing, relations
from ..moc import fm_cache
from ..moc.frontmatter_io import load_yaml
from ..noise import DocCorpus, classify_noise, episodic_reason
from ..paths import open_beneath
from ..topic import canonical_title as _canonical_title, recency_key as _recency_key
from . import slice_frontmatter, splitter
from .config import AtomizerConfig, is_safe_path_component, project_directory_key, sanitize_project_component
from .llm_promoter import LLMPromoter, PromoteError
from .promoter import IdentityPromoter, Promoter
from .splitter import Fragment

LOGGER = logging.getLogger(__name__)
_ATOMIZER_INBOX_FILE_MAX_BYTES = 64 * 1024 * 1024
# park evidence 的 attempts_detail.stderr_tail 上限（issue #69 子項 A）。router
# 已在建構 AgentRunResult 時以 sanitize_stderr 套用 500 字元上限；這裡再用既有的
# secret-redaction 錯誤文字淨化（sanitize_error_text）覆蓋一次並以本上限截斷。
# 兩層都遵循「redaction 先於截斷」的契約：sanitize_stderr 本身已在其 500 字元
# 截斷之前先套用 baseline secret redaction（Codex 複驗 BLOCKING 修復——先前
# 「先截斷才 redact」會把跨邊界的 secret 腰斬成殘片致比對失配），本函式在此
# 之上再覆蓋一次、以本上限截斷，是 park evidence 落盤前的第二層 choke point，
# 但不再是唯一防線；即使上游意外沒截夠短，這裡的 redact-先於-截斷仍會擋下。
_ATTEMPTS_DETAIL_STDERR_LIMIT = 2000


def _parse_frontmatter(text: str) -> tuple[Mapping[str, Any] | None, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
    try:
        end = lines.index("---", 1)
    except ValueError:
        return None, text
    block = "\n".join(lines[1:end])
    body = "\n".join(lines[end + 1:])
    try:
        import yaml  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        return None, body
    try:
        data = load_yaml(block)
    except yaml.YAMLError:
        # Malformed frontmatter: return the unparseable sentinel so the caller skips
        # this one doc (recording a warning) instead of aborting the atomize pass (#139).
        return None, body
    if not isinstance(data, dict):
        return None, body
    return data, body


def _month(captured_at: str, now: str) -> str:
    base = captured_at if captured_at[:7].count("-") == 1 else now
    return base[:7] if len(base) >= 7 else now[:7]


def _raw_session_docs(memory_root: Path) -> list[Path]:
    inbox = memory_root / "inbox"
    slices_dir = inbox / "_slices"
    docs: list[Path] = []
    for path in fm_cache.note_paths(inbox):
        if slices_dir in path.parents:
            continue
        docs.append(path)
    return docs


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _move(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))


def _quarantine_inbox_document(
    memory_root: Path,
    path: Path,
    raw_bytes: bytes,
    *,
    reason: str,
    now: str,
    config_hash: str,
) -> str:
    """Preserve one poison inbox document and make the quarantine terminal."""
    digest = hashlib.sha256(raw_bytes).hexdigest()
    root = memory_root / "runtime" / "quarantine" / "inbox"
    destination = root / f"{path.stem}--{digest[:16]}{path.suffix or '.md'}"
    evidence = destination.with_suffix(destination.suffix + ".json")
    if not destination.exists():
        root.mkdir(parents=True, exist_ok=True)
        _move(path, destination)
        _atomic_write(
            evidence,
            json.dumps(
                {
                    "schema_version": "1",
                    "hash": digest,
                    "reason": reason,
                    "source_path": str(path.relative_to(memory_root)),
                    "detected_at": now,
                },
                sort_keys=True,
            )
            + "\n",
        )
    processing.append_state(
        memory_root,
        session_key=f"quarantine:{digest}",
        state="quarantined",
        now=now,
        config_hash=config_hash,
        quarantine_path=str(destination.relative_to(memory_root)),
        quarantine_reason=reason,
        source_hash=digest,
    )
    return str(destination.relative_to(memory_root))


def _archive_fragments(memory_root: Path, fragment_paths: list[Path], now: str) -> None:
    for frag_path in sorted(set(fragment_paths), key=lambda path: path.name):
        if not frag_path.exists():
            continue
        dst = memory_root / "archive" / "fragments" / _month("", now) / frag_path.name
        if dst.is_file():
            incoming = frag_path.read_bytes()
            if dst.read_bytes() == incoming:
                frag_path.unlink()
                continue
            digest = hashlib.sha256(incoming).hexdigest()[:12]
            dst = dst.with_name(f"{dst.stem}--{digest}{dst.suffix}")
        _move(frag_path, dst)


def _discard_no_findings_inputs(
    memory_root: Path, session_key: str, fragment_paths: list[Path], source_inbox_hash: object
) -> None:
    """刪除沒有產出筆記的這次輸入：fragment 與 split 時封存的 session 文件。

    封存文件以內容雜湊比對，同 session 先前寫成筆記的封存不會被刪。raw capture
    仍在 `archive/queue`。
    """
    for frag_path in set(fragment_paths):
        frag_path.unlink(missing_ok=True)
    if not isinstance(source_inbox_hash, str):
        return
    stem = session_key.replace(":", "__", 1)
    names = (f"{stem}.md", f"{stem}--{source_inbox_hash[:12]}.md")
    root = memory_root.resolve()
    for month in (root / "archive" / "sessions").glob("*"):
        try:
            month_fd = open_beneath(root, month.relative_to(root))
        except OSError:  # 任一層是 symlink：不跟隨，也就不會刪到 archive 之外
            continue
        try:
            for name in names:
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=month_fd)
                    with os.fdopen(fd, "rb") as handle:
                        digest = hashlib.sha256(handle.read()).hexdigest()
                except OSError:
                    continue
                if digest == source_inbox_hash:
                    os.unlink(name, dir_fd=month_fd)
        finally:
            os.close(month_fd)


def _cache_path(memory_root: Path, cache_key: str) -> Path | None:
    if not LLMPromoter.is_valid_cache_key(cache_key):
        return None
    cache_root = (memory_root / "runtime" / "cache" / "atomize").resolve()
    candidate = (cache_root / f"{cache_key}.json").resolve()
    if candidate.parent != cache_root:
        return None
    return candidate


def _clear_cache_key(memory_root: Path, cache_key: str | None) -> None:
    if not cache_key:
        return
    candidate = _cache_path(memory_root, cache_key)
    if candidate is None:
        return
    try:
        candidate.unlink()
    except FileNotFoundError:
        return


def _retry_counter_path(memory_root: Path, cache_key: str) -> Path | None:
    if not LLMPromoter.is_valid_cache_key(cache_key):
        return None
    cache_root = (memory_root / "runtime" / "cache" / "atomize").resolve()
    candidate = (cache_root / f"{cache_key}.retries").resolve()
    if candidate.parent != cache_root:
        return None
    return candidate


def _clear_retry_counter(memory_root: Path, cache_key: str | None) -> None:
    if not cache_key:
        return
    counter = _retry_counter_path(memory_root, cache_key)
    if counter is None:
        return
    try:
        counter.unlink()
    except FileNotFoundError:
        return


_FAILED_EVIDENCE_DIRNAME = "_failed"


def _failed_evidence_path(memory_root: Path, session_key: str) -> Path:
    agent, _, session = session_key.partition(":")
    return (memory_root / "runtime" / "queue" / _FAILED_EVIDENCE_DIRNAME
            / f"{agent}__{session}.json")


def _read_attempts(counter: Path) -> int:
    try:
        return int(counter.read_text(encoding="utf-8").strip() or "0")
    except (FileNotFoundError, OSError, ValueError):
        return 0


def _attempt_failure_kind(category: str | None, exit_code: int | None) -> str:
    """Map one router attempt's bounded diagnostics to a park-evidence failure_kind.

    ``timeout``／``empty_output``／``invalid_output``／``ineligible``／``budget``
    already carry an unambiguous router category and are passed through
    unchanged. ``ineligible`` (profile enabled but not currently runnable, e.g.
    missing executable) and ``budget`` (session deadline／call budget
    exhausted) are router-internal classifications that never spawn a
    subprocess——``exit_code`` is always ``None`` for them——so fallback-mapping
    them would mislabel a routing decision as a subprocess decode failure. A
    nonzero exit code that fell through those (e.g. a bare ``process``
    category) is a genuine ``nonzero_exit``. Anything left——no exit code and
    no specific category (missing executable races, subprocess-level decode
    failures)——has no exit-code signal at all and is reported as
    ``decode_error`` so it stays distinguishable from a clean nonzero exit.
    """
    if category in {"timeout", "empty_output", "invalid_output", "ineligible", "budget"}:
        return category
    if exit_code is not None and exit_code != 0:
        return "nonzero_exit"
    return "decode_error"


def _attempts_detail_from_attempts(
    attempts: Sequence[AgentRunResult],
) -> list[dict[str, Any]]:
    """Project bounded per-attempt subprocess evidence for a parked session.

    Reuses the same per-attempt data the external agent runner layer already
    captures for ``distiller.attempts`` (issue #69 子項 A：這批資料本來就存在，
    只是 park 路徑先前沒有讀取）。Successful attempts (``failure_category is
    None``) are skipped: they never reach a parked session on their own.
    """
    detail: list[dict[str, Any]] = []
    for attempt in attempts:
        category = getattr(attempt, "failure_category", None)
        if category is None:
            continue
        detail.append(
            {
                "profile_id": attempt.profile_id,
                "exit_code": attempt.exit_code,
                "duration_seconds": round(float(attempt.elapsed_seconds), 6),
                "stderr_tail": processing.sanitize_error_text(
                    attempt.stderr, limit=_ATTEMPTS_DETAIL_STDERR_LIMIT
                ),
                "stdout_bytes": int(getattr(attempt, "output_bytes", 0) or 0),
                "failure_kind": _attempt_failure_kind(category, attempt.exit_code),
            }
        )
    return detail


def _park_session(memory_root: Path, *, session_key: str, category: str, attempts: int,
                  cache_key: str, error_text: str, now: str, config_hash: str,
                  last_output_excerpt: str = "",
                  attempts_detail: Sequence[Mapping[str, Any]] | None = None) -> None:
    """parked 終態：證據落盤 → 淘汰毒快取＋sidecar（保留 split fragments）→ 記 ledger。

    ledger append 放最後當 commit point：中途 crash 只會多一次 bounded 重試（fail-open），
    不會留下「已 parked 但毒快取還在」的半套狀態。

    去敏是本函式的職責（單一 choke point）。模型 stdout 可能完整回顯 private
    prompt，因此只落 bytes/hash，不保存可逆 excerpt；error 仍 fail-closed redaction。
    """
    error_text = processing.sanitize_error_text(error_text)
    cache_path = _cache_path(memory_root, cache_key)
    excerpt = last_output_excerpt
    if cache_path is not None and cache_path.exists():
        try:
            excerpt = cache_path.read_text(encoding="utf-8") or excerpt
        except (OSError, UnicodeError):
            excerpt = ""
    output_bytes = excerpt.encode("utf-8", errors="replace")
    evidence = {
        "session_key": session_key,
        "failure_category": category,
        "attempts": attempts,
        "cache_key": cache_key,
        "error": error_text,
        "ts": now,
        "last_output_bytes": len(output_bytes),
        "last_output_sha256": hashlib.sha256(output_bytes).hexdigest(),
        "attempts_detail": [dict(item) for item in (attempts_detail or ())],
    }
    _atomic_write(
        _failed_evidence_path(memory_root, session_key),
        json.dumps(evidence, ensure_ascii=False, sort_keys=True) + "\n",
    )
    _clear_cache_key(memory_root, cache_key)
    _clear_retry_counter(memory_root, cache_key)
    processing.append_state(
        memory_root,
        session_key=session_key,
        state="parked",
        now=now,
        config_hash=config_hash,
        failure_category=category,
        attempts=attempts,
        cache_key=cache_key,
        error=error_text,
    )


def _cache_files_by_session(memory_root: Path) -> dict[str, list[str]]:
    """session_key -> 遺留在 cache 目錄的所有 cache_key 變體（`.json`／`.retries`，排序）。

    初始化失敗路徑（park_split_sessions）拿不到 promoter、無法重算 cache_key，
    只能從磁碟殘留反推。以 rpartition 還原 session_key 精確歸戶，不會讓
    `claude:a` 撈到 `claude:a__b` 的 sidecar。
    """
    result: dict[str, set[str]] = {}
    cache_root = memory_root / "runtime" / "cache" / "atomize"
    for path in cache_root.iterdir() if cache_root.is_dir() else ():
        if path.suffix in {".json", ".retries"} and LLMPromoter.is_valid_cache_key(path.stem):
            result.setdefault(path.stem.rpartition("__")[0], set()).add(path.stem)
    return {key: sorted(values) for key, values in result.items()}


def park_split_sessions(memory_root: Path, *, error_text: str, now: str,
                        config_hash: str,
                        category: str = "backend_unavailable") -> list[str]:
    """#15 失敗鏈：atomizer 初始化即失敗（config 無效／promoter 建構失敗）時，
    把 eligible（state == split）sessions 立即 park（含證據落盤）。

    spec 契約「config 無效立即 parked」——否則 pending session 卡在 split、
    無 failure category／evidence，timer 每輪重複整輪失敗。回傳被 park 的
    session keys（排序後，決定性）。

    spec §3.1「進 parked 即淘汰 LLM output cache＋retry sidecar」對任何進入
    路徑無條件成立：本路徑從磁碟殘留反推真實 cache_key／attempts 落證據
    （取 attempts 最大的變體為主），並清除該 session 的「所有」sidecar 變體
    ——否則 requeue 後會繼承過期 retry 計數（殘留 attempts=5 時再 1 次失敗
    即重新 park），且 parked 證據的 cache_key／attempts 欄位失真。
    """
    parked: list[str] = []
    residual_keys = _cache_files_by_session(memory_root)
    for session_key, state in sorted(processing.fold_states(memory_root).items()):
        if state != "split":
            continue
        agent, _, session = session_key.partition(":")
        if not all(is_safe_path_component(value) for value in (agent, session)):
            continue
        residual = residual_keys.get(session_key, [])
        cache_key = ""
        attempts = 0
        for candidate in residual:
            counter = _retry_counter_path(memory_root, candidate)
            candidate_attempts = _read_attempts(counter) if counter is not None else 0
            if not cache_key or candidate_attempts > attempts:
                cache_key, attempts = candidate, candidate_attempts
        for candidate in residual:
            if candidate == cache_key:
                continue  # 主變體交給 _park_session（先讀 excerpt 證據再清）
            _clear_cache_key(memory_root, candidate)
            _clear_retry_counter(memory_root, candidate)
        _park_session(
            memory_root, session_key=session_key, category=category,
            attempts=attempts, cache_key=cache_key, error_text=error_text,
            now=now, config_hash=config_hash,
        )
        parked.append(session_key)
    return parked


def _handle_promote_failure(
    memory_root: Path,
    promoter: Promoter,
    fragments: list[Fragment],
    exc: "PromoteError",
    *,
    session_key: str,
    now: str,
    config_hash: str,
) -> tuple[str, bool]:
    """Park a failed LLM chunk after its bounded in-call retry budget is exhausted.

    `LLMPromoter` owns the exact per-chunk attempt budget.  Retrying the same split
    again on later scheduler runs would silently exceed that contract, so every
    exhausted LLM failure is terminal until an explicit `hippo requeue`.  Non-LLM
    promoters retain the legacy left-in-split behavior.
    """
    if not isinstance(promoter, LLMPromoter) or not fragments:
        return "", False
    category = getattr(exc, "category", "invalid_output")
    if category not in processing.PARKED_FAILURE_CATEGORIES:
        category = "invalid_output"
    error_text = processing.sanitize_error_text(str(exc))
    cache_key = promoter._bound_cache_key_for_fragments(fragments)
    counter = _retry_counter_path(memory_root, cache_key)
    if counter is None:
        return "", False
    attempts = int(getattr(exc, "attempts", 0))
    attempts_detail = _attempts_detail_from_attempts(promoter.router_attempts())
    promoter.clear_last_chunk_caches()
    promoter.clear_cache_for_fragments(fragments)
    _park_session(
        memory_root,
        session_key=session_key,
        category=category,
        attempts=attempts,
        cache_key=cache_key,
        error_text=error_text,
        now=now,
        config_hash=config_hash,
        last_output_excerpt=str(getattr(promoter, "last_raw_output", "")),
        attempts_detail=attempts_detail,
    )
    return f" (parked: {category} after {attempts} bounded chunk attempt(s))", True


def _promoter_metadata(promoter: Promoter) -> dict[str, Any]:
    if isinstance(promoter, IdentityPromoter):
        return {"promoter": "identity"}
    if isinstance(promoter, LLMPromoter):
        skill_text = getattr(promoter, "_skill", "")
        metadata: dict[str, Any] = {
            "promoter": "llm",
            "model": str(getattr(promoter, "_model", "unknown")),
            "skill_hash": hashlib.sha256(skill_text.encode("utf-8")).hexdigest(),
        }
        provenance = getattr(promoter, "last_provenance", None)
        if isinstance(provenance, dict):
            metadata["distiller"] = dict(provenance)
        return metadata
    return {}


def _dropped_findings(promoter: Promoter) -> list[dict[str, Any]]:
    """標題不合格而未發布的 findings；標題是模型輸出，落 ledger 前一律去敏並限長。"""
    return [
        {
            **item,
            "title": processing.sanitize_error_text(item["title"]),
            "repaired_title": processing.sanitize_error_text(item["repaired_title"]),
        }
        for item in getattr(promoter, "dropped_findings", ())
    ]


def _fragment_refs_for_slice(
    slice_: slice_frontmatter.Slice,
    fragments_by_index: dict[int, tuple[Path, Fragment]],
    fragments_by_ref: dict[str, tuple[Path, Fragment]],
) -> list[tuple[Path, Fragment]]:
    source_fragments = slice_.frontmatter.get("source_fragments")
    if isinstance(source_fragments, list) and source_fragments:
        return [fragments_by_index[int(index)] for index in source_fragments]

    fragment_ref = slice_.frontmatter.get("fragment_ref")
    if isinstance(fragment_ref, str) and fragment_ref:
        return [fragments_by_ref[fragment_ref]]

    raise KeyError(f"slice {slice_.slice_id} is missing source fragment references")


def _prepare_slice_writes(
    promoted: list[slice_frontmatter.Slice],
    *,
    fragments_by_index: dict[int, tuple[Path, Fragment]],
    fragments_by_ref: dict[str, tuple[Path, Fragment]],
) -> list[tuple[slice_frontmatter.Slice, list[tuple[Path, Fragment]]]]:
    prepared: list[tuple[slice_frontmatter.Slice, list[tuple[Path, Fragment]]]] = []
    for slice_ in promoted:
        prepared.append(
            (
                slice_,
                _fragment_refs_for_slice(slice_, fragments_by_index, fragments_by_ref),
            )
        )
    return prepared


def _knowledge_path_for(memory_root: Path, project: str, slice_id: str) -> Path:
    keys = [project_directory_key(str(project))]
    legacy_key = sanitize_project_component(str(project))
    if legacy_key not in keys:
        keys.append(legacy_key)
    for key in keys:
        project_dir = memory_root / "knowledge" / key
        if project_dir.exists():
            named = [name for name in os.listdir(project_dir) if name.endswith(f"--{slice_id}.md")]
            if named:
                return project_dir / min(named)
            legacy = project_dir / f"{slice_id}.md"
            if legacy.exists():
                return legacy
    return memory_root / "knowledge" / keys[0] / f"{slice_id}.md"


def _semantic_edge_specs(
    slice_: slice_frontmatter.Slice,
    *,
    title_to_slice_id: dict[str, str],
    warnings: list[str],
) -> list[dict[str, str]]:
    specs: list[dict[str, str]] = []
    for relation in slice_.relations:
        relation_type = relation["type"]
        if relation_type == "relates_to":
            target_title = str(relation["target_title"])
            target_slice_id = title_to_slice_id.get(target_title)
            if target_slice_id is None:
                warnings.append(
                    f"slice:{slice_.slice_id}: relates_to target_title {target_title!r} not found; edge skipped"
                )
                continue
            specs.append(
                {
                    "type": "relates_to",
                    "from": f"slice:{slice_.slice_id}",
                    "to": f"slice:{target_slice_id}",
                }
            )
        elif relation_type == "mentions":
            specs.append(
                {
                    "type": "mentions",
                    "from": f"slice:{slice_.slice_id}",
                    "to": f"entity:{relation['entity']}",
                }
            )
    return specs


def _fsync_parent(path: Path) -> None:
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _publish_session(
    memory_root: Path,
    *,
    session_key: str,
    accepted_writes: list[
        tuple[slice_frontmatter.Slice, list[tuple[Path, Fragment]]]
    ],
    title_to_slice_id: dict[str, str],
    now: str,
    config_hash: str,
    warnings: list[str],
    processing_extra: Mapping[str, Any] | None = None,
    run_id: str | None = None,
) -> str:
    """Stage every accepted atom, then materialize one idempotent publication.

    Slice IDs are content-derived.  An existing target must therefore be byte-identical;
    a collision fails closed instead of overwriting another publication.  The relation
    set is appended under one lock and a deterministic journal makes a process crash
    replayable while the processing state remains `split`.
    """
    rendered_rows: list[tuple[Path, bytes, slice_frontmatter.Slice, list[tuple[Path, Fragment]]]] = []
    identity = []
    for slice_, _ in accepted_writes:
        rendered = slice_frontmatter.render(slice_).encode("utf-8")
        identity.append((slice_.slice_id, hashlib.sha256(rendered).hexdigest()))
    publication_id = hashlib.sha256(
        json.dumps(
            {"session": session_key, "config": config_hash, "slices": identity},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    edge_specs: list[dict[str, str]] = []
    for slice_, referenced_fragments in accepted_writes:
        for frag_path, _ in referenced_fragments:
            edge_specs.append(
                {
                    "type": "promoted_to",
                    "from": f"fragment:{frag_path.stem}",
                    "to": f"slice:{slice_.slice_id}",
                }
            )
        edge_specs.append(
            {
                "type": "distilled_from",
                "from": f"slice:{slice_.slice_id}",
                "to": f"session:{session_key}",
            }
        )
        for predecessor in slice_.frontmatter.get("supersedes", []):
            edge_specs.append(
                {
                    "type": "supersedes",
                    "from": f"slice:{slice_.slice_id}",
                    "to": f"slice:{predecessor}",
                }
            )
        edge_specs.extend(
            _semantic_edge_specs(
                slice_, title_to_slice_id=title_to_slice_id, warnings=warnings
            )
        )
    from .publication import PublicationItem, PublicationTransaction

    for slice_, referenced_fragments in accepted_writes:
        frontmatter = dict(slice_.frontmatter)
        frontmatter["publication_id"] = publication_id
        published_slice = replace(slice_, frontmatter=frontmatter)
        target = _knowledge_path_for(
            memory_root,
            str(frontmatter["project"]),
            published_slice.slice_id,
        )
        rendered = slice_frontmatter.render(published_slice).encode("utf-8")
        # Slice IDs are immutable content identities, while publication IDs are
        # session-transaction identities.  A re-import that publishes one new
        # atom must not rewrite unchanged sibling atoms merely because their
        # transaction marker changed.  Reuse an existing byte-identical body
        # and checksum, preserving the original publication marker/provenance.
        if target.is_file():
            try:
                existing_fm, existing_body = _parse_frontmatter(
                    target.read_text(encoding="utf-8")
                )
            except (OSError, UnicodeError):
                existing_fm, existing_body = None, ""
            if (
                isinstance(existing_fm, Mapping)
                and existing_fm.get("slice_id") == published_slice.slice_id
                and existing_fm.get("checksum") == frontmatter.get("checksum")
                and existing_body == published_slice.body
            ):
                rendered = target.read_bytes()
        rendered_rows.append((target, rendered, published_slice, referenced_fragments))

    transaction = PublicationTransaction(
        memory_root,
        publication_id=publication_id,
        session_key=session_key,
        now=now,
        config_hash=config_hash,
    )
    transaction.prepare(
        [PublicationItem(slice_id=slice_.slice_id, target=target, data=rendered)
         for target, rendered, slice_, _ in rendered_rows],
        edge_specs,
        processing_extra={
            **dict(processing_extra or {}),
            **({"run_id": run_id} if run_id else {}),
        },
    )
    transaction.commit()
    return publication_id


def _has_unsupported_semantic_relations(promoted: list[slice_frontmatter.Slice]) -> str | None:
    for slice_ in promoted:
        for relation in slice_.relations:
            relation_type = relation.get("type") if isinstance(relation, Mapping) else None
            if relation_type not in {"relates_to", "mentions"}:
                return f"slice {slice_.slice_id} has unsupported semantic relation type: {relation_type!r}"
    return None


def _existing_names(item: Mapping[str, Any]) -> set[str]:
    """既存 note 的 canonical 名稱集合（title / atom_title / aliases），空值不算名字。

    只認這個 note 自己的「主題名」：``title``/``atom_title`` 是同一個名字的兩個
    欄位，``aliases`` 是它公開承認的別名。刻意不含 ``session_title``——那是來源
    session 的標題，不是這則原子筆記的主題名，納入會讓「剛好出自同名 session」
    的兩則不同主題誤判為前後版本。
    """
    candidates = [item.get("title"), item.get("atom_title")]
    candidates.extend(a for a in (item.get("aliases") or []) if isinstance(a, str))
    return {name for name in (_canonical_title(c) for c in candidates) if name}


def _attach_unambiguous_supersedes(
    memory_root: Path,
    promoted: list[slice_frontmatter.Slice],
) -> list[slice_frontmatter.Slice]:
    """Link a changed body only when project and canonical title/alias agree.

    Zero or multiple matches are intentionally left parallel for manual review.

    fix 2b (#136)：舊條件多要求 ``distilled_from`` 相等，等於只有「同一場 session
    重蒸」才連得上前身；跨 session 蒸出的更新版永遠與舊版平行存在，janitor 的
    ``decay_superseded`` 因此從未對它們觸發。這裡拿掉 ``distilled_from`` 條件，
    改用 ``topic.canonical_title``（含 aliases）比對，並要求前身的 ``captured_at``
    不晚於新 slice——時間單調保證不會回頭連到更新的 note、也不會成環。時間比較走
    ``topic.recency_key`` 而不是字串序：既存 note 的 captured_at 混用 ``Z``、
    ``+08:00`` 與 fragment YAML round-trip 後的 ``2026-05-31 00:00:00+00:00``，
    字串序會把 ``07:00:00+08:00`` 判成晚於 ``00:00:00Z``，合法前身因此漏連。

    專案要求嚴格相等；``projects.yaml`` 的 ``families:`` 不影響這裡。
    """
    def slice_title(frontmatter: Mapping[str, Any]) -> str:
        key = "atom_title" if frontmatter.get("atom_title") else "session_title"
        return _canonical_title(frontmatter.get(key))

    # 只掃一次，且只留下標題對得上的既存筆記；整庫 frontmatter 不常駐記憶體。
    projects = [slice_.frontmatter.get("project") for slice_ in promoted]
    titles = {slice_title(slice_.frontmatter) for slice_ in promoted} - {""}
    existing: list[tuple[Mapping[str, Any], set[str]]] = []
    knowledge = memory_root / "knowledge"
    if knowledge.is_dir():
        for path in fm_cache.note_paths(knowledge):
            frontmatter = fm_cache.get(path)
            if frontmatter is None:
                try:
                    frontmatter, _ = _parse_frontmatter(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError):
                    continue
            if frontmatter is not None and frontmatter.get("project") in projects:
                names = _existing_names(frontmatter) & titles
                if names:
                    existing.append((frontmatter, names))
    result = []
    for slice_ in promoted:
        frontmatter = dict(slice_.frontmatter)
        title = slice_title(frontmatter)
        matches = [
            item
            for item, names in existing
            if item.get("slice_id") != slice_.slice_id
            and item.get("project") == frontmatter.get("project")
            and title in names
            and item.get("checksum") != frontmatter.get("checksum")
            and _recency_key(item.get("captured_at")) <= _recency_key(frontmatter.get("captured_at"))
        ]
        # 已被同批候選取代的舊版不是前身候選：否則同主題一旦累積兩版（A←B），
        # 第三版起永遠「多重匹配」而平行存在，重複筆記無上限增長。彼此沒有取代
        # 關係的多筆候選仍維持平行，留給人工判斷。
        replaced = {str(sid) for item in matches for sid in (item.get("supersedes") or [])}
        matches = [item for item in matches if str(item.get("slice_id")) not in replaced]
        if title and len(matches) == 1:
            predecessor = str(matches[0].get("slice_id") or "")
            if predecessor:
                frontmatter["supersedes"] = [predecessor]
                slice_ = replace(slice_, frontmatter=frontmatter)
        result.append(slice_)
    return result


def _promote_fragments(
    promoter: Promoter,
    fragments: list[Fragment],
    config: AtomizerConfig,
) -> list[slice_frontmatter.Slice]:
    try:
        return promoter.promote(fragments, config)
    except PromoteError:
        raise
    except Exception as exc:
        raise PromoteError(f"unexpected promoter failure: {exc}", category="transient") from exc


def _split_pass(memory_root: Path, config: AtomizerConfig, config_hash: str, now: str,
                dry_run: bool, warnings: list[str]) -> tuple[int, dict[str, list[Fragment]], int]:
    count = 0
    skipped_already_processed = 0
    folded: dict[str, dict[str, Any]] | None = None
    dry_run_fragments: dict[str, list[Fragment]] = {}
    for raw_path in _raw_session_docs(memory_root):
        path_session_key = f"{raw_path.parent.parent.name}:{raw_path.stem}"
        try:
            raw_bytes = raw_path.read_bytes()
            raw_size = len(raw_bytes)
            raw_text = raw_bytes.decode("utf-8")
        except (OSError, UnicodeError):
            warnings.append(f"{raw_path}: unreadable inbox document; skipped")
            continue
        source_inbox_hash = hashlib.sha256(raw_bytes).hexdigest()
        quarantine_root = memory_root / "runtime" / "quarantine" / "inbox"
        if any(quarantine_root.glob(f"{raw_path.stem}--{source_inbox_hash[:16]}*")):
            continue
        if raw_size is not None and raw_size > _ATOMIZER_INBOX_FILE_MAX_BYTES:
            if processing.state_of(memory_root, path_session_key) == "skipped":
                continue
            warning = (
                f"{raw_path}: exceeds {_ATOMIZER_INBOX_FILE_MAX_BYTES} bytes; "
                "session skipped (file too large)"
            )
            warnings.append(warning)
            LOGGER.warning(warning)
            processing.append_state(
                memory_root,
                session_key=path_session_key,
                state="skipped",
                now=now,
                config_hash=config_hash,
                skip_reason="file too large",
                skipped_bytes=raw_size,
            )
            continue
        data, body = _parse_frontmatter(raw_text)
        if data is not None and data.get("atomization_replay") is False:
            # Recovery importer output remains inspectable in inbox, while an
            # explicit replay workflow owns any future LLM mutation.
            continue
        if data is None or not data.get("project") or not data.get("source_session"):
            reason = "malformed-frontmatter" if data is None else "missing-project-or-source-session"
            try:
                quarantine_path = _quarantine_inbox_document(
                    memory_root,
                    raw_path,
                    raw_bytes,
                    reason=reason,
                    now=now,
                    config_hash=config_hash,
                )
            except OSError as exc:
                warnings.append(f"{raw_path}: quarantine failed ({type(exc).__name__})")
            else:
                warnings.append(f"{raw_path}: quarantined ({reason}) at {quarantine_path}")
            continue
        agent = str(data.get("source_agent", "_unknown"))
        session = str(data["source_session"])
        project = str(data["project"])
        unsafe_fields = [
            field for field, value in (("source_agent", agent), ("source_session", session))
            if not is_safe_path_component(value)
        ]
        if unsafe_fields:
            warnings.append(f"{raw_path}: unsafe path field(s) {', '.join(unsafe_fields)}; skipped")
            continue
        project_path = project_directory_key(project)
        session_key = f"{agent}:{session}"
        if folded is None:
            folded = processing.fold_events(memory_root)
        current_event = folded.get(session_key)
        current_state = str(current_event.get("state", "")) if current_event else ""
        if current_state in {"split", "parked"}:
            # Idempotency is correct here (re-dispatching a document whose
            # session_key is still split/parked must not re-split it), but a
            # silent `continue` left operators unable to tell "nothing to
            # process" apart from "something was skipped" (issue #142: a
            # well-formed re-dispatch returned slices/skipped/warnings all
            # zero and the file sat in inbox untouched, looking identical to
            # an empty inbox). Surface it instead of changing the skip.
            warnings.append(
                f"{raw_path}: skipped (session_key={session_key} already {current_state}); "
                "re-dispatch with a fresh source_session to force reprocessing"
            )
            skipped_already_processed += 1
            continue
        if current_state in {"promoted", "no-findings"}:
            prior_hash = current_event.get("source_inbox_hash") if current_event else None
            # Old terminal events have no source pin.  They remain terminal until an
            # explicit recovery/requeue operation; never guess that an old inbox copy
            # is a new capture.  New-format events re-open only on a proven byte change.
            if not isinstance(prior_hash, str) or prior_hash == source_inbox_hash:
                warnings.append(
                    f"{raw_path}: skipped (session_key={session_key} already {current_state}, "
                    "inbox content unchanged); re-dispatch with a fresh source_session to force "
                    "reprocessing"
                )
                skipped_already_processed += 1
                continue
        captured_at = str(data.get("captured_at", now))
        provenance = data.get("provenance") if isinstance(data.get("provenance"), dict) else {}
        provenance = {k: str(provenance[k]) for k in slice_frontmatter.PROVENANCE_KEYS
                      if provenance.get(k) not in (None, "")}
        source_artifact = str(data.get("source_artifact", "session"))
        session_title = str(data.get("title", ""))

        bodies = splitter.split(body, config)
        if dry_run:
            fragments = []
            for index, frag_body in enumerate(bodies):
                fragments.append(Fragment(
                    project=project, source_agent=agent, source_session=session,
                    source_artifact=source_artifact, captured_at=captured_at,
                    provenance=provenance, fragment_index=index, body=frag_body,
                    session_title=session_title))
            dry_run_fragments[session_key] = fragments
            count += 1
            continue
        edges: list[dict[str, str]] = []
        for index, frag_body in enumerate(bodies):
            frag_path = (memory_root / "inbox" / "_slices" / project_path
                         / f"{agent}__{session}__{index:03d}.md")
            _atomic_write(frag_path, _render_fragment(
                project, agent, session, source_artifact, captured_at, provenance, index, frag_body, session_title))
            edges.append({"type": "fragment_of", "from": f"fragment:{agent}__{session}__{index:03d}",
                          "to": f"session:{session_key}"})
        relations.append_edges(memory_root, edges, now=now, config_hash=config_hash)
        processing.append_state(
            memory_root,
            session_key=session_key,
            state="split",
            now=now,
            config_hash=config_hash,
            fragments=len(bodies),
            source_inbox_hash=source_inbox_hash,
        )
        folded = None  # 同 session 可能還有另一份文件，下次需重讀
        archive = memory_root / "archive" / "sessions" / _month(captured_at, now) / f"{agent}__{session}.md"
        if archive.exists() and archive.read_bytes() != raw_bytes:
            archive = archive.with_name(
                f"{archive.stem}--{source_inbox_hash[:12]}{archive.suffix}"
            )
        _move(raw_path, archive)
        count += 1
    return count, dry_run_fragments, skipped_already_processed


def _render_fragment(project, agent, session, source_artifact, captured_at, provenance, index, body, session_title="") -> str:
    prov_lines = ["provenance:"] + [f"  {k}: {json.dumps(str(provenance.get(k, '')), ensure_ascii=False)}"
                                    for k in slice_frontmatter.PROVENANCE_KEYS
                                    if k in ("repo", "commit", "path") or provenance.get(k)]
    lines = ["---", "memory_layer: inbox", f"project: {project}",
             f"source_agent: {agent}", f"source_session: {session}",
             f"source_artifact: {source_artifact}", f"captured_at: {captured_at}",
             f"session_title: {json.dumps(session_title, ensure_ascii=False)}",
             *prov_lines,
             f"fragment_index: {index}", f"parent_session_ref: {agent}:{session}", "---"]
    return "\n".join(lines) + "\n" + body


def _read_fragment(path: Path) -> Fragment | None:
    data, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
    if data is None or not data.get("project") or not data.get("source_session"):
        return None
    project = str(data["project"])
    agent = str(data.get("source_agent", "_unknown"))
    session = str(data["source_session"])
    # project is rich metadata (may contain '/', e.g. github.com/owner/repo) — it is
    # sanitized to a path-safe component only where used as a directory. Only the
    # agent/session, which ARE used directly as path components, must be path-safe.
    if not all(is_safe_path_component(value) for value in (agent, session)):
        return None
    provenance = data.get("provenance") if isinstance(data.get("provenance"), dict) else {}
    provenance = {k: str(provenance[k]) for k in slice_frontmatter.PROVENANCE_KEYS
                  if provenance.get(k) not in (None, "")}
    return Fragment(project=project, source_agent=agent,
                    source_session=session,
                    source_artifact=str(data.get("source_artifact", "session")),
                    captured_at=str(data.get("captured_at", "")), provenance=provenance,
                    fragment_index=int(data.get("fragment_index", 0)), body=body,
                    session_title=str(data.get("session_title", "")))


def _fragment_files(memory_root: Path) -> dict[str, list[Path]]:
    """``agent__session`` -> 排序後的 fragment 檔；等價於逐 session rglob，但只走訪一次。"""
    result: dict[str, list[Path]] = {}
    for path in fm_cache.note_paths(memory_root / "inbox" / "_slices"):
        cut = path.name.find("__")
        while cut != -1:
            result.setdefault(path.name[:cut], []).append(path)
            cut = path.name.find("__", cut + 1)
    return result


def _promote_pass(memory_root: Path, config: AtomizerConfig, config_hash: str, now: str,
                  dry_run: bool, promoter: Promoter, warnings: list[str],
                  dry_run_fragments: dict[str, list[Fragment]],
                  doc_corpus: "DocCorpus | None" = None,
                  run_id: str | None = None) -> tuple[int, int, int, list[str]]:
    slices_written = 0
    noise_dropped = 0
    title_dropped = 0
    produced_slice_ids: list[str] = []

    # In dry_run mode, only preview freshly split raw sessions. Existing split backlog
    # must stay mutation-free: no LLM call, no cache changes, no retry-sidecar writes.
    if dry_run:
        for session_key, fragments in dry_run_fragments.items():
            try:
                promoted = _promote_fragments(promoter, fragments, config)
            except PromoteError as exc:
                # 警告文字會進 dream ledger／journald：例外訊息一律先去敏
                warnings.append(
                    f"{session_key}: {processing.sanitize_error_text(str(exc))}; "
                    f"session {session_key} left in split"
                )
                continue
            has_error = False
            for slice_ in promoted:
                errors = slice_frontmatter.validate(slice_.frontmatter, slice_.body)
                if errors:
                    warnings.append(
                        f"dry_run {session_key}: slice validation failed: {errors}; session {session_key} left in split"
                    )
                    has_error = True
                    break
            if has_error:
                continue
            dropped_findings = _dropped_findings(promoter)
            if dropped_findings:
                title_dropped += len(dropped_findings)
                warnings.append(
                    f"dry_run {session_key}: would drop {len(dropped_findings)} finding(s) whose title "
                    "stayed generic after repair"
                )
            for slice_ in promoted:
                verdict = classify_noise(slice_.frontmatter, slice_.body, doc_corpus=doc_corpus)
                if verdict.is_noise:
                    noise_dropped += 1
                    LOGGER.info("atomize: dropped noise slice %s:%s (%s)", session_key, slice_.slice_id, verdict.reason)
                    continue
                slices_written += 1
                produced_slice_ids.append(slice_.slice_id)
        return slices_written, noise_dropped, title_dropped, produced_slice_ids

    events = processing.fold_events(memory_root)
    fragment_files = _fragment_files(memory_root)
    residual_keys = _cache_files_by_session(memory_root)
    for session_key, event in events.items():
        state = str(event.get("state", ""))
        agent, _, session = session_key.partition(":")
        if not all(is_safe_path_component(value) for value in (agent, session)):
            warnings.append(f"session {session_key}: unsafe processing ledger session key; skipped")
            continue
        frag_dir_glob = [path for path in fragment_files.get(f"{agent}__{session}", ()) if path.exists()]
        if state in {"promoted", "no-findings"}:
            cache_key = event.get("cache_key")
            _clear_cache_key(memory_root, cache_key if isinstance(cache_key, str) else None)
            _clear_retry_counter(memory_root, cache_key if isinstance(cache_key, str) else None)
            chunk_cache_keys = event.get("chunk_cache_keys")
            if isinstance(chunk_cache_keys, list):
                for chunk_cache_key in chunk_cache_keys:
                    if isinstance(chunk_cache_key, str):
                        _clear_cache_key(memory_root, chunk_cache_key)
            else:
                for residual in residual_keys.get(session_key, ()):
                    _clear_cache_key(memory_root, residual)
            if frag_dir_glob:
                _archive_fragments(memory_root, frag_dir_glob, now)
            continue
        if state != "split":
            continue
        if not frag_dir_glob:
            warnings.append(f"session {session_key}: split state has no fragment files; skipped")
            continue

        # Phase 1: Read all fragments and build candidate slices
        fragments: list[tuple[Path, Fragment]] = []
        has_error = False
        for frag_path in frag_dir_glob:
            fragment = _read_fragment(frag_path)
            if fragment is None:
                warnings.append(f"{frag_path}: unreadable fragment; session {session_key} skipped")
                has_error = True
                break
            fragments.append((frag_path, fragment))

        if has_error:
            continue

        try:
            promoted = _promote_fragments(promoter, [fragment for _, fragment in fragments], config)
        except PromoteError as exc:
            note, parked = _handle_promote_failure(
                memory_root,
                promoter,
                [fragment for _, fragment in fragments],
                exc,
                session_key=session_key,
                now=now,
                config_hash=config_hash,
            )
            outcome = "parked" if parked else "left in split"
            warnings.append(
                f"{session_key}: {processing.sanitize_error_text(str(exc))}; "
                f"session {session_key} {outcome}{note}"
            )
            continue

        cache_key = None
        if isinstance(promoter, LLMPromoter):
            cache_key = promoter._bound_cache_key_for_fragments([fragment for _, fragment in fragments])

        if not promoted:
            if isinstance(promoter, LLMPromoter) and promoter.last_disposition == "no_findings":
                processing.append_state(
                    memory_root,
                    session_key=session_key,
                    state="no-findings",
                    now=now,
                    config_hash=config_hash,
                    slices=0,
                    accepted_slices=0,
                    no_findings_reasons=list(promoter.no_findings_reasons),
                    chunk_cache_keys=list(promoter.last_chunk_cache_keys),
                    source_inbox_hash=event.get("source_inbox_hash"),
                    cache_key=cache_key,
                    **_promoter_metadata(promoter),
                )
                _discard_no_findings_inputs(
                    memory_root,
                    session_key,
                    [frag_path for frag_path, _ in fragments],
                    event.get("source_inbox_hash"),
                )
                promoter.clear_last_chunk_caches()
                _clear_cache_key(memory_root, cache_key)
                _clear_retry_counter(memory_root, cache_key)
                continue

            exc = PromoteError(
                "promoter returned no accepted slices without explicit no_findings",
                category="invalid_output",
            )
            if isinstance(promoter, LLMPromoter):
                promoter.clear_last_chunk_caches()
            note, parked = _handle_promote_failure(
                memory_root,
                promoter,
                [fragment for _, fragment in fragments],
                exc,
                session_key=session_key,
                now=now,
                config_hash=config_hash,
            )
            outcome = "parked" if parked else "left in split"
            warnings.append(f"{session_key}: {exc}; session {session_key} {outcome}{note}")
            continue

        promoted = _attach_unambiguous_supersedes(memory_root, promoted)

        if config.episodic_filter:
            demoted = []
            for slice_ in promoted:
                reason = episodic_reason(slice_.frontmatter.get("title"), slice_.body)
                if reason:
                    fm = dict(slice_.frontmatter, memory_layer="episodic", episodic_reason=reason)
                    slice_ = replace(slice_, frontmatter=fm)
                    LOGGER.info("atomize: demoted slice %s to episodic (%s)", slice_.slice_id, reason)
                demoted.append(slice_)
            promoted = demoted

        # Phase 2: Validate all slices before any writes
        for slice_ in promoted:
            errors = slice_frontmatter.validate(slice_.frontmatter, slice_.body)
            if errors:
                warnings.append(
                    f"session {session_key}: slice validation failed: {errors}; session {session_key} left in split"
                )
                has_error = True
                break

        if has_error:
            continue

        # Phase 3: All validated - now write slices, relations, and archive
        fragments_by_index = {
            fragment.fragment_index: (frag_path, fragment) for frag_path, fragment in fragments
        }
        fragments_by_ref = {
            frag_path.stem: (frag_path, fragment) for frag_path, fragment in fragments
        }
        relation_error = _has_unsupported_semantic_relations(promoted)
        if relation_error is not None:
            warnings.append(f"session {session_key}: {relation_error}; session {session_key} left in split")
            continue
        try:
            prepared_writes = _prepare_slice_writes(
                promoted,
                fragments_by_index=fragments_by_index,
                fragments_by_ref=fragments_by_ref,
            )
        except KeyError as exc:
            warnings.append(f"session {session_key}: {exc}; session {session_key} left in split")
            continue
        accepted_writes: list[
            tuple[slice_frontmatter.Slice, list[tuple[Path, Fragment]]]
        ] = []
        for slice_, referenced_fragments in prepared_writes:
            verdict = classify_noise(slice_.frontmatter, slice_.body, doc_corpus=doc_corpus)
            if verdict.is_noise:
                noise_dropped += 1
                LOGGER.info("atomize: dropped noise slice %s:%s (%s)", session_key, slice_.slice_id, verdict.reason)
                continue
            accepted_writes.append((slice_, referenced_fragments))

        if not accepted_writes:
            exc = PromoteError(
                "all proposed findings were rejected by deterministic validation",
                category="invalid_output",
            )
            if isinstance(promoter, LLMPromoter):
                promoter.clear_last_chunk_caches()
            note, parked = _handle_promote_failure(
                memory_root,
                promoter,
                [fragment for _, fragment in fragments],
                exc,
                session_key=session_key,
                now=now,
                config_hash=config_hash,
            )
            outcome = "parked" if parked else "left in split"
            warnings.append(f"{session_key}: {exc}; session {session_key} {outcome}{note}")
            continue

        title_to_slice_id = {
            slice_.title: slice_.slice_id
            for slice_, _ in accepted_writes
            if slice_.title is not None
        }
        dropped_findings = _dropped_findings(promoter)
        publication_id = _publish_session(
            memory_root,
            session_key=session_key,
            accepted_writes=accepted_writes,
            title_to_slice_id=title_to_slice_id,
            now=now,
            config_hash=config_hash,
            warnings=warnings,
            processing_extra={
                "slices": len(accepted_writes),
                "accepted_slices": len(accepted_writes),
                "cache_key": cache_key,
                "source_inbox_hash": event.get("source_inbox_hash"),
                "chunk_cache_keys": (
                    list(promoter.last_chunk_cache_keys)
                    if isinstance(promoter, LLMPromoter)
                    else []
                ),
                **({"dropped_findings": dropped_findings} if dropped_findings else {}),
                **_promoter_metadata(promoter),
            },
            run_id=run_id,
        )
        if dropped_findings:
            title_dropped += len(dropped_findings)
            warnings.append(
                f"{session_key}: dropped {len(dropped_findings)} finding(s) whose title stayed "
                "generic after repair; see dropped_findings in the processing ledger"
            )
        slices_written += len(accepted_writes)
        produced_slice_ids.extend(slice_.slice_id for slice_, _ in accepted_writes)
        _archive_fragments(memory_root, [frag_path for frag_path, _ in fragments], now)
        if isinstance(promoter, LLMPromoter):
            promoter.clear_last_chunk_caches()
        _clear_cache_key(memory_root, cache_key)
        _clear_retry_counter(memory_root, cache_key)
    return slices_written, noise_dropped, title_dropped, produced_slice_ids


def run(memory_root: Path, *, config: AtomizerConfig, config_hash: str, now: str,
        dry_run: bool = False, promoter: Promoter | None = None,
        doc_corpus: "DocCorpus | None" = None,
        run_id: str | None = None) -> dict[str, Any]:
    promoter = promoter or IdentityPromoter()
    warnings: list[str] = []
    publication_recovery = {"recovered": [], "rolled_back": []}
    if not dry_run:
        from .publication import recover_incomplete

        publication_recovery = recover_incomplete(memory_root)
    split, dry_run_fragments, skipped_already_processed = _split_pass(
        memory_root, config, config_hash, now, dry_run, warnings
    )
    slices, noise_dropped, title_dropped, produced_slice_ids = _promote_pass(
        memory_root, config, config_hash, now, dry_run, promoter, warnings,
        dry_run_fragments, doc_corpus, run_id,
    )
    return {
        "run_id": run_id,
        "summary": {"run_id": run_id, "split_sessions": split, "slices": slices, "skipped": len(warnings),
                    "skipped_already_processed": skipped_already_processed,
                    "noise_dropped": noise_dropped,
                    "title_dropped": title_dropped,
                    "config_hash": config_hash, "backend_identity": "external-cli" if not isinstance(promoter, IdentityPromoter) else "identity",
                    "dry_run": dry_run},
        "warnings": warnings,
        "publication_recovery": publication_recovery,
        "produced_slice_ids": produced_slice_ids,
    }
