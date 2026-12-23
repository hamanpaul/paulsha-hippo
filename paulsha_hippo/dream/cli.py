from __future__ import annotations

import argparse
import json
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

from ..atomizer import cli as atomizer_cli
from ..atomizer import pipeline as atomizer_pipeline
from ..importer.config import default_projects_path
from ..importer.registry import default_registry_path, load_union_projects_config
from ..instruction_corpus import corpus_for_roots
from ..janitor import config as janitor_config
from ..janitor import scanner as janitor_scanner
from ..ledger import dream as dream_ledger
from ..ledger import processing
from ..moc import fm_cache, runner as moc_runner
from ..lib import idle
from ..runtime_flags import load_flags
from .. import followups, storage
from . import lock as dream_lock
from . import orchestrator


def _run(args: argparse.Namespace) -> int:
    memory_root = Path(args.memory_root)
    # #151 啟動檢查點：store 落在持續同步／被掃描樹內時對 stderr（journald）警示，
    # 不改變 dream 行為與 exit code。
    storage.warn_if_exposed(memory_root)

    # #19/#15：global dream singleton——整輪持有 nonblocking flock；
    # 取不到鎖代表另一個 dream run 進行中，記 log 後 skip（exit 0），不得競寫。
    lock_handle = dream_lock.acquire_dream_lock(memory_root)
    if lock_handle is None:
        print(
            json.dumps(
                {
                    "skipped": "dream lock held by another process",
                    "lock_path": str(dream_lock.dream_lock_path(memory_root)),
                },
                sort_keys=True,
            )
        )
        return 0
    try:
        max_load = idle.load_limit(args.max_load, getattr(args, "max_load_per_core", None))
        if args.require_idle and not idle.is_idle(max_load=max_load):
            observed_load = idle.read_load1()
            print(
                json.dumps(
                    {
                        "skipped": "system busy",
                        "load": round(observed_load, 2) if observed_load is not None else None,
                        # 固定門檻時維持既有欄位；縮放後的門檻才需要附上供診斷。
                        **({"max_load": max_load} if max_load != args.max_load else {}),
                        "backlog_depth": dream_ledger.backlog_depth(memory_root),
                    },
                    sort_keys=True,
                )
            )
            return 0

        mem_info: dict[str, int] | None = None

        def mem_probe() -> dict[str, int]:
            nonlocal mem_info
            if mem_info is None:
                reader = getattr(idle, "_read_meminfo", None)
                mem_info = reader() if callable(reader) else {}
            return mem_info

        if args.require_idle and not idle.has_mem_headroom(
            getattr(args, "min_avail_mem_pct", 20.0) / 100.0,
            probe=mem_probe,
        ):
            info = mem_info or {}
            try:
                avail_pct = round(100.0 * info["MemAvailable"] / info["MemTotal"], 1)
            except (KeyError, ZeroDivisionError, TypeError):
                avail_pct = None
            print(
                json.dumps(
                    {
                        "skipped": "low memory",
                        "avail_pct": avail_pct,
                        "backlog_depth": dream_ledger.backlog_depth(memory_root),
                    },
                    sort_keys=True,
                )
            )
            return 0

        now = args.now
        run_id = f"dream-{now}"

        # #15 失敗鏈：config 載入與 promoter 建構是 atomize 失敗邊界的一部分，
        # 不得逃出 run_dream 記錄邊界（否則無 failure category／evidence／dream
        # error record，timer 每輪重複整輪失敗）。初始化改走 atomizer_cli 共用
        # 邊界（直呼 `hippo atomize` 同一套）：失敗分類 backend_unavailable，
        # eligible split sessions 立即 park（含證據），失敗本身由 run_dream 記
        # 為 dream error record。
        atom_cfg, atom_hash, promoter, atom_error = atomizer_cli.prepare_pipeline_inputs(
            args, memory_root
        )

        jan_error: Exception | None = None
        jan_cfg = None
        jan_hash = ""
        try:
            jan_cfg, jan_hash = janitor_config.load_config()
        except Exception as exc:  # noqa: BLE001 —同上：janitor config 失敗也要入記錄邊界
            jan_error = exc

        doc_corpus = corpus_for_roots(getattr(args, "instruction_root", None))
        atom_result: dict[str, object] = {}

        def atomize_fn() -> dict[str, object]:
            if atom_error is not None:
                atomizer_cli.park_init_failure(
                    memory_root, error=atom_error, now=now,
                    config_hash=atom_hash, dry_run=args.dry_run,
                )
                raise atom_error
            result = atomizer_pipeline.run(
                memory_root,
                config=atom_cfg,
                config_hash=atom_hash,
                now=now,
                dry_run=args.dry_run,
                promoter=promoter,
                doc_corpus=doc_corpus,
                run_id=run_id,
            )
            atom_result.clear()
            atom_result.update(result)
            return result

        def janitor_fn() -> dict[str, object]:
            if jan_error is not None:
                raise jan_error
            # In the dream/service context the provenance source repos are usually
            # not checked out at the run CWD, so a CWD-relative path probe gives
            # false negatives and would spuriously decay freshly atomized knowledge.
            # Return None (cannot determine) so source_invalid decay is disabled here;
            # TTL and supersede decay still apply. Same reasoning for commit
            # provenance: dream never runs git against the source repos here.
            return janitor_scanner.run_scan(
                memory_root=memory_root,
                knowledge_root=memory_root / "knowledge",
                config=jan_cfg,
                config_hash=jan_hash,
                now=now,
                dry_run=args.dry_run,
                source_path_exists=lambda record: None,
                source_commit_exists=lambda record: None,
            )

        def followups_fn() -> dict[str, object]:
            # 獨立、可選的 verify 階段（issue #136 fix 5）：任何例外都在此接住，
            # 絕不上拋——orchestrator._run_pass 才不會把它算進 errors，followups
            # 失敗因此不會拉低 dream 的整體 status。
            if args.dry_run:
                return {"summary": {"skipped": "dry-run"}, "warnings": []}
            if not load_flags().followups_enabled:
                return {"summary": {"skipped": "disabled"}, "warnings": []}
            try:
                # registry-aware union 讀取（手寫 projects.yaml ∪ generated
                # project-hippo.yaml），比照 importer/project_resolver：只登記在
                # registry 的專案否則拿不到 root，整批 follow-up 只會得到 no-root。
                cfg = load_union_projects_config(
                    default_projects_path(memory_root), default_registry_path(memory_root))
                roots = {p.slug: p.roots for p in cfg.projects}
                return {"summary": followups.verify(memory_root, roots_by_project=roots, now=now), "warnings": []}
            except Exception as exc:  # noqa: BLE001 — followups 失敗不得改變 dream 等級
                return {"summary": {"error": processing.sanitize_error_text(str(exc))}, "warnings": []}

        def moc_fn() -> dict[str, object]:
            if args.dry_run:
                return {"summary": {"skipped": "dry-run"}, "warnings": []}
            result = moc_runner.run_moc(memory_root, now)
            produced = atom_result.get("produced_slice_ids", [])
            if isinstance(produced, list) and produced:
                from ..moc import census as moc_census

                try:
                    audit = moc_census.audit_indexed_ids(memory_root)
                    indexed = set(audit.searchable_ids)
                    coverage = result.get("index_coverage", {})
                    reconciliation = moc_census.reconcile_index(memory_root, coverage)
                    eligible = set(reconciliation.eligible_ids)
                    if not reconciliation.ok:
                        result.setdefault("warnings", []).append(
                            "run-level index reconciliation failed "
                            f"with {len(reconciliation.problems)} problem(s)"
                        )
                except Exception:
                    indexed = set()
                    eligible = set(str(item) for item in produced)
                produced_ids = set(str(item) for item in produced)
                expected_indexed = produced_ids & eligible
                excluded = produced_ids - eligible
                missing = sorted(expected_indexed - indexed)
                if missing:
                    result.setdefault("warnings", []).append(
                        "run-level publication reconciliation missing "
                        f"{len(missing)} eligible produced slice(s)"
                    )
                result["produced_slice_ids"] = list(produced)
                result["produced_eligible"] = len(expected_indexed)
                result["produced_excluded"] = len(excluded)
                result["metadata_indexed"] = len(expected_indexed) - len(missing)
                result["fts_indexed"] = len(expected_indexed) - len(missing)
            warnings = result.pop("warnings", [])
            return {
                "summary": result,
                "warnings": warnings,
            }

        with nullcontext() if args.dry_run else fm_cache.active(memory_root):
            result = orchestrator.run_dream(
                memory_root,
                atomize_fn=atomize_fn,
                janitor_fn=janitor_fn,
                followups_fn=followups_fn,
                moc_fn=moc_fn,
                now=now,
                config_hash=(
                    f"{atom_hash[:8] if atom_hash else 'invalid'}"
                    f":{jan_hash[:8] if jan_hash else 'invalid'}"
                ),
                dry_run=args.dry_run,
            )
        print(json.dumps(result, sort_keys=True, indent=2))
        return 0
    finally:
        lock_handle.close()


def _status(args: argparse.Namespace) -> int:
    memory_root = Path(args.memory_root)
    from ..build_info import build_identity
    from ..atomizer import config as atomizer_config

    config_identity: dict[str, object]
    try:
        config, config_hash = atomizer_config.load_config()
        profiles = []
        for profile in config.external_profiles:
            eligible, reason = profile.eligible(task_class="atomization")
            profiles.append(
                {
                    "id": profile.id,
                    "revision": profile.revision,
                    "tier": profile.tier,
                    "model": profile.model,
                    "effort": profile.effort,
                    "command_fingerprint": profile.command_fingerprint(),
                    "eligible": eligible,
                    "eligibility_reason": reason,
                }
            )
        config_identity = {"hash": config_hash, "external_profiles": profiles}
    except Exception as exc:
        config_identity = {"status": "invalid", "error": str(exc)[:300]}

    last = dream_ledger.last_run(memory_root)
    stored_health = last.get("health") if isinstance(last, dict) else None
    health = dict(stored_health) if isinstance(stored_health, dict) else None

    print(
        json.dumps(
            {
                "build_identity": build_identity(),
                "config_identity": config_identity,
                "last_run": last,
                "backlog_depth": dream_ledger.backlog_depth(memory_root),
                # Integrity counters require parsing every knowledge note.  A
                # dream run persists that exact census once; status reuses the
                # append-only evidence instead of re-scanning the whole vault.
                "health": health,
                "health_source": "last-run-ledger" if health is not None else "unavailable",
            },
            sort_keys=True,
            indent=2,
        )
    )
    return 0


def _reconcile(args: argparse.Namespace) -> int:
    from . import reconcile as reconcile_mod
    memory_root = Path(args.memory_root)
    now = args.now or datetime.now().isoformat()
    # Normalize: no mode flag → dry-run (safe default)
    dry_run = not args.apply
    result = reconcile_mod.run_reconcile(
        memory_root,
        now=now,
        dry_run=dry_run,
        apply=args.apply,
        limit=args.limit,
    )
    print(result)
    return 0


def run(args: argparse.Namespace) -> int:
    if args.dream_command == "status":
        return _status(args)
    if args.dream_command == "reconcile":
        return _reconcile(args)
    return _run(args)
