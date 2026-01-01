from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Sequence

from paulsha_hippo import paths
from . import policy as memory_policy
from .ledger import usage as usage_ledger
from .moc import frontmatter_io as _fio
from .moc import moc_builder as _moc_builder
from .noise import classify_noise

BOUNDARY = "raw_to_distilled"


class PayloadReadError(Exception):
    """Raised when a payload file cannot be read as UTF-8 text."""


def _pct_arg(s):
    import math
    v = float(s)
    if not math.isfinite(v) or not (0.0 <= v <= 100.0):
        raise argparse.ArgumentTypeError("--min-avail-mem-pct must be a finite number in [0, 100]")
    return v


def _retention_days_arg(s: str) -> float:
    try:
        v = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError("--retention-days must be a number") from None
    if not math.isfinite(v) or v < 0:
        raise argparse.ArgumentTypeError("--retention-days must be a finite number >= 0")
    return v


def _tool_arg(s: str) -> str:
    """`--tool` 會嵌入 runtime/wakeup 檔名：argparse 層即拒絕非 path-safe token（防 traversal）。"""
    from .hooks._wakeup_common import validate_tool

    try:
        return validate_tool(s)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if "--version" in raw_argv and "--json" in raw_argv:
        from .build_info import version_json

        print(version_json())
        return 0
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse：--version/-h → 0；缺子命令/錯誤 → 2
        return int(exc.code or 0)
    try:
        return int(args.func(args))
    except PayloadReadError as exc:
        print(f"{parser.prog}: error: {exc}", file=sys.stderr)
        return 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hippo",
        description="paulsha-hippo：跨 LLM vendor 的經驗筆記基座",
    )
    from paulsha_hippo import __version__

    parser.add_argument("--version", action="version", version=f"hippo {__version__}")
    memory_subparsers = parser.add_subparsers(dest="command", required=True)

    from paulsha_hippo import backends as hippo_backends

    init_p = memory_subparsers.add_parser("init", help="初始化 config 與蒸餾 backend")
    init_p.add_argument("--memory-root")
    _backend_help = "蒸餾 backend preset：" + "、".join(
        name + ("（尚不可用）" if not preset.available else "")
        for name, preset in hippo_backends.PRESETS.items()
    )
    init_p.add_argument("--backend", default="claude-headless",
                        choices=list(hippo_backends.PRESETS), help=_backend_help)
    init_p.add_argument("--model")
    init_p.add_argument("--yes", action="store_true")
    init_p.set_defaults(func=_ops_init)

    doctor_p = memory_subparsers.add_parser("doctor", help="健檢：路徑契約/hooks/服務/backend")
    doctor_p.add_argument(
        "--fix-backend", action="store_true",
        help="冪等遷移：canonical config 中 enabled profile 的裸命令改寫為絕對路徑"
             "（先備份）；隱含 --probe-live 以真實 smoke probe 驗證遷移結果")
    doctor_p.add_argument(
        "--probe-live", action="store_true",
        help="對 configured backend 實際送一次 bounded smoke prompt（真實喚起，60s timeout、"
             "可能產生 API 成本；亦可 HIPPO_DOCTOR_LIVE_PROBE=1）。預設僅做解析檢查")
    doctor_p.add_argument(
        "--probe-profiles", action="store_true",
        help="逐一實跑所有 enabled Dream external profiles；任一失敗即 fail closed（可能產生成本）",
    )
    doctor_p.set_defaults(func=_ops_doctor)

    install_p = memory_subparsers.add_parser("install")
    install_sub = install_p.add_subparsers(dest="install_target", required=True)
    install_hooks = install_sub.add_parser("hooks", help="安裝 agent host hooks（冪等）")
    install_hooks.add_argument("--memory-root")
    install_hooks.add_argument("--repo-root")
    install_hooks.set_defaults(func=_ops_install_hooks)
    install_service = install_sub.add_parser("service", help="安裝 dream 常駐（systemd 偵測+fallback）")
    install_service.add_argument("--enable", action="store_true")
    install_service.set_defaults(func=_ops_install_service)
    install_all = install_sub.add_parser(
        "all", help="依 ownership manifest 安全更新 Hippo-owned release surfaces"
    )
    install_all.add_argument("--force", action="store_true", help="允許 manifest 證明的 owned changes")
    install_all.add_argument("--dry-run", action="store_true", help="只輸出 plan，不落盤")
    install_all.add_argument("--manifest", default=None)
    install_all.add_argument("--target-root", default=None)
    install_all.add_argument("--transaction-root", default=None)
    install_all.add_argument(
        "--runtime-plan",
        default=None,
        help="reviewed JSON writer/service/rollback override; omit to use the packaged live plan",
    )
    install_all.set_defaults(func=_ops_install_all)

    upgrade = memory_subparsers.add_parser(
        "upgrade", help="isolated artifact upgrade transaction (service gates remain pending)"
    )
    upgrade_sub = upgrade.add_subparsers(dest="upgrade_command", required=True)
    upgrade_plan = upgrade_sub.add_parser("plan")
    upgrade_plan.add_argument("--candidate", required=True)
    upgrade_plan.add_argument("--target-root", required=True)
    upgrade_plan.add_argument("--profile-id", default="candidate")
    upgrade_plan.add_argument("--artifact-name", default="hippo.whl")
    upgrade_plan.add_argument(
        "--command-plan",
        default=None,
        help="reviewed JSON phase/rollback argv plan; omit for dry-run skeleton",
    )
    upgrade_plan.add_argument("--out", required=True)
    upgrade_plan.set_defaults(func=_upgrade)
    upgrade_prepare = upgrade_sub.add_parser("prepare")
    upgrade_prepare.add_argument("--plan", required=True)
    upgrade_prepare.add_argument("--transaction-root", default=None)
    upgrade_prepare.set_defaults(func=_upgrade)
    upgrade_apply = upgrade_sub.add_parser("apply")
    upgrade_apply.add_argument("--manifest", required=True)
    upgrade_apply.add_argument("--force", action="store_true")
    upgrade_apply.add_argument("--dry-run", action="store_true")
    upgrade_apply.set_defaults(func=_upgrade)
    upgrade_rollback = upgrade_sub.add_parser("rollback")
    upgrade_rollback.add_argument("--manifest", required=True)
    upgrade_rollback.set_defaults(func=_upgrade)

    config = memory_subparsers.add_parser(
        "config", help="canonical runtime config migration and rollback"
    )
    config_sub = config.add_subparsers(dest="config_command", required=True)
    config_migrate = config_sub.add_parser(
        "migrate", help="plan/apply a hash-bound legacy config migration"
    )
    migrate_sub = config_migrate.add_subparsers(dest="migrate_command", required=True)
    migrate_plan = migrate_sub.add_parser("plan")
    migrate_plan.add_argument("--canonical", default=None)
    migrate_plan.add_argument("--legacy", default=None)
    migrate_plan.add_argument("--out", default=None)
    migrate_plan.set_defaults(func=_config_migrate)
    migrate_apply = migrate_sub.add_parser("apply")
    migrate_apply.add_argument("--plan", required=True)
    migrate_apply.add_argument("--resolution", default=None)
    migrate_apply.add_argument("--dry-run", action="store_true")
    migrate_apply.add_argument("--out", default=None)
    migrate_apply.set_defaults(func=_config_migrate)
    migrate_rollback = migrate_sub.add_parser("rollback")
    migrate_rollback.add_argument("--report", required=True)
    migrate_rollback.set_defaults(func=_config_migrate)

    dry_run = memory_subparsers.add_parser("dry-run-policy")
    dry_run.add_argument("session_id")
    dry_run.add_argument("--payload-file", required=True)
    dry_run.add_argument("--project", default="_unknown")
    dry_run.add_argument("--override")
    dry_run.set_defaults(func=_dry_run_policy)

    replay = memory_subparsers.add_parser("replay")
    replay.add_argument("--session", required=True)
    replay.add_argument("--payload-file", required=True)
    replay.add_argument("--out", required=True)
    replay.add_argument("--project", default="_unknown")
    replay.add_argument("--override")
    replay.set_defaults(func=_replay)

    janitor = memory_subparsers.add_parser("janitor")
    janitor_subparsers = janitor.add_subparsers(dest="janitor_command", required=True)
    scan = janitor_subparsers.add_parser("scan")
    scan.add_argument("--memory-root", required=True)
    scan.add_argument("--knowledge-root", default=None)
    scan.add_argument("--now", default=None)
    scan.add_argument("--override", default=None)
    scan.add_argument("--dry-run", action="store_true")
    scan.set_defaults(func=_janitor_scan)

    atomize = memory_subparsers.add_parser("atomize")
    atomize.add_argument("--memory-root", required=True)
    atomize.add_argument("--now", default=None)
    atomize.add_argument("--promoter", choices=["identity", "llm"], default=None)
    atomize.add_argument(
        "--instruction-root", action="append", default=None,
        help="agent-instruction doc root/file; when given, drops doc-fragment slices "
             "(verbatim instruction-doc sections) at produce time. Repeatable.")
    atomize.add_argument("--dry-run", action="store_true")
    atomize.set_defaults(func=_atomize)

    recovery = memory_subparsers.add_parser(
        "recovery", help="hash-pinned importer recovery（不自動重播 LLM）"
    )
    recovery_subparsers = recovery.add_subparsers(dest="recovery_command", required=True)
    recovery_plan = recovery_subparsers.add_parser("plan")
    recovery_plan.add_argument("--memory-root", required=True)
    recovery_plan.add_argument("--manifest", default=None)
    recovery_plan.add_argument(
        "--source-manifest",
        default=None,
        help="沿用既有 recovery manifest 的精確 frozen source set，並以目前 candidate 重建 pins",
    )
    recovery_plan.add_argument("--batch-size", type=int, default=5)
    recovery_plan.add_argument("--baseline-count", type=int, default=None)
    recovery_plan.set_defaults(func=_recovery)
    for command in ("apply", "resume", "rollback"):
        recovery_action = recovery_subparsers.add_parser(command)
        recovery_action.add_argument("--manifest", required=True)
        recovery_action.set_defaults(func=_recovery)

    dream = memory_subparsers.add_parser("dream")
    dream_subparsers = dream.add_subparsers(dest="dream_command", required=True)
    dream_run = dream_subparsers.add_parser("run")
    dream_run.add_argument("--memory-root", required=True)
    dream_run.add_argument("--now", default=None)
    dream_run.add_argument("--dry-run", action="store_true")
    dream_run.add_argument("--require-idle", action="store_true")
    dream_run.add_argument(
        "--max-load", type=float, default=4.0,
        help="--require-idle 的 1 分鐘 loadavg 上限（預設 4.0）。舊預設 1.0 在"
             "多核機器上過嚴——20 核機器上等於只准 5%% 總負載，實測近 5 天內"
             "29%% 有新進料的時段因此被誤判為忙碌而整輪跳過，閘門專打有工作"
             "發生的時段，與服務目的相反；cgroup CPUWeight/MemoryHigh 已是"
             "第二層資源保護。")
    dream_run.add_argument("--min-avail-mem-pct", type=_pct_arg, default=20.0)
    dream_run.add_argument("--promoter", choices=["identity", "llm"], default=None)
    dream_run.add_argument(
        "--instruction-root", action="append", default=None,
        help="agent-instruction doc root/file; when given, the atomize pass drops "
             "doc-fragment slices (verbatim instruction-doc sections) at produce "
             "time. Repeatable; omit to keep doc-fragment detection off.")
    dream_run.set_defaults(func=_dream)
    dream_supervise = dream_subparsers.add_parser(
        "supervise", help="前景常駐：每 interval 秒 dream run --require-idle（非 systemd 主機用）"
    )
    dream_supervise.add_argument("--interval", type=int, default=3600)
    dream_supervise.add_argument("--memory-root")
    dream_supervise.add_argument("--once", action="store_true",
                                 help="只跑一輪就結束（無 systemd 主機的單輪驗收，#10）")
    dream_supervise.add_argument("--max-load", type=float, default=None,
                                 help="透傳 dream run --max-load（覆蓋內建 4.0）")
    dream_supervise.add_argument("--promoter", choices=["identity", "llm"], default=None,
                                 help="透傳 dream run --promoter（覆蓋內建 llm）")
    dream_supervise.set_defaults(func=_dream_supervise)

    dream_status = dream_subparsers.add_parser("status")
    dream_status.add_argument("--memory-root", required=True)
    dream_status.set_defaults(func=_dream)

    dream_reconcile = dream_subparsers.add_parser(
        "reconcile",
        help="對賬 _slices 與 processing ledger（診斷 / 修復積壓）",
    )
    dream_reconcile.add_argument("--memory-root", required=True)
    dream_reconcile.add_argument("--now", default=None)
    reconcile_mode = dream_reconcile.add_mutually_exclusive_group()
    reconcile_mode.add_argument("--dry-run", action="store_true",
                                 help="只產出報告（預設行為）")
    reconcile_mode.add_argument("--apply", action="store_true",
                                help="執行修復")
    dream_reconcile.add_argument("--limit", type=int, default=None,
                                 help="每類最多處理 N 個 session")
    dream_reconcile.set_defaults(func=_dream)

    skillopt = memory_subparsers.add_parser("skillopt")
    skillopt_subparsers = skillopt.add_subparsers(dest="skillopt_command", required=True)
    skillopt_run = skillopt_subparsers.add_parser("run")
    skillopt_run.add_argument("--memory-root", default=str(paths.memory_root()))
    skillopt_run.add_argument("--reference-root", default=str(paths.notes_root()))
    skillopt_run.add_argument("--skill-path", default=None)
    skillopt_run.add_argument("--budget", type=int, default=1)
    skillopt_run.add_argument("--dry-run", action="store_true")
    skillopt_run.add_argument("--now", default=None)
    skillopt_run.set_defaults(func=_skillopt)

    bundle_p = memory_subparsers.add_parser("bundle")
    bundle_p.add_argument("--memory-root", required=True)
    bundle_p.add_argument("--project", default=None)
    bundle_p.add_argument("--tag", action="append", default=None)
    bundle_p.add_argument("--entity", default=None)
    bundle_p.add_argument("--include-decayed", action="store_true")
    bundle_p.add_argument("--out", required=True)
    bundle_p.add_argument("--now", default=None)
    bundle_p.set_defaults(func=_bundle)

    search_p = memory_subparsers.add_parser("search")
    search_p.add_argument("query")
    search_p.add_argument("--memory-root", required=True)
    search_p.add_argument("--project", default=None)
    search_p.add_argument("--limit", type=int, default=10)
    search_p.add_argument("--include-decayed", action="store_true")
    search_p.set_defaults(func=_search)

    h2_p = memory_subparsers.add_parser(
        "h2", help="#148 H2 離線 benchmark：凍結 as-of BM25 基準線（#164；唯讀、不呼叫 LLM）")
    h2_sub = h2_p.add_subparsers(dest="h2_command", required=True)
    h2_freeze_p = h2_sub.add_parser(
        "freeze",
        help="複製索引快照，對 task 檔逐題做 as-of 純 bm25 檢索（top-12），輸出凍結候選集與覆蓋統計"
             "（格式見 docs/h2-offline-baseline.md；輸出含記憶內文，只能放私有位置）")
    h2_freeze_p.add_argument("--memory-root", required=True)
    h2_freeze_p.add_argument("--tasks", required=True, help="task 檔 JSON（format=hippo-h2-tasks）")
    h2_freeze_p.add_argument("--out-dir", required=True, help="私有輸出目錄（索引快照＋frozen-candidates.json）")
    h2_freeze_p.add_argument(
        "--allow-repo", action="append", required=True,
        help="public 允許清單中的 repo（github.com/<owner>/<repo>），可重複指定")
    h2_freeze_p.add_argument(
        "--deny-terms", default=None,
        help="私有字詞清單檔（一行一個，不分大小寫子字串比對）；不進 repo")
    h2_freeze_p.add_argument(
        "--snapshot", default=None, help="沿用既有索引快照重跑（驗證可重現性）；省略時複製現行索引")
    h2_freeze_p.set_defaults(func=_h2_freeze)
    h2_run_p = h2_sub.add_parser(
        "run", help="#167：在凍結候選集上跑 A／B／C（可續跑；C 送 TypeSafe 前再掃一次 payload）")
    h2_run_p.add_argument("--frozen", required=True, help="frozen-candidates.json")
    h2_run_p.add_argument("--split-file", required=True, help="JSON：{\"dev\": [...], \"hidden\": [...]}")
    h2_run_p.add_argument("--split", choices=("dev", "hidden", "qualification"), required=True)
    h2_run_p.add_argument("--arms", default="A,B,C")
    h2_run_p.add_argument("--out", required=True, help="records JSONL（私有位置）")
    h2_run_p.add_argument("--deny-terms", default=None, help="私有字詞清單（C 組送出前掃描用）")
    h2_run_p.add_argument("--stability", action="store_true",
                          help="只對 hidden 依協定 seed 抽出的題目（v4：8 題；v4.1：10 題）重跑 B、C 一次（repeat=1）")
    h2_run_p.add_argument("--b-model", default="sonnet")
    h2_run_p.add_argument("--protocol", choices=("v4", "v4.1", "v5"), default="v4",
                          help="協定版本：決定 C 問法版本與穩定性抽樣（預設 v4，第一輪）；v5 提供 R（R75-slot-v1）與 L 組")
    h2_run_p.add_argument("--l-model", default="gpt-6-luna", help="v5 L 對照組的 Codex 模型")
    h2_run_p.add_argument("--l-effort", default="max", help="v5 L 對照組的 reasoning effort")
    h2_run_p.add_argument("--c-revision", default=None,
                          help="覆寫 C 問法版本（例如 v4.1 在 dev 修訂後的 rev3）；省略時依協定")
    h2_run_p.set_defaults(func=_h2_run)
    h2_score_p = h2_sub.add_parser("score", help="#167：計分並依協定門檻判定 go／no-go（確定性）")
    h2_score_p.add_argument("--frozen", required=True)
    h2_score_p.add_argument("--gold", required=True, help="gold-final.json（私有）")
    h2_score_p.add_argument("--split-file", required=True)
    h2_score_p.add_argument("--split", choices=("dev", "hidden", "qualification"), required=True)
    h2_score_p.add_argument("--records", required=True)
    h2_score_p.add_argument("--protocol", choices=("v4", "v4.1", "v5"), default="v4",
                            help="v4：第一輪門檻；v4.1：分層計分，只看 C 對 A、C 本身與隱私；v5：R75 對 A 的排序門檻，L 只報告")
    h2_score_p.set_defaults(func=_h2_score)
    h2_split_p = h2_sub.add_parser(
        "split", help="v4.1：gold 完成後依 empty／non-empty 分層，用事先登錄的 seed 抽出 dev／hidden（確定性）")
    h2_split_p.add_argument("--frozen", required=True)
    h2_split_p.add_argument("--gold", required=True, help="gold-final.json（私有）")
    h2_split_p.add_argument("--seed", default=None, help="事先登錄的抽樣 seed（v4.1 必填）")
    h2_split_p.add_argument("--protocol", choices=("v4.1", "v5"), default="v4.1",
                            help="v4.1：分層抽 dev／hidden；v5：依凍結集順序取前 n 題 non-empty")
    h2_split_p.add_argument("--n", type=int, default=60, help="v5 qualification 題數")
    h2_split_p.add_argument("--out", required=True, help="split JSON（私有位置）")
    h2_split_p.set_defaults(func=_h2_split)

    task_memory_p = memory_subparsers.add_parser(
        "task-memory",
        help="Cortex task-memory JSON protocol（唯讀、project scoped）",
    )
    task_memory_sub = task_memory_p.add_subparsers(
        dest="task_memory_command", required=True
    )
    for command, help_text in (
        ("provide", "從 stdin envelope 產生 task-memory payload，合格的公開 Cortex 任務預設使用 JEV R75"),
        ("fetch", "依原 envelope、manifest 與 note_id 取回 note"),
    ):
        task_memory_cmd = task_memory_sub.add_parser(command, help=help_text, description=help_text)
        task_memory_cmd.add_argument(
            "--memory-root",
            default=None,
            help="Hippo memory root；省略時採 HIPPO_MEMORY_ROOT／既有預設",
        )
        task_memory_cmd.add_argument(
            "--timeout-seconds",
            type=_task_memory_timeout_arg,
            default=10.0,
            help="provider 執行上限（0.05–60 秒，預設 10）",
        )
        task_memory_cmd.set_defaults(func=_task_memory_protocol)

    index_p = memory_subparsers.add_parser("index", help="檢索索引維護")
    index_subparsers = index_p.add_subparsers(dest="index_command", required=True)
    index_verify = index_subparsers.add_parser(
        "verify", help="三方對賬：filesystem census × coverage 報表 × index DB 反查")
    index_verify.add_argument("--memory-root", required=True)
    index_verify.set_defaults(func=_index_verify)

    registry_p = memory_subparsers.add_parser("registry", help="project registry 維運（#117）")
    registry_subparsers = registry_p.add_subparsers(dest="registry_command", required=True)
    backfill_remotes_p = registry_subparsers.add_parser(
        "backfill-remotes",
        help="一次性為既有 project 探測 roots 的 origin remote 並補進 generated registry "
             "（#117）。預設 dry-run 只輸出計畫；--apply 才寫入，寫前備份並輸出回復指令；冪等。")
    backfill_remotes_p.add_argument(
        "--memory-root", default=None,
        help="由 memory root 推導 registry／projects.yaml 預設位置（同 importer）；"
             "省略時用 paths 預設（~/.agents/config）。")
    backfill_remotes_p.add_argument(
        "--registry", default=None, help="generated registry 路徑（覆寫預設 project-hippo.yaml）。")
    backfill_remotes_p.add_argument(
        "--projects", default=None, help="legacy manual projects.yaml 路徑（只讀，不改寫）。")
    bgroup_remotes = backfill_remotes_p.add_mutually_exclusive_group()
    bgroup_remotes.add_argument("--dry-run", action="store_true")
    bgroup_remotes.add_argument("--apply", action="store_true")
    backfill_remotes_p.set_defaults(func=_registry_backfill_remotes)

    wakeup_p = memory_subparsers.add_parser("wakeup")
    wakeup_p.add_argument("--memory-root", default=str(paths.memory_root()))
    wakeup_p.add_argument("--project", default=None)
    wakeup_p.add_argument("--cwd", default=None)
    wakeup_p.add_argument("--k", type=int, default=8)
    wakeup_p.add_argument("--char-budget", type=int, default=8000)
    wakeup_p.add_argument("--now", default=None)
    wakeup_p.set_defaults(func=_wakeup)

    syncback = memory_subparsers.add_parser("syncback")
    syncback_subparsers = syncback.add_subparsers(dest="syncback_command", required=True)
    syncback_check = syncback_subparsers.add_parser("check")
    syncback_check.add_argument("--repo-root", default=".")
    syncback_check.add_argument("--no-run-tests", action="store_true")
    syncback_check.add_argument("--json", action="store_true")
    syncback_check.add_argument("--now", default=None)
    syncback_check.set_defaults(func=_syncback)

    knowledge = memory_subparsers.add_parser("knowledge")
    knowledge_subparsers = knowledge.add_subparsers(dest="knowledge_command", required=True)
    prune = knowledge_subparsers.add_parser("prune-noise")
    prune.add_argument("--memory-root", required=True)
    prune.add_argument("--now", default=None)
    prune.add_argument(
        "--instruction-root", action="append", default=None,
        help="agent-instruction doc root/file (CLAUDE.md/AGENTS.md/GEMINI.md). Repeatable. "
             "When given, enables doc-fragment pruning against that corpus; omit to disable.")
    prune.add_argument(
        "--project", action="append", default=None,
        help="restrict pruning to these project(s). Repeatable; omit to scan all projects.")
    prune.add_argument(
        "--paths", default=None,
        help="固定清單檔：每行一個 knowledge slice 絕對路徑（# 開頭與空行忽略）。"
             "給定時清單即刪除權威，且與 --instruction-root/--project 互斥。")
    group = prune.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--apply", action="store_true")
    prune.set_defaults(func=_prune_noise)

    retitle = knowledge_subparsers.add_parser("retitle-untitled")
    retitle.add_argument("--memory-root", required=True)
    retitle.add_argument("--now", default=None)
    retitle.add_argument(
        "--instruction-root", action="append", default=None,
        help="agent-instruction doc root/file; builds the doc-fragment guard corpus so "
             "instruction fragments are skipped (left for prune-noise) instead of retitled.")
    retitle.add_argument(
        "--project", action="append", default=None,
        help="restrict retitling to these project(s). Repeatable; omit to scan all projects.")
    rgroup = retitle.add_mutually_exclusive_group()
    rgroup.add_argument("--dry-run", action="store_true")
    rgroup.add_argument("--apply", action="store_true")
    retitle.set_defaults(func=_retitle_untitled)

    rekey_p = knowledge_subparsers.add_parser("rekey")
    rekey_p.add_argument("--memory-root", required=True)
    rekey_p.add_argument("--from", dest="from_key", required=True,
                         help="舊 project key（可含 '/'，嚴格相等比對）。")
    rekey_p.add_argument("--to", dest="to_slug", required=True,
                         help="新短 slug（path-safe，不得含 '/'）。")
    rekey_p.add_argument("--now", default=None)
    kgroup = rekey_p.add_mutually_exclusive_group()
    kgroup.add_argument("--dry-run", action="store_true")
    kgroup.add_argument("--apply", action="store_true")
    rekey_p.set_defaults(func=_rekey)

    bucket_report_p = knowledge_subparsers.add_parser(
        "bucket-report",
        help="唯讀 impact report（#117）：以 union registry（預設疊加 registry backfill-remotes "
             "的補登計畫）重新推導各 knowledge note 的目標 slug，列出哪些 bucket 會併到哪個 "
             "slug、各幾筆與 _unknown 成因分類；不搬檔、不寫任何檔案。")
    bucket_report_p.add_argument("--memory-root", required=True)
    bucket_report_p.add_argument(
        "--registry", default=None, help="generated registry 路徑（覆寫預設 project-hippo.yaml）。")
    bucket_report_p.add_argument(
        "--projects", default=None, help="legacy manual projects.yaml 路徑。")
    bucket_report_p.add_argument(
        "--no-backfill-overlay", action="store_true",
        help="只用現況 registry 推導，不疊加 backfill-remotes 的補登計畫。")
    bucket_report_p.set_defaults(func=_knowledge_bucket_report)

    entity_hubs_p = knowledge_subparsers.add_parser(
        "entity-hubs",
        help="entity hub 同步：mentions 物化斷鏈的常態維護（#107）。"
             "dry-run（預設）只回報缺頁/待刷清單，有待辦即 exit 1 供排程檢查。")
    entity_hubs_p.add_argument("--memory-root", required=True)
    entity_hubs_p.add_argument("--now", default=None)
    egroup = entity_hubs_p.add_mutually_exclusive_group()
    egroup.add_argument("--dry-run", action="store_true")
    egroup.add_argument("--apply", action="store_true")
    entity_hubs_p.set_defaults(func=_entity_hubs)

    normalize_tags_p = knowledge_subparsers.add_parser(
        "normalize-tags",
        help="一次性正規化 knowledge slice frontmatter 中的非字串 tags (#109)",
    )
    normalize_tags_p.add_argument("--memory-root", required=True)
    ngroup = normalize_tags_p.add_mutually_exclusive_group()
    ngroup.add_argument("--dry-run", action="store_true")
    ngroup.add_argument("--apply", action="store_true")
    normalize_tags_p.set_defaults(func=_normalize_tags)

    backfill_provenance_p = knowledge_subparsers.add_parser(
        "backfill-provenance",
        help="一次性回填 provenance.commit（近似）與 cites，fix 1b/1c migration (#136)",
    )
    backfill_provenance_p.add_argument("--memory-root", required=True)
    backfill_provenance_p.add_argument(
        "--project", default=None,
        help="restrict backfill to this project slug; omit to scan all projects.")
    bgroup = backfill_provenance_p.add_mutually_exclusive_group()
    bgroup.add_argument("--dry-run", action="store_true")
    bgroup.add_argument("--apply", action="store_true")
    backfill_provenance_p.set_defaults(func=_backfill_provenance)

    mark_episodic_p = knowledge_subparsers.add_parser(
        "mark-episodic",
        help="一次性把既存 session 狀態 knowledge note 降層 episodic（可 --revert），fix 4 migration (#136)",
    )
    mark_episodic_p.add_argument("--memory-root", required=True)
    mark_episodic_p.add_argument("--now", default=None)
    mark_episodic_p.add_argument(
        "--project", default=None,
        help="restrict mark-episodic to this project slug; omit to scan all projects.")
    mark_episodic_p.add_argument(
        "--revert", default=None, metavar="SLICE_ID",
        help=(
            "還原單一 slice：episodic -> knowledge，移除 episodic_reason 與 "
            "episodic_demoted_by。只還原本指令 --apply 降層過的 note；找不到"
            "該 slice，或該 slice 是 episodic 但沒有 mark-episodic 標記"
            "（例如 pipeline 直接降的層）時皆 exit 1。"
        ))
    mgroup = mark_episodic_p.add_mutually_exclusive_group()
    mgroup.add_argument("--dry-run", action="store_true")
    mgroup.add_argument("--apply", action="store_true")
    mark_episodic_p.set_defaults(func=_mark_episodic)

    link_supersedes_p = knowledge_subparsers.add_parser(
        "link-supersedes",
        help="一次性回填跨 session 同主題 supersedes（auto/review 分層），fix 2b migration (#136)",
    )
    link_supersedes_p.add_argument("--memory-root", required=True)
    link_supersedes_p.add_argument("--now", default=None)
    link_supersedes_p.add_argument(
        "--tier", choices=("auto", "review"), default="auto",
        help="--apply 要寫入哪一層。只有 auto（預設，雙向唯一的同名配對）可以 "
             "--apply；--apply --tier review 一律拒絕（exit 2）——review 層是「要人"
             "決定」的模糊配對，勾選報表後改用 --accept 套用。")
    lgroup = link_supersedes_p.add_mutually_exclusive_group()
    lgroup.add_argument("--dry-run", action="store_true")
    lgroup.add_argument("--apply", action="store_true")
    lgroup.add_argument(
        "--accept", default=None, metavar="REPORT.jsonl",
        help="套用報表中 accept 為 true 的那幾行（與 --apply 互斥）。")
    link_supersedes_p.set_defaults(func=_link_supersedes)

    usage_p = memory_subparsers.add_parser("usage")
    # Let argparse accept `hippo usage mark-applied --memory-root ...`; the report path
    # still errors with exit 2 when the flag is omitted.
    usage_p.add_argument("--memory-root", default=None)
    usage_p.add_argument("--since", default=None)
    usage_p.add_argument("--json", action="store_true")
    usage_p.set_defaults(func=_memory_usage)
    usage_sub = usage_p.add_subparsers(dest="usage_command")
    funnel_p = usage_sub.add_parser(
        "funnel", help="session 層級 offered→read→applied 漏斗報表"
    )
    funnel_p.add_argument("--memory-root", required=True)
    funnel_p.add_argument("--since", default=None)
    funnel_p.add_argument("--json", action="store_true")
    noise_mode = funnel_p.add_mutually_exclusive_group()
    noise_mode.add_argument(
        "--exclude-noise",
        dest="exclude_noise",
        action="store_true",
        help="將 processing ledger 最終 state=no-findings 的 session 排除於主指標；仍輸出兩組數字",
    )
    noise_mode.add_argument(
        "--include-noise",
        dest="exclude_noise",
        action="store_false",
        help="以含 no-findings 噪音的 session 組作為主指標；仍輸出兩組數字",
    )
    funnel_p.set_defaults(func=_memory_usage_funnel, exclude_noise=True)
    mark_applied_p = usage_sub.add_parser(
        "mark-applied", help="記錄 applied 顯式訊號（agent structured acknowledgement，契約 8）"
    )
    mark_applied_p.add_argument("--memory-root", required=True)
    mark_applied_p.add_argument("--session-id", required=True)
    mark_applied_p.add_argument("--slice-id", required=True)
    mark_applied_p.add_argument("--tool", required=True)
    mark_applied_p.set_defaults(func=_usage_mark_applied)

    locks_p = memory_subparsers.add_parser("locks", help="runtime lock 維運")
    locks_sub = locks_p.add_subparsers(dest="locks_command", required=True)
    locks_cleanup = locks_sub.add_parser(
        "cleanup-legacy",
        help="一次性清理 legacy per-session lock 檔（僅維護窗口；預設 dry-run）",
    )
    locks_cleanup.add_argument("--memory-root", required=True)
    locks_cleanup.add_argument("--apply", action="store_true")
    locks_cleanup.set_defaults(func=_locks_cleanup_legacy)

    archive_p = memory_subparsers.add_parser("archive", help="archive 維運（#151 容量回收）")
    archive_sub = archive_p.add_subparsers(dest="archive_command", required=True)
    archive_gc = archive_sub.add_parser(
        "gc",
        help="回收對應 session 已落成 knowledge 的 archive/sessions、archive/fragments 衍生副本"
             "（以 processing ledger 為準；archive/queue raw capture 一律保留；預設 dry-run，--apply 才刪）",
    )
    archive_gc.add_argument("--memory-root", required=True)
    archive_gc.add_argument(
        "--retention-days", type=_retention_days_arg, default=7.0,
        help="安全保留窗：落成時間或檔案 mtime 未滿 N 天者保留（預設 7；0 表示不保留）")
    archive_gc.add_argument(
        "--include-no-findings", action="store_true",
        help="把 no-findings（已蒸餾但未產出 knowledge）的 session 也視為可回收；預設只收 promoted")
    archive_gc.add_argument(
        "--list-out", default=None,
        help="刪除清單寫入此檔（每行 <相對路徑>\\t<bytes>\\t<session_key>）；未給時清單列在 JSON 報告")
    archive_gc.add_argument("--now", default=None, help="ISO8601 時間戳；未給時取當下 UTC")
    archive_gc_mode = archive_gc.add_mutually_exclusive_group()
    archive_gc_mode.add_argument("--dry-run", action="store_true", help="只產出報告（預設行為）")
    archive_gc_mode.add_argument(
        "--apply", action="store_true",
        help="實際刪除（需取得 dream lock；dream run 進行中則拒絕）")
    archive_gc.set_defaults(func=_archive_gc)

    ledger_p = memory_subparsers.add_parser("ledger", help="append-only ledger 維運")
    ledger_sub = ledger_p.add_subparsers(dest="ledger_command", required=True)
    ledger_repair = ledger_sub.add_parser(
        "repair",
        help="修復 ledger 撕裂行（僅維護窗口；預設 dry-run）",
    )
    ledger_repair.add_argument("--memory-root", required=True)
    ledger_repair.add_argument("--apply", action="store_true")
    ledger_repair.add_argument("--now", default=None,
                               help="ISO8601 時間戳；未給時取當下 UTC")
    ledger_repair.set_defaults(func=_ledger_repair)

    requeue_p = memory_subparsers.add_parser(
        "requeue", help="把 parked session 送回 split 重走 promote（#15 恢復路徑）"
    )
    requeue_p.add_argument("session_key", nargs="?", default=None,
                           help="session key（如 claude:s1）；與 --all-parked 擇一")
    requeue_p.add_argument("--all-parked", action="store_true",
                           help="requeue 全部 parked sessions")
    requeue_p.add_argument("--memory-root", required=True)
    requeue_p.add_argument("--reason", default="",
                           help="requeue 原因（記入 ledger requeue_reason）")
    requeue_p.add_argument("--now", default=None)
    requeue_p.set_defaults(func=_requeue)

    recall_p = memory_subparsers.add_parser(
        "recall", help="任務相關記憶 shortlist（跨 CLI consumer API；記 offered，含 tool 歸因）")
    recall_p.add_argument("--memory-root", default=str(paths.memory_root()))
    recall_p.add_argument("--cwd", default=None)
    recall_p.add_argument("--prompt", required=True)
    recall_p.add_argument("--tool", required=True, type=_tool_arg)
    recall_p.add_argument("--session-id", required=True)
    recall_p.set_defaults(func=_recall)

    shortlist_p = memory_subparsers.add_parser(
        "shortlist", help="push shortlist 基準線：凍結 query 集評估與待標註骨架（#158）")
    shortlist_sub = shortlist_p.add_subparsers(dest="shortlist_command", required=True)
    shortlist_eval_p = shortlist_sub.add_parser(
        "eval",
        help="讀凍結 query 集，輸出 Precision@3／Noise@3／Relevant-missed@12／注入字元量"
             "（確定性、可重現；不讀 runtime config、不呼叫 LLM）")
    shortlist_eval_p.add_argument(
        "--queries", required=True, help="凍結 query 集 JSON（格式見 docs/push-shadow-baseline.md）")
    shortlist_eval_p.add_argument(
        "--min-score", type=_shortlist_min_score_arg, default=None,
        help="收窄門檻：只保留 score（= -bm25）>= 此值者；預設 0＝不設門檻")
    shortlist_eval_p.add_argument(
        "--max-k", type=_shortlist_max_k_arg, default=None,
        help="收窄後最多保留幾則（0–3，只從 baseline 前 3 則內取）；預設 1")
    shortlist_eval_p.add_argument(
        "--sweep", type=_shortlist_sweep_arg, default=None,
        help="門檻校準：auto（樣本內所有 score 值）或逗號分隔的門檻清單；輸出推薦門檻")
    shortlist_eval_p.add_argument("--json", action="store_true")
    shortlist_eval_p.set_defaults(func=_shortlist_eval)
    shortlist_freeze_p = shortlist_sub.add_parser(
        "freeze",
        help="唯讀：沿 prompt hook 同一條候選路徑（BM25 top-12＋同主題折疊），輸出待標註的凍結 query 集骨架")
    shortlist_freeze_p.add_argument("--memory-root", required=True)
    shortlist_freeze_p.add_argument("--project", required=True)
    shortlist_freeze_p.add_argument(
        "--queries-file", required=True, help="純文字，一行一個 query；空行與 # 開頭略過")
    shortlist_freeze_p.add_argument(
        "--annotator", required=True, type=_nonblank_arg("--annotator"), help="標註者（寫入凍結集；不可空白）")
    shortlist_freeze_p.add_argument(
        "--method", required=True, type=_nonblank_arg("--method"), help="標註方法說明（寫入凍結集；不可空白）")
    shortlist_freeze_p.add_argument("--name", default="frozen-queries")
    shortlist_freeze_p.add_argument(
        "--tool", default="claude-code", type=_tool_arg, help="計算注入字元量時採用的 hook tool")
    shortlist_freeze_p.add_argument(
        "--out", default=None,
        help="輸出檔路徑；父目錄不存在時自動建立（比照 replay／upgrade plan），既有檔案會被覆寫；"
             "寫入失敗時 stderr 回報並 exit 1。省略時印到 stdout")
    shortlist_freeze_p.set_defaults(func=_shortlist_freeze)

    show_p = memory_subparsers.add_parser(
        "show", help="印出一筆 knowledge note；--agent 只印精簡 header＋body（省 ~70%% token）")
    show_p.add_argument("ref", help="slice_id 或檔案路徑")
    show_p.add_argument("--memory-root", required=True)
    show_p.add_argument("--agent", action="store_true")
    show_p.add_argument("--tool", default=None)
    show_p.add_argument("--session-id", default=None)
    show_p.set_defaults(func=_show)

    followups_p = memory_subparsers.add_parser(
        "followups", help="follow-up ledger：list/verify/close/extract（issue #136 fix 5）")
    followups_subparsers = followups_p.add_subparsers(dest="followups_command", required=True)

    followups_list = followups_subparsers.add_parser("list", help="列出 follow-up ledger 項目")
    followups_list.add_argument("--memory-root", required=True)
    followups_list.add_argument("--project", default=None)
    followups_list.add_argument("--status", choices=["open", "all"], default="open")
    followups_list.add_argument("--json", action="store_true")
    followups_list.set_defaults(func=_followups_list)

    followups_verify = followups_subparsers.add_parser(
        "verify", help="唯讀重查每筆 follow-up 引用的 file:line，過時值已不在則自動關閉")
    followups_verify.add_argument("--memory-root", required=True)
    followups_verify.add_argument("--project", default=None)
    followups_verify.set_defaults(func=_followups_verify)

    followups_close = followups_subparsers.add_parser("close", help="手動關閉一筆 follow-up")
    followups_close.add_argument("id")
    followups_close.add_argument("--memory-root", required=True)
    followups_close.add_argument("--reason", required=True)
    followups_close.set_defaults(func=_followups_close)

    followups_extract = followups_subparsers.add_parser(
        "extract", help="從 knowledge notes 抽取可行動語句；預設 dry-run，--apply 才落 ledger")
    followups_extract.add_argument("--memory-root", required=True)
    followups_extract.add_argument("--project", default=None)
    followups_extract_mode = followups_extract.add_mutually_exclusive_group()
    followups_extract_mode.add_argument("--dry-run", action="store_true")
    followups_extract_mode.add_argument("--apply", action="store_true")
    followups_extract.set_defaults(func=_followups_extract)

    outcome_p = memory_subparsers.add_parser("outcome", help="離線工程結果匯入、重播與唯讀查詢")
    outcome_sub = outcome_p.add_subparsers(dest="outcome_command", required=True)
    outcome_import = outcome_sub.add_parser("import", help="驗證快照並匯入工程結果")
    outcome_import.add_argument("--file", required=True)
    outcome_import.add_argument("--sha256", required=True)
    outcome_import.add_argument("--repo", required=True)
    outcome_import.add_argument("--memory-root", required=True)
    outcome_import.set_defaults(func=_outcome_import)
    outcome_replay = outcome_sub.add_parser("replay", help="從同一摘要快照重播指定 ID 或行號區間")
    outcome_replay.add_argument("--file", required=True)
    outcome_replay.add_argument("--sha256", required=True)
    outcome_replay.add_argument("--repo", required=True)
    outcome_replay.add_argument("--memory-root", required=True)
    replay_selector = outcome_replay.add_mutually_exclusive_group(required=True)
    replay_selector.add_argument("--id")
    replay_selector.add_argument("--from-line", type=int)
    outcome_replay.add_argument("--to-line", type=int)
    outcome_replay.set_defaults(func=_outcome_replay)
    outcome_show = outcome_sub.add_parser("show", help="唯讀顯示工程結果 ledger")
    outcome_show.add_argument("--memory-root", required=True)
    outcome_show.add_argument("--repo")
    outcome_show.set_defaults(func=_outcome_show)

    return parser


def _outcome_store(args):
    from paulsha_hippo.outcome_store import OutcomeStore
    return OutcomeStore(args.memory_root)


def _outcome_import(args):
    try:
        result = _outcome_store(args).import_file(args.file, expected_sha256=args.sha256, repo=args.repo)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"hippo outcome import: failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


def _outcome_replay(args):
    if args.id is not None and args.to_line is not None:
        print("hippo outcome replay: --id cannot be combined with line bounds", file=sys.stderr)
        return 2
    if args.id is not None:
        start = end = None
    else:
        start, end = args.from_line, args.to_line
        if end is None:
            print("hippo outcome replay: --to-line is required with --from-line", file=sys.stderr)
            return 2
    try:
        result = _outcome_store(args).replay(args.file, expected_sha256=args.sha256, repo=args.repo, outcome_id=args.id, start_line=start, end_line=end)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"hippo outcome replay: failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


def _outcome_show(args):
    try:
        from paulsha_hippo.outcome_store import OutcomeStore
        result = OutcomeStore(args.memory_root, create=False).show(repo=args.repo)
    except (OSError, sqlite3.Error) as exc:
        print(f"hippo outcome show: failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    return 0


def _dry_run_policy(args: argparse.Namespace) -> int:
    payload = _read_payload(args.payload_file)
    policy = _load_policy(args.override)
    result = _check(payload, session_ref=args.session_id, project_slug=args.project, policy=policy)
    summary = _summary(
        result,
        skipped_overrides=_skipped_overrides(
            payload,
            policy=policy,
            session_ref=args.session_id,
            boundary=BOUNDARY,
        ),
        override_path=args.override,
    )
    print(json.dumps(summary, sort_keys=True))
    return 0


def _replay(args: argparse.Namespace) -> int:
    payload = _read_payload(args.payload_file)
    policy = _load_policy(args.override)
    result = _check(payload, session_ref=args.session, project_slug=args.project, policy=policy)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_artifact(result), encoding="utf-8")
    _append_replay_audit(result, session_ref=args.session, audit_path=_replay_audit_path(out))
    summary = _summary(
        result,
        skipped_overrides=_skipped_overrides(
            payload,
            policy=policy,
            session_ref=args.session,
            boundary=BOUNDARY,
        ),
        override_path=args.override,
    )
    summary["out"] = str(out)
    print(json.dumps(summary, sort_keys=True))
    return 0


def _janitor_scan(args: argparse.Namespace) -> int:
    from .janitor import cli as janitor_cli
    return janitor_cli.run(args)


def _atomize(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from .atomizer.cli import run as atomize_run

    if args.now is None:
        args.now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return atomize_run(args)


def _recovery(args: argparse.Namespace) -> int:
    from . import recovery

    if args.recovery_command == "plan":
        manifest = recovery.create_plan(
            args.memory_root,
            manifest_path=args.manifest,
            source_manifest_path=args.source_manifest,
            batch_size=args.batch_size,
            baseline_count=args.baseline_count,
        )
        print(json.dumps({"manifest": str(manifest)}, ensure_ascii=False, sort_keys=True))
        return 0
    if args.recovery_command == "rollback":
        result = recovery.rollback_plan(args.manifest)
    else:
        result = recovery.apply_plan(
            args.manifest,
            resume=args.recovery_command == "resume",
        )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


def _dream(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from .dream.cli import run as dream_run

    if getattr(args, "now", None) is None:
        args.now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return dream_run(args)


def _skillopt(args: argparse.Namespace) -> int:
    from .skillopt import cli as skillopt_cli

    return skillopt_cli.run(args)


def _bundle(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from .replay.cli import run as bundle_run

    if args.now is None:
        args.now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return bundle_run(args)


def _search(args: argparse.Namespace) -> int:
    from .moc.cli import run as search_run

    return search_run(args)


def _task_memory_timeout_arg(value: str) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("timeout must be a number") from exc
    if not math.isfinite(seconds) or not 0.05 <= seconds <= 60.0:
        raise argparse.ArgumentTypeError("timeout must be between 0.05 and 60 seconds")
    return seconds


def _task_memory_protocol(args: argparse.Namespace) -> int:
    """CLI subprocess boundary: stdout carries JSON only; stderr carries code only."""

    import io
    import logging
    import sys
    from contextlib import redirect_stderr

    from .task_memory_provider import (
        TaskMemoryProvider,
        TaskMemoryProviderError,
        deadline,
        parse_protocol_json,
        read_stdin_bounded,
        serialize_protocol_json,
    )

    previous_logging_disable = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        # Legacy path resolution can emit a deprecation notice directly to
        # stderr. Protocol callers must receive only the bounded error code.
        with redirect_stderr(io.StringIO()):
            provider = TaskMemoryProvider(memory_root=args.memory_root or paths.memory_root(), defer_shadow=True)
            with deadline(args.timeout_seconds):
                request = parse_protocol_json(read_stdin_bounded(sys.stdin))
                if args.task_memory_command == "provide":
                    response = provider.provide(request)
                elif args.task_memory_command == "fetch":
                    response = provider.fetch(request)
                else:
                    raise TaskMemoryProviderError("invalid-request")
                encoded = serialize_protocol_json(response)
        _write_task_memory_stdout(sys.stdout, encoded)
        if provider.pending_shadow is not None:
            # #176：正式輸出寫出之後才起背景 shadow；任何失敗都不影響 exit code
            try:
                sys.stdout.flush()
                from .task_memory_rerank import spawn_detached

                spawn_detached(provider.memory_root, provider.pending_shadow)
            except Exception:  # noqa: BLE001
                pass
        return 0
    except TaskMemoryProviderError as exc:
        sys.stderr.write(f"hippo-task-memory: {exc.code}\n")
        return exc.exit_code
    except TimeoutError:
        sys.stderr.write("hippo-task-memory: timeout\n")
        return 11
    except Exception:
        sys.stderr.write("hippo-task-memory: provider-error\n")
        return 18
    finally:
        logging.disable(previous_logging_disable)


def _write_task_memory_stdout(stream, encoded: bytes) -> None:
    binary = getattr(stream, "buffer", None)
    if binary is not None:
        binary.write(encoded)
        binary.flush()
        return
    stream.write(encoded.decode("utf-8"))
    stream.flush()


def _registry_paths(args: argparse.Namespace) -> tuple[Path, Path]:
    from .importer.config import default_projects_path
    from .importer.registry import default_registry_path

    memory_root = getattr(args, "memory_root", None)
    registry = Path(args.registry) if args.registry else default_registry_path(memory_root)
    projects = Path(args.projects) if args.projects else default_projects_path(memory_root)
    return registry, projects


def _registry_backfill_remotes(args: argparse.Namespace) -> int:
    """`hippo registry backfill-remotes`：既有 registry 的 remotes 一次性補登（#117）。"""
    from .importer import remote_backfill
    from .importer.registry import load_union_projects_config

    registry_path, projects_path = _registry_paths(args)
    apply = bool(getattr(args, "apply", False))
    items = remote_backfill.plan_remote_backfill(
        load_union_projects_config(projects_path, registry_path)
    )
    report = {
        "mode": "apply" if apply else "dry-run",
        "registry": str(registry_path),
        "projects": str(projects_path),
        "items": items,
        "summary": remote_backfill.summarize_plan(items),
        "changed": False,
        "backup": None,
        "restore": None,
    }
    exit_code = 0
    if apply:
        messages = {
            "written": "已寫入 registry；回復請執行 restore 指令（會一併捨棄之後其他 writer 的寫入）。",
            "unchanged": "寫入當下 registry 已是目標狀態（可能已由其他行程補上），未變更。",
            "nothing-to-add": "計畫中沒有需要補登的 remote，未變更。",
        }
        try:
            report.update(remote_backfill.apply_remote_backfill(items, registry_path))
        except (OSError, ValueError) as exc:
            report["error"] = str(exc)
            exit_code = 1
        else:
            status = report["write_status"]
            if status == "refused-schema":
                report["error"] = (
                    "registry 的 schema_version 高於本 producer 支援版本，拒絕寫入（避免降級刪除新版欄位）。"
                )
                exit_code = 1
            else:
                report["message"] = messages.get(status, "")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return exit_code


def _knowledge_bucket_report(args: argparse.Namespace) -> int:
    """`hippo knowledge bucket-report`：bucket 合併 dry-run impact report（#117，唯讀）。"""
    from . import bucket_report
    from .importer import remote_backfill
    from .importer.registry import load_union_projects_config

    registry_path, projects_path = _registry_paths(args)
    projects = load_union_projects_config(projects_path, registry_path)
    planned: list[dict] = []
    if not args.no_backfill_overlay:
        additions = remote_backfill.planned_additions(remote_backfill.plan_remote_backfill(projects))
        planned = [{"slug": entry.slug, "remotes": list(entry.remotes)} for entry in additions]
        projects = remote_backfill.overlay_additions(projects, additions)
    report = bucket_report.build_bucket_report(
        Path(args.memory_root), projects, planned_remote_backfill=planned
    )
    report["registry"] = str(registry_path)
    report["projects"] = str(projects_path)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _index_verify(args: argparse.Namespace) -> int:
    from .moc.cli import run_index_verify

    return run_index_verify(args)


def _wakeup(args: argparse.Namespace) -> int:
    from .wakeup import cli as wakeup_cli

    return wakeup_cli.run(args)


def _syncback(args: argparse.Namespace) -> int:
    from .syncback import cli as syncback_cli

    return syncback_cli.run(args)


def _write_manifest(manifest: Path, rows: list[dict]) -> None:
    # Atomic replace so the manifest is never left half-written (#139 finding 2).
    payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    tmp = manifest.with_name(f".{manifest.name}.tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(manifest)


def _prune_noise(args: argparse.Namespace) -> int:
    from .instruction_corpus import corpus_for_roots

    root = Path(args.memory_root)
    now = (args.now or datetime.now(timezone.utc).isoformat()).replace("+00:00", "Z")
    apply = bool(getattr(args, "apply", False))
    paths_file = getattr(args, "paths", None)
    if paths_file:
        if getattr(args, "instruction_root", None) or getattr(args, "project", None):
            print("error: --paths 與 --instruction-root/--project 互斥", file=sys.stderr)
            return 2
        return _prune_listed(root, Path(paths_file), now=now, apply=apply)
    corpus = corpus_for_roots(getattr(args, "instruction_root", None))
    projects = getattr(args, "project", None)
    knowledge = root / "knowledge"

    # Phase 1: scan + classify only. No deletes yet — build the full candidate list.
    rows: list[dict] = []
    for path in sorted(knowledge.rglob("*.md")):
        if path.name.endswith("-moc.md"):
            continue
        try:
            fm, body = _fio.read(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            # Unreadable/non-UTF-8 slice: cannot classify, so never delete it. When a
            # project filter is set we cannot confirm scope, so skip rather than record.
            if projects:
                continue
            rows.append({"slice_id": "", "project": "", "path": str(path),
                         "reason": "unreadable", "status": "error", "error": str(exc)})
            continue
        if fm.get("memory_layer") != "knowledge":
            continue
        if projects and str(fm.get("project", "")) not in projects:
            continue
        verdict = classify_noise(fm, body, doc_corpus=corpus)
        if not verdict.is_noise:
            continue
        rows.append({"slice_id": str(fm.get("slice_id", "")), "project": str(fm.get("project", "")),
                     "path": str(path), "reason": verdict.reason,
                     "status": "planned" if apply else "dry-run"})

    ledger_dir = root / "runtime" / "ledger"
    ledger_dir.mkdir(parents=True, exist_ok=True)
    safe_now = now.replace(":", "")  # strip ':' for filesystem-safe filename; Z-normalized so no '+'
    manifest = ledger_dir / f"prune-{safe_now}.jsonl"

    # Phase 2: persist the planned manifest BEFORE any unlink, so a later failure can
    # never leave deletes without a durable audit record (#139 finding 2).
    _write_manifest(manifest, rows)

    # Phase 3: delete, updating each row's status, then atomically rewrite the manifest.
    if apply:
        deleted = False
        for row in rows:
            if row["status"] != "planned":
                continue
            try:
                Path(row["path"]).unlink()
                row["status"] = "deleted"
                deleted = True
            except OSError as exc:
                row["status"] = "error"
                row["error"] = str(exc)
        _write_manifest(manifest, rows)
        if deleted:
            _moc_builder.build_mocs(root, now=now)

    stats = Counter(r["reason"] for r in rows)
    print(json.dumps({"scanned_noise": len(rows), "applied": apply, "by_reason": dict(stats),
                      "manifest": str(manifest)}, ensure_ascii=False))
    return 0


def _prune_listed(root: Path, paths_file: Path, *, now: str, apply: bool) -> int:
    knowledge = (root / "knowledge").resolve()
    try:
        raw_lines = paths_file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: cannot read --paths file: {exc}", file=sys.stderr)
        return 2

    listed = [line.strip() for line in raw_lines if line.strip() and not line.strip().startswith("#")]
    if not listed:
        print("error: --paths file is empty", file=sys.stderr)
        return 2

    rows: list[dict] = []
    problems: list[str] = []
    seen_resolved: set[Path] = set()
    for entry in listed:
        raw_path = Path(entry)
        if not raw_path.is_absolute():
            problems.append(f"not-absolute: {entry}")
            continue
        if raw_path.is_symlink():
            problems.append(f"symlink-not-allowed: {entry}")
            continue
        try:
            resolved = raw_path.resolve(strict=True)
        except OSError:
            problems.append(f"missing: {entry}")
            continue
        if not resolved.is_file() or resolved.suffix != ".md" or resolved.name.endswith("-moc.md"):
            problems.append(f"not-a-slice: {entry}")
            continue
        if knowledge not in resolved.parents:
            problems.append(f"outside-knowledge-root: {entry}")
            continue
        try:
            fm, _body = _fio.read(resolved.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            problems.append(f"unreadable: {entry}: {exc}")
            continue
        if fm.get("memory_layer") != "knowledge":
            problems.append(f"not-knowledge-layer: {entry}")
            continue
        if resolved in seen_resolved:
            problems.append(f"duplicate: {entry}")
            continue
        seen_resolved.add(resolved)
        rows.append(
            {
                "slice_id": str(fm.get("slice_id", "")),
                "project": str(fm.get("project", "")),
                "path": str(resolved),
                "reason": "listed",
                "status": "planned" if apply else "dry-run",
            }
        )

    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 2

    ledger_dir = root / "runtime" / "ledger"
    ledger_dir.mkdir(parents=True, exist_ok=True)
    manifest = ledger_dir / f"prune-{now.replace(':', '')}.jsonl"
    _write_manifest(manifest, rows)

    if apply:
        deleted = False
        for row in rows:
            try:
                Path(row["path"]).unlink()
                row["status"] = "deleted"
                deleted = True
            except OSError as exc:
                row["status"] = "error"
                row["error"] = str(exc)
        _write_manifest(manifest, rows)
        if deleted:
            _moc_builder.build_mocs(root, now=now)

    stats = Counter(row["reason"] for row in rows)
    status_counts = Counter(row["status"] for row in rows)
    print(
        json.dumps(
            {
                "scanned_noise": len(rows),
                "applied": apply,
                "mode": "listed",
                "by_reason": dict(stats),
                "deleted": status_counts.get("deleted", 0),
                "errors": status_counts.get("error", 0),
                "manifest": str(manifest),
            },
            ensure_ascii=False,
        )
    )
    if apply and status_counts.get("error", 0):
        return 1
    return 0


def _retitle_untitled(args: argparse.Namespace) -> int:
    from . import retitle as retitle_mod
    from .importer.title import generate_atom_title

    from .instruction_corpus import corpus_for_roots

    root = Path(args.memory_root)
    now = (args.now or datetime.now(timezone.utc).isoformat()).replace("+00:00", "Z")
    apply = bool(getattr(args, "apply", False))
    corpus = corpus_for_roots(getattr(args, "instruction_root", None))

    def distill(body: str):
        title, _source = generate_atom_title(body, memory_root=root)
        return title

    summary = retitle_mod.retitle_untitled(
        root, now=now, apply=apply, distill=distill, doc_corpus=corpus,
        projects=getattr(args, "project", None))
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def _rekey(args: argparse.Namespace) -> int:
    from . import rekey as rekey_mod

    root = Path(args.memory_root)
    now = (args.now or datetime.now(timezone.utc).isoformat()).replace("+00:00", "Z")
    apply = bool(getattr(args, "apply", False))
    try:
        summary = rekey_mod.rekey_project(
            root,
            old_key=args.from_key,
            new_slug=args.to_slug,
            now=now,
            apply=apply,
        )
    except rekey_mod.RekeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for warning in summary.get("warnings", []):
        print(f"warning: {warning}", file=sys.stderr)
    print(json.dumps(summary, ensure_ascii=False))
    if summary.get("errors", 0):
        return 1
    if summary.get("indexed") is False:
        return 1
    return 0


def _entity_hubs(args: argparse.Namespace) -> int:
    """`hippo knowledge entity-hubs`：同步（或 dry-run 檢查）entity hub 層。

    dry-run（預設）不寫檔，輸出待建/待刷動作清單；有待辦動作時 exit 1，
    供排程當健康檢查用（比照 `hippo index verify` 的 exit 語意）。
    """
    from .moc import entity_hub

    root = Path(args.memory_root)
    now = (args.now or datetime.now(timezone.utc).isoformat()).replace("+00:00", "Z")
    apply = bool(getattr(args, "apply", False))
    stats, warnings = entity_hub.sync_entity_hubs(root, now, apply=apply)
    actions = stats.get("actions", [])
    print(json.dumps({
        "mode": "apply" if apply else "dry-run",
        "stats": {k: v for k, v in stats.items() if k not in ("actions", "structural")},
        "structural": stats.get("structural", []),
        "actions": actions,
        "warnings": warnings,
    }, ensure_ascii=False, indent=2, sort_keys=True))
    # 比照 _rekey/_prune_listed：apply 失敗（I/O warnings）以 exit code 回報；
    # dry-run 有待辦動作即 1（健檢語意）。結構性跳過只入 JSON，不影響 exit。
    if warnings:
        return 1
    if not apply and actions:
        return 1
    return 0


def _normalize_tags(args: argparse.Namespace) -> int:
    from . import tags_migration

    root = Path(args.memory_root)
    apply = bool(getattr(args, "apply", False))
    summary, warnings = tags_migration.normalize_tags_migration(root, apply=apply)
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(json.dumps(summary, ensure_ascii=False))
    if warnings:
        return 1
    return 0


def _backfill_provenance(args: argparse.Namespace) -> int:
    from . import provenance_backfill

    root = Path(args.memory_root)
    apply = bool(getattr(args, "apply", False))
    project = getattr(args, "project", None)
    summary, warnings = provenance_backfill.run(root, apply=apply, project=project)
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(json.dumps(summary, ensure_ascii=False))
    if warnings:
        return 1
    return 0


def _mark_episodic(args: argparse.Namespace) -> int:
    from . import episodic_migration

    root = Path(args.memory_root)
    now = (args.now or datetime.now(timezone.utc).isoformat()).replace("+00:00", "Z")
    revert_id = getattr(args, "revert", None)
    if revert_id:
        found, message = episodic_migration.revert(root, revert_id, now=now)
        payload: dict[str, object] = {"reverted": found, "slice_id": revert_id}
        if message:
            payload["message"] = message
        print(json.dumps(payload, ensure_ascii=False))
        return 0 if found else 1
    apply = bool(getattr(args, "apply", False))
    project = getattr(args, "project", None)
    summary, warnings = episodic_migration.run(root, apply=apply, now=now, project=project)
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(json.dumps(summary, ensure_ascii=False))
    if warnings:
        return 1
    return 0


def _link_supersedes(args: argparse.Namespace) -> int:
    """`hippo knowledge link-supersedes` 的接線；配對邏輯全在 supersedes_link。

    dry-run（預設）只掃描並把 review 候選寫成報表（`runtime/reports/`，不碰任何
    knowledge note、不寫 ledger），印 `{"auto": n, "review": m, "report": path}`
    （沒有 review 候選時不寫報表，`report` 為 `null`）；
    `--apply` 額外寫入 auto 層；`--accept` 只套報表中標成 true 的行。

    `--apply --tier review` 一律拒絕（exit 2）：review 層收的就是「機器判斷不了、
    要人決定」的模糊配對（Jaccard／tags 交集／related 互指／等時戳），一次全寫等於
    把那個判斷丟掉，而 supersedes 會讓舊筆被 janitor decay、退出檢索池——批次寫錯
    的代價是靜默失去知識。報表照寫，人勾選後走 `--accept`。
    """
    from . import supersedes_link
    from .importer import config as importer_config

    root = Path(args.memory_root)
    now = (args.now or datetime.now(timezone.utc).isoformat()).replace("+00:00", "Z")
    accept = getattr(args, "accept", None)
    if accept:
        report = Path(accept)
        if not report.is_file():
            print(f"error: accept report not found: {report}", file=sys.stderr)
            return 1
        applied, skipped = supersedes_link.apply_accepted(root, report, now=now)
        payload: dict[str, object] = {"applied": applied, "report": str(report)}
        if skipped:
            payload["skipped"] = skipped
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    # families 是跨專案配對的唯一開關（opt-in）；讀不到 projects.yaml 就退回
    # 「不跨專案」，比照 hooks/_shortlist_common._families 的 best-effort 語意。
    # 靜悄悄退回會讓報表莫名變短（跨專案候選全部消失），所以比照 `_dead` 的 ledger
    # 失敗處理，在 stderr 講一聲。
    projects_path = importer_config.default_projects_path(root)
    try:
        families = tuple(importer_config.load_projects_config(projects_path).families)
    except Exception as exc:
        print(f"warning: link-supersedes: 讀不到 projects 設定（{projects_path}）：{exc}；"
              "本次掃描視為沒有 families（不跨專案配對）", file=sys.stderr)
        families = ()
    result = supersedes_link.scan(root, families=families)
    # 沒有 review 候選就不寫報表：乾淨的記憶庫上跑 dry-run 應該什麼都不留下，
    # 而不是每跑一次就在 runtime/reports/ 多一個零筆的空檔。
    report = supersedes_link.write_report(root, result["review"], now=now) if result["review"] else None
    payload = {
        "auto": len(result["auto"]),
        "review": len(result["review"]),
        "report": str(report) if report is not None else None,
    }
    if getattr(args, "apply", False):
        if args.tier == "review":
            print(json.dumps(payload, ensure_ascii=False))
            print("error: link-supersedes: --apply --tier review 會一次寫入全部模糊配對，"
                  "而 review 層存在的理由就是這些配對要由人決定（寫錯會讓舊筆被 janitor "
                  "decay、退出檢索池）。"
                  + (f"報表已產出：{report}；" if report is not None else "本次沒有 review 候選；")
                  + "把要套用的行改成 `\"accept\": true` 後改跑 "
                    "`hippo knowledge link-supersedes --memory-root <root> --accept <報表>.jsonl`。",
                  file=sys.stderr)
            return 2
        applied, skipped = supersedes_link.apply_pairs(root, result[args.tier], now=now)
        payload["applied"] = applied
        payload["tier"] = args.tier
        if skipped:
            payload["skipped"] = skipped
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def _read_usage_jsonl(path: Path, since: str | None,
                       diagnostics: dict[str, int] | None = None) -> Iterator[dict]:
    """Read one usage ledger without changing it, using the existing since rule.

    v5 BLOCKER #1/#4: streams the ledger one line at a time via
    ``ledger.usage.iter_ledger_events`` (no ``Path.read_text().splitlines()``,
    no whole-file list materialization); I/O, UTF-8 and per-line parse errors
    are fail-soft and never mutate the ledger. Malformed/non-object lines are
    tallied into ``diagnostics`` (v5 BLOCKER #2) when the caller supplies a
    bounded counter dict; otherwise a scratch one is used and discarded.
    """
    diag = diagnostics if diagnostics is not None else usage_ledger.new_diagnostics()
    for event in usage_ledger.iter_ledger_events(path, diag):
        if since and str(event.get("ts", "")) < since:
            continue
        yield event


def _load_usage_rows(
    root: Path, since: str | None,
) -> tuple[Iterator[dict], Iterator[dict], dict[str, int]]:
    """Return one-shot offered/usage iterators plus bounded parse diagnostics.

    Raw ledger rows remain streaming. Callers fold the iterators into compact
    per-session/per-slice state instead of retaining ledger-wide row lists.
    """
    led = root / "runtime" / "ledger"
    diagnostics = usage_ledger.new_diagnostics()
    offered_rows = _read_usage_jsonl(led / "offered.jsonl", since, diagnostics)
    usage_rows = _read_usage_jsonl(led / "memory_usage.jsonl", since, diagnostics)
    return offered_rows, usage_rows, diagnostics


def _offered_items(event: dict) -> list:
    offered = event.get("offered")
    return offered if isinstance(offered, list) else []


def _offered_slice_ids(event: dict) -> list[str]:
    """Normalize both legacy string and current object offered entries."""
    slice_ids = []
    for item in _offered_items(event):
        slice_id = item.get("sl_id") if isinstance(item, dict) else item
        if slice_id:
            slice_ids.append(str(slice_id))
    return slice_ids


def _usage_tool_key(event: dict) -> str:
    return str(event.get("tool") or "(unknown)")


def _usage_session_key(event: dict) -> str:
    value = event.get("session_id")
    return str(value) if value not in (None, "") else ""


def _memory_usage(args: argparse.Namespace) -> int:
    from collections import defaultdict

    if not args.memory_root:
        print("hippo usage: error: --memory-root is required", file=sys.stderr)
        return 2

    root = Path(args.memory_root)
    offered_rows, usage_rows, _load_diagnostics = _load_usage_rows(root, args.since)

    agg = defaultdict(lambda: {"offered_count": 0, "read_count": 0, "last_read": ""})
    sessions = set()
    by_tool: dict[str, dict] = {}
    for e in offered_rows:
        sessions.add(e.get("session_id"))
        offered_items = _offered_items(e)
        for sid in _offered_slice_ids(e):
            agg[sid]["offered_count"] += 1
        t = by_tool.setdefault(_usage_tool_key(e), {"offered": 0, "read": 0, "applied": 0})
        t["offered"] += len(offered_items)

    applied_tools: set[str] = set()
    total_reads = 0
    for e in usage_rows:
        tool = _usage_tool_key(e)
        if e.get("kind") == "applied":
            t = by_tool.setdefault(tool, {"offered": 0, "read": 0, "applied": 0})
            t["applied"] += 1
            applied_tools.add(tool)
            continue
        if e.get("source") != "read":
            continue
        t = by_tool.setdefault(tool, {"offered": 0, "read": 0, "applied": 0})
        # Count the session even when the read was not from an offered/attributable
        # slice, so avg_reads_per_session is not skewed by offered-only session counting.
        sessions.add(e.get("session_id"))
        sid = e.get("sl_id") or "(unattributed)"
        ts = str(e.get("ts", ""))
        agg[sid]["read_count"] += 1
        if ts > agg[sid]["last_read"]:
            agg[sid]["last_read"] = ts
        t["read"] += 1
        total_reads += 1
    for name, t in by_tool.items():
        if name not in applied_tools:
            t["applied"] = None  # 該 tool 無任何 applied 訊號 → n/a（不以內容猜測補值）

    slices = [{"slice_id": sid, **v} for sid, v in agg.items()]
    slices.sort(key=lambda s: (s["read_count"], s["offered_count"]), reverse=True)
    never_read = sum(1 for s in slices if s["offered_count"] > 0 and s["read_count"] == 0)
    n = len(sessions)
    summary = {
        "sessions": n, "slices": len(slices), "never_read": never_read,
        "total_reads": total_reads,
        "avg_reads_per_session": round(total_reads / n, 3) if n else 0.0,
    }
    report = {"summary": summary,
              "by_tool": {k: by_tool[k] for k in sorted(by_tool)},
              "slices": slices}

    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f"sessions={summary['sessions']} slices={summary['slices']} "
              f"never_read={summary['never_read']} total_reads={summary['total_reads']} "
              f"avg_reads/session={summary['avg_reads_per_session']}")
        for name in sorted(by_tool):
            t = by_tool[name]
            applied_disp = "n/a" if t["applied"] is None else str(t["applied"])
            print(f"  tool={name} offered={t['offered']} read={t['read']} applied={applied_disp}")
        for s in slices[:30]:
            print(f"  {s['slice_id']}  offered={s['offered_count']} "
                  f"read={s['read_count']} last_read={s['last_read']}")
    return 0


_FUNNEL_TOOLS = ("claude-code", "codex", "copilot-cli", "grok")
_FUNNEL_TOP_N = 30


def _funnel_metrics(
    offered_sessions: set[str],
    read_sessions: set[str],
    applied_sessions: set[str],
) -> dict[str, float | int]:
    offered = len(offered_sessions)
    with_read = len(offered_sessions & read_sessions)
    with_applied = len(offered_sessions & applied_sessions)

    def _rate(count: int) -> float:
        return round(count * 100 / offered, 2) if offered else 0.0

    return {
        "sessions_offered": offered,
        "sessions_with_read": with_read,
        "read_through_rate": _rate(with_read),
        "sessions_with_applied": with_applied,
        "applied_rate": _rate(with_applied),
    }


def _funnel_coverage(offered: set[str], read: set[str]) -> dict[str, int | float]:
    offered_count = len(offered)
    read_count = len(read)
    return {
        "offered": offered_count,
        "read": read_count,
        "read_rate": round(read_count * 100 / offered_count, 2)
        if offered_count
        else 0.0,
    }


def _usage_logical_session_key(event: dict) -> str:
    session_id = _usage_session_key(event)
    if not session_id:
        return ""
    return f"{_usage_tool_key(event)}:{session_id}"


def _funnel_offer_index(
    offered_rows: Iterator[dict],
) -> dict[str, object]:
    """Fold offered rows into compact per-session/per-slice state."""
    offered_sessions: set[str] = set()
    offered_by_tool: dict[str, set[str]] = {}
    offered_slices: dict[str, dict[str, str]] = {}
    offered_counts: dict[str, dict[str, int]] = {}
    offered_unique: dict[str, dict[str, set[str]]] = {}

    for event in offered_rows:
        session_key = _usage_logical_session_key(event)
        if not session_key or not _offered_items(event):
            continue
        tool = _usage_tool_key(event)
        offered_sessions.add(session_key)
        offered_by_tool.setdefault(tool, set()).add(session_key)
        session_slices = offered_slices.setdefault(session_key, {})
        session_counts = offered_counts.setdefault(session_key, {})
        tool_slices = offered_unique.setdefault(session_key, {}).setdefault(tool, set())
        offered_ts = str(event.get("ts") or "")
        for slice_id in _offered_slice_ids(event):
            session_counts[slice_id] = session_counts.get(slice_id, 0) + 1
            tool_slices.add(slice_id)
            prior = session_slices.get(slice_id)
            if offered_ts and (not prior or offered_ts < prior):
                session_slices[slice_id] = offered_ts
            elif prior is None:
                session_slices[slice_id] = ""

    return {
        "offered_sessions": offered_sessions,
        "offered_by_tool": offered_by_tool,
        "offered_slices": offered_slices,
        "offered_counts": offered_counts,
        "offered_unique": offered_unique,
    }


def _funnel_read_attribution(
    usage_rows: Iterator[dict],
    offered_slices: dict[str, dict[str, str]],
) -> dict[str, object]:
    """Fold read/applied rows into compact attribution state.

    A read is attributable only when the same logical session was offered the
    same slice and the read timestamp is strictly later than an offer
    timestamp.  Missing timestamps are conservatively treated as direct reads
    because the ledger cannot prove the required ordering.
    """
    attributed_event_count = 0
    direct_event_count = 0
    attributed_sessions: set[str] = set()
    direct_sessions: set[str] = set()
    read_by_tool: dict[str, set[str]] = {}
    by_tool: dict[str, dict[str, int | set[str]]] = {}
    attributed_counts: dict[str, dict[str, int]] = {}
    read_unique: dict[str, dict[str, set[str]]] = {}
    applied_sessions: set[str] = set()
    applied_by_tool: dict[str, set[str]] = {}

    for event in usage_rows:
        session_key = _usage_logical_session_key(event)
        tool = _usage_tool_key(event)
        if event.get("kind") == "applied":
            if session_key:
                applied_sessions.add(session_key)
                applied_by_tool.setdefault(tool, set()).add(session_key)
            continue
        if event.get("source") != "read":
            continue
        slice_id = str(event.get("sl_id") or "")
        read_ts = str(event.get("ts") or "")
        offer_ts = offered_slices.get(session_key, {}).get(slice_id, "")
        attributed = bool(read_ts and offer_ts and read_ts > offer_ts)

        stats = by_tool.setdefault(
            tool,
            {
                "offer_then_read_events": 0,
                "offer_then_read_sessions": set(),
                "direct_read_events": 0,
                "direct_read_sessions": set(),
            },
        )
        if attributed:
            attributed_event_count += 1
            stats["offer_then_read_events"] += 1
            if session_key:
                attributed_sessions.add(session_key)
                read_by_tool.setdefault(tool, set()).add(session_key)
                stats["offer_then_read_sessions"].add(session_key)
                session_counts = attributed_counts.setdefault(session_key, {})
                session_counts[slice_id] = session_counts.get(slice_id, 0) + 1
                read_unique.setdefault(session_key, {}).setdefault(tool, set()).add(
                    slice_id
                )
        else:
            direct_event_count += 1
            stats["direct_read_events"] += 1
            if session_key:
                direct_sessions.add(session_key)
                stats["direct_read_sessions"].add(session_key)

    attribution_by_tool = {}
    for tool, stats in sorted(by_tool.items()):
        attribution_by_tool[tool] = {
            "offer_then_read_events": stats["offer_then_read_events"],
            "offer_then_read_sessions": len(stats["offer_then_read_sessions"]),
            "direct_read_events": stats["direct_read_events"],
            "direct_read_sessions": len(stats["direct_read_sessions"]),
        }

    return {
        "attributed_event_count": attributed_event_count,
        "direct_event_count": direct_event_count,
        "attributed_sessions": attributed_sessions,
        "direct_sessions": direct_sessions,
        "read_by_tool": read_by_tool,
        "attribution_by_tool": attribution_by_tool,
        "attributed_counts": attributed_counts,
        "read_unique": read_unique,
        "applied_sessions": applied_sessions,
        "applied_by_tool": applied_by_tool,
    }


def _funnel_mode_report(
    *,
    offer_state: dict[str, object],
    read_state: dict[str, object],
    excluded_sessions: set[str],
) -> dict:
    offered_sessions = offer_state["offered_sessions"]
    offered_by_tool = offer_state["offered_by_tool"]
    offered_counts = offer_state["offered_counts"]
    offered_unique = offer_state["offered_unique"]
    attributed_read_sessions = read_state["attributed_sessions"]
    read_by_tool = read_state["read_by_tool"]
    attributed_counts = read_state["attributed_counts"]
    read_unique = read_state["read_unique"]
    applied_sessions = read_state["applied_sessions"]
    applied_by_tool = read_state["applied_by_tool"]
    included_sessions = offered_sessions - excluded_sessions

    offered_slices_by_tool: dict[str, set[str]] = {}
    read_slices_by_tool: dict[str, set[str]] = {}
    total_offered: set[str] = set()
    total_read: set[str] = set()
    slice_counts: dict[str, dict[str, int]] = {}
    for session_key in included_sessions:
        for slice_id, count in offered_counts.get(session_key, {}).items():
            total_offered.add(slice_id)
            stats = slice_counts.setdefault(
                slice_id, {"offered_count": 0, "read_count": 0}
            )
            stats["offered_count"] += count
        for slice_id, count in attributed_counts.get(session_key, {}).items():
            total_read.add(slice_id)
            stats = slice_counts.setdefault(
                slice_id, {"offered_count": 0, "read_count": 0}
            )
            stats["read_count"] += count
        for tool, slice_ids in offered_unique.get(session_key, {}).items():
            offered_slices_by_tool.setdefault(tool, set()).update(slice_ids)
        for tool, slice_ids in read_unique.get(session_key, {}).items():
            read_slices_by_tool.setdefault(tool, set()).update(slice_ids)

    unique_slice_coverage = _funnel_coverage(total_offered, total_read)
    unique_slice_coverage_by_tool = {}
    coverage_tools = set(_FUNNEL_TOOLS)
    coverage_tools.update(offered_slices_by_tool)
    coverage_tools.update(read_slices_by_tool)
    for tool in sorted(coverage_tools):
        unique_slice_coverage_by_tool[tool] = _funnel_coverage(
            offered_slices_by_tool.get(tool, set()),
            read_slices_by_tool.get(tool, set()),
        )

    by_tool = {}
    tool_names = set(_FUNNEL_TOOLS)
    tool_names.update(offered_by_tool)
    tool_names.update(unique_slice_coverage_by_tool)
    for tool in sorted(tool_names):
        metrics = _funnel_metrics(
            offered_by_tool.get(tool, set()) - excluded_sessions,
            read_by_tool.get(tool, set()),
            applied_by_tool.get(tool, set()),
        )
        metrics["unique_slice_coverage"] = unique_slice_coverage_by_tool.get(
            tool,
            {"offered": 0, "read": 0, "read_rate": 0.0},
        )
        by_tool[tool] = metrics

    summary = _funnel_metrics(
        included_sessions,
        attributed_read_sessions,
        applied_sessions,
    )
    summary["unique_slice_coverage"] = unique_slice_coverage

    top_slices = []
    for slice_id, counts in slice_counts.items():
        if counts["read_count"] == 0:
            continue
        offered_count = counts["offered_count"]
        top_slices.append(
            {
                "slice_id": slice_id,
                "offered_count": offered_count,
                "read_count": counts["read_count"],
                "read_offer_ratio": (
                    round(counts["read_count"] / offered_count, 6)
                    if offered_count
                    else None
                ),
            }
        )
    top_slices.sort(
        key=lambda item: (-item["read_count"], -item["offered_count"], item["slice_id"])
    )

    return {
        "summary": summary,
        "by_tool": by_tool,
        "top_slices": top_slices[:_FUNNEL_TOP_N],
    }


def _memory_usage_funnel(args: argparse.Namespace) -> int:
    if not args.memory_root:
        print("hippo usage funnel: error: --memory-root is required", file=sys.stderr)
        return 2

    root = Path(args.memory_root)
    offered_rows, usage_rows, _load_diagnostics = _load_usage_rows(root, args.since)
    offer_state = _funnel_offer_index(offered_rows)
    read_state = _funnel_read_attribution(
        usage_rows, offer_state["offered_slices"]
    )
    offered_sessions = offer_state["offered_sessions"]

    from .ledger import processing

    processing_states = processing.fold_states(root)
    noise_sessions = {
        session_key
        for session_key in offered_sessions
        if processing_states.get(session_key) == "no-findings"
    }
    with_noise = _funnel_mode_report(
        offer_state=offer_state,
        read_state=read_state,
        excluded_sessions=set(),
    )
    without_noise = _funnel_mode_report(
        offer_state=offer_state,
        read_state=read_state,
        excluded_sessions=noise_sessions,
    )
    modes = {"with_noise": with_noise, "without_noise": without_noise}
    selected_mode = "without-noise" if args.exclude_noise else "with-noise"
    selected = modes[selected_mode.replace("-", "_")]
    read_attribution = {
        "offer_then_read_events": read_state["attributed_event_count"],
        "offer_then_read_sessions": len(read_state["attributed_sessions"]),
        "direct_read_events": read_state["direct_event_count"],
        "direct_read_sessions": len(read_state["direct_sessions"]),
        "by_tool": read_state["attribution_by_tool"],
    }

    report = {
        "selected_mode": selected_mode,
        "summary": selected["summary"],
        "by_tool": selected["by_tool"],
        "top_slices": selected["top_slices"],
        "with_noise": with_noise,
        "without_noise": without_noise,
        "noise_filter": {
            "state": "no-findings",
            "excluded_sessions": len(noise_sessions),
        },
        "read_attribution": read_attribution,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f"selected_mode={selected_mode}")
        print(
            f"noise_filter=state:no-findings "
            f"excluded_sessions={len(noise_sessions)}"
        )
        for mode_name in ("with_noise", "without_noise"):
            mode = modes[mode_name]
            summary = mode["summary"]
            print(mode_name)
            print(
                f"sessions_offered={summary['sessions_offered']} "
                f"sessions_with_read={summary['sessions_with_read']} "
                f"read-through={summary['read_through_rate']:.2f}% "
                f"sessions_with_applied={summary['sessions_with_applied']} "
                f"applied-rate={summary['applied_rate']:.2f}% "
                f"unique-slice-offered={summary['unique_slice_coverage']['offered']} "
                f"unique-slice-read={summary['unique_slice_coverage']['read']} "
                f"unique-slice-read-rate={summary['unique_slice_coverage']['read_rate']:.2f}%"
            )
            for tool, metrics in mode["by_tool"].items():
                print(
                    f"  tool={tool} sessions_offered={metrics['sessions_offered']} "
                    f"sessions_with_read={metrics['sessions_with_read']} "
                    f"read-through={metrics['read_through_rate']:.2f}% "
                    f"sessions_with_applied={metrics['sessions_with_applied']} "
                    f"applied-rate={metrics['applied_rate']:.2f}% "
                    f"unique-slice-offered={metrics['unique_slice_coverage']['offered']} "
                    f"unique-slice-read={metrics['unique_slice_coverage']['read']} "
                    f"unique-slice-read-rate={metrics['unique_slice_coverage']['read_rate']:.2f}%"
                )
        print(
            f"read_attribution offer-then-read-events={read_attribution['offer_then_read_events']} "
            f"offer-then-read-sessions={read_attribution['offer_then_read_sessions']} "
            f"direct-read-events={read_attribution['direct_read_events']} "
            f"direct-read-sessions={read_attribution['direct_read_sessions']}"
        )
        print("top_slices")
        for item in selected["top_slices"]:
            ratio = item["read_offer_ratio"]
            ratio_display = "n/a" if ratio is None else f"{ratio:.6f}"
            print(
                f"  {item['slice_id']} offered={item['offered_count']} "
                f"read={item['read_count']} "
                f"read/offer={ratio_display}"
            )
    return 0


def _recall(args: argparse.Namespace) -> int:
    """跨 CLI consumer API：重用 prompt-time shortlist 管線（best-effort，恆 exit 0）。

    bypass_early_stop=True：顯式 recall 是使用者主動操作，意圖明確，不受
    OFFER_STOP_AFTER_EVENTS 早停（自動 UserPromptSubmit hook 專用的雜訊抑制）影響。
    record_push_shadow=False：#158 push shadow 只量未經請求的自動注入，顯式 recall 不記。
    """
    from .hooks._shortlist_common import build_shortlist_and_record

    block = build_shortlist_and_record(
        Path(args.memory_root), args.tool, args.session_id, args.cwd, args.prompt,
        bypass_early_stop=True, record_push_shadow=False)
    if block:
        print(block)
    return 0


def _nonblank_arg(flag: str):
    """argparse type：拒絕空字串或全空白（exit 2），回傳去除前後空白的值。"""
    def _parse(s: str) -> str:
        value = s.strip()
        if not value:
            raise argparse.ArgumentTypeError(f"{flag} must not be blank")
        return value
    return _parse


def _shortlist_min_score_arg(s: str) -> float:
    try:
        value = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid score: {s!r}") from None
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("--min-score must be a finite number >= 0")
    return value


def _shortlist_max_k_arg(s: str) -> int:
    from .push_shadow import MAX_K_LIMIT

    try:
        value = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid max-k: {s!r}") from None
    if not 0 <= value <= MAX_K_LIMIT:
        raise argparse.ArgumentTypeError(f"--max-k must be within 0–{MAX_K_LIMIT}")
    return value


def _shortlist_sweep_arg(s: str) -> "str | list[float]":
    text = s.strip()
    if text == "auto":
        return "auto"
    parts = [p.strip() for p in text.split(",")]
    if not text or any(not p for p in parts):
        raise argparse.ArgumentTypeError("--sweep must be 'auto' or a comma-separated list of scores")
    return [_shortlist_min_score_arg(p) for p in parts]


def _shortlist_eval(args: argparse.Namespace) -> int:
    """#158：凍結 query 集上的 BM25 push 基準線評估（純計算、逐位元可重現）。"""
    from . import shortlist_eval as sl_eval

    try:
        frozen = sl_eval.load_frozen_set(Path(args.queries))
    except sl_eval.FrozenSetError as exc:
        print(f"hippo shortlist eval: error: {exc}", file=sys.stderr)
        return 2
    min_score = sl_eval.DEFAULT_MIN_SCORE if args.min_score is None else args.min_score
    max_k = sl_eval.DEFAULT_MAX_K if args.max_k is None else args.max_k
    thresholds = None
    if args.sweep == "auto":
        thresholds = sl_eval.auto_thresholds(frozen)
    elif args.sweep is not None:
        thresholds = args.sweep
    result = sl_eval.report(frozen, min_score=min_score, max_k=max_k, thresholds=thresholds)
    if args.json:
        sys.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    else:
        sys.stdout.write(sl_eval.render_text(result))
    return 0


def _h2_freeze(args: argparse.Namespace) -> int:
    """#164：凍結 H2 離線 benchmark 的 as-of BM25 候選集（唯讀讀取 memory root，不呼叫 LLM）。"""
    import datetime as _dt

    from . import h2_offline

    try:
        tasks = h2_offline.load_tasks(Path(args.tasks))
        deny_terms = h2_offline.load_deny_terms(Path(args.deny_terms) if args.deny_terms else None)
        summary = h2_offline.freeze(
            Path(args.memory_root), tasks, Path(args.out_dir), deny_terms=deny_terms,
            allowlist=args.allow_repo, frozen_at=_dt.datetime.now(_dt.timezone.utc),
            snapshot=Path(args.snapshot) if args.snapshot else None)
    except (h2_offline.H2TaskError, OSError, sqlite3.Error) as exc:
        print(f"hippo h2 freeze: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _h2_load_split(args: argparse.Namespace) -> list:
    split = json.loads(Path(args.split_file).read_text(encoding="utf-8"))
    task_ids = split.get(args.split)
    if not isinstance(task_ids, list) or not task_ids:
        raise ValueError(f"split file 缺 {args.split} 清單")
    return task_ids


def _h2_run(args: argparse.Namespace) -> int:
    """#167：在凍結候選集上執行 A／B／C。"""
    from . import h2_bench, h2_offline

    try:
        frozen = json.loads(Path(args.frozen).read_text(encoding="utf-8"))
        task_ids = _h2_load_split(args)
        arms = [a.strip().upper() for a in args.arms.split(",") if a.strip()]
        protocol = h2_bench.PROTOCOLS.get(args.protocol, h2_bench.PROTOCOLS["v4.1"])
        c_revision = args.c_revision or protocol["c_revision"]
        repeat = 0
        if args.stability:
            if args.split != "hidden":
                raise ValueError("--stability 只用於 hidden")
            task_ids = h2_bench.stability_tasks(task_ids, protocol["stability_seed"], protocol["stability_n"])
            arms = [a for a in arms if a in ("B", "C")]
            repeat = 1
        deny = h2_offline.load_deny_terms(Path(args.deny_terms) if args.deny_terms else None)
        if ("C" in arms or "R" in arms) and not deny:
            raise ValueError("C／R 組需要 --deny-terms（送出前掃描）")
        stats = h2_bench.run(
            frozen, task_ids, arms, Path(args.out), deny_terms=deny, repeat=repeat, c_revision=c_revision,
            jev=(h2_bench.JevClient(max_attempts=1, timeout=h2_bench.NOUL_TIMEOUT_S) if "R" in arms
                 else h2_bench.JevClient() if "C" in arms else None),
            ranker=h2_bench.CodexRanker(model=args.l_model, effort=args.l_effort) if "L" in arms else None,
            claude=h2_bench.ClaudeFilter(model=args.b_model) if "B" in arms else None,
            progress=lambda r: print(f"{r['arm']} r{r['repeat']} {r['task_id']:28} {r['selected']} "
                                     f"{r['wall_ms']} ms {'ERR ' + r['error']['kind'] if r['error'] else ''}",
                                     flush=True))
    except (OSError, ValueError, h2_bench.BenchError, h2_offline.H2TaskError) as exc:
        print(f"hippo h2 run: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(stats, ensure_ascii=False))
    return 0


def _h2_score(args: argparse.Namespace) -> int:
    """#167：計分並判定。"""
    from . import h2_bench

    try:
        frozen = json.loads(Path(args.frozen).read_text(encoding="utf-8"))
        task_ids = _h2_load_split(args)
        records = [json.loads(line) for line in Path(args.records).read_text(encoding="utf-8").splitlines()
                   if line.strip()]
        gold = h2_bench.load_gold(Path(args.gold))
        if args.protocol == "v5":
            split = json.loads(Path(args.split_file).read_text(encoding="utf-8"))
            summary = h2_bench.score_v5(frozen, gold, split, records)
            decision = h2_bench.decide_v5(summary)
        elif args.protocol == "v4.1":
            summary = h2_bench.score_v41(frozen, gold, task_ids, records)
            decision = h2_bench.decide_v41(summary)
        else:
            summary = h2_bench.score(frozen, gold, task_ids, records)
            decision = h2_bench.decide(summary)
    except (OSError, ValueError, KeyError) as exc:
        print(f"hippo h2 score: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"summary": summary, "decision": decision}, ensure_ascii=False, indent=2))
    return 0


def _h2_split(args: argparse.Namespace) -> int:
    """v4.1：gold 分層抽出 dev／hidden。"""
    from . import h2_bench

    try:
        frozen = json.loads(Path(args.frozen).read_text(encoding="utf-8"))
        gold = h2_bench.load_gold(Path(args.gold))
        if args.protocol == "v5":
            split = h2_bench.qualification_ids(frozen, gold, args.n)
        else:
            if not args.seed:
                raise ValueError("v4.1 split 需要 --seed")
            split = h2_bench.stratified_split(frozen, gold, args.seed)
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(split, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError) as exc:
        print(f"hippo h2 split: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({k: split[k] for k in ("counts", "generalization_scope", "underpowered") if k in split},
                     ensure_ascii=False))
    return 0


def _shortlist_freeze(args: argparse.Namespace) -> int:
    """#158：唯讀產生待標註的凍結 query 集骨架（不記 offered、不寫 memory root）。"""
    from . import shortlist_eval as sl_eval
    from .moc.search import SearchIndexError

    try:
        lines = Path(args.queries_file).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"hippo shortlist freeze: error: cannot read queries file: {exc}", file=sys.stderr)
        return 2
    queries = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
    if not queries:
        print("hippo shortlist freeze: error: queries file has no queries", file=sys.stderr)
        return 2
    try:
        data = sl_eval.freeze_queries(
            Path(args.memory_root), args.project, queries, annotator=args.annotator,
            method=args.method, name=args.name, tool=args.tool)
    except (SearchIndexError, sl_eval.FreezeError) as exc:
        print(f"hippo shortlist freeze: error: {exc}", file=sys.stderr)
        return 1
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        out = Path(args.out)
        try:
            # 比照 replay／upgrade plan：父目錄不存在時自動建立。
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"hippo shortlist freeze: error: cannot write --out {out}: {exc}", file=sys.stderr)
            return 1
    else:
        sys.stdout.write(text)
    return 0


def _show(args: argparse.Namespace) -> int:
    """印出一筆 knowledge note（issue #136 fix 3b；fix 11b 補 boundary 遮蔽）。

    ``--agent`` 印精簡 header＋body（省 token）；否則印整檔。``--tool``／
    ``--session-id`` 必須同時提供才記 read 事件——省下的 Read 仍要讓
    memory-usage KPI（看過率）看得到，用 usage_read.append_read_event 補記
    與 hooks/claude_post_tool_use.py 同 schema 的 read 事件。

    印出前一律先經 `show_mod.redact_for_agent`（`policy.check_boundary(
    "external_to_raw", ...)`）——`--agent`／預設兩種模式都算 memory-consumer，
    fix 3b 當時漏了這一步。Fail-closed：boundary check 本身炸掉（policy 載入失敗等）
    一律不印任何內容、一行 warning 到 stderr、exit code 1（issue #136 fix 11b）。
    `session_ref` 有 `--session-id` 就用它，否則退回 note 自身的 slice_id。

    這個 fail-closed 的 try 只包 `redact_for_agent` 這一步（review round 1
    修正）：讀檔（`path.read_text`）／解 frontmatter（`_fio.read`）／渲染
    （`render_agent_view`）任何一步炸掉，都是 note 本身壞掉（編碼、權限、
    malformed frontmatter 等），不是 boundary 檢查失敗，走自己的 try、印
    另一行 stderr warning（不含「boundary」字樣）、非零 exit，同樣不印任何
    內容到 stdout——不可被 boundary 的 fail-closed try 一起吃掉、誤標成
    policy 失敗。

    read 歸因寫入是 best-effort：印出成功之後才嘗試補記事件；ledger
    mkdir/open/write 出的任何例外都吃掉、印一行 warning 到 stderr，不影響
    exit code（review round 1 / Important 1）——note 已經解出來、渲染出來
    了，一筆記帳失敗不該讓整個指令當掉。
    """
    from . import show as show_mod

    root = Path(args.memory_root)
    try:
        path = show_mod.resolve_ref(root, args.ref)
    except show_mod.ShowError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if bool(args.tool) != bool(args.session_id):
        print("show: --tool 與 --session-id 必須同時提供", file=sys.stderr)
        return 2
    try:
        raw = path.read_text(encoding="utf-8")
        fm, _ = _fio.read(raw)
        text = show_mod.render_agent_view(path) if args.agent else raw
    except Exception as exc:
        print(f"warning: show: 讀取或解析 note 失敗：{exc}", file=sys.stderr)
        return 1
    session_ref = args.session_id or str(fm.get("slice_id", "")) or "_unknown"
    try:
        text = show_mod.redact_for_agent(
            text, project=str(fm.get("project", "")), session_ref=session_ref)
    except Exception as exc:
        print(f"warning: show: boundary 檢查失敗，未輸出（fail-closed）：{exc}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    if args.tool and args.session_id:
        from .usage_read import append_read_event

        try:
            append_read_event(
                root, tool=args.tool, session_id=args.session_id,
                sl_id=str(fm.get("slice_id", "")), path=path, project=str(fm.get("project", "")))
        except Exception as exc:
            print(f"warning: show: read 事件記錄失敗（略過，不影響輸出）：{exc}", file=sys.stderr)
    return 0


def _followups_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _followups_list(args: argparse.Namespace) -> int:
    """列出 follow-up ledger 項目（issue #136 fix 5）：預設只列 open，--status all 含已關閉。"""
    from . import followups as fu

    root = Path(args.memory_root)
    rows = []
    for fid, state in sorted(fu.fold(root).items()):
        if args.project and state.get("project") != args.project:
            continue
        if args.status == "open" and state.get("state") not in fu.OPEN_STATES:
            continue
        rows.append((fid, state))
    if args.json:
        print(json.dumps({fid: state for fid, state in rows}, ensure_ascii=False, sort_keys=True))
        return 0
    for fid, state in rows:
        target = state.get("target")
        target_str = f"{target['path']}:{target['line']}" if target else "-"
        claim = str(state.get("claim") or "")[:60]
        print(f"{fid}\t{state.get('state', '-')}\t{state.get('project', '-')}\t{target_str}\t{claim}")
    return 0


def _followups_verify(args: argparse.Namespace) -> int:
    """對未解決的 follow-up 唯讀重查其引用的 file:line（issue #136 fix 5）。

    roots 取自 registry-aware 的 union 讀取（手寫 `projects.yaml` ∪ generated
    `project-hippo.yaml`），比照 `importer/project_resolver`：只登記在 registry 而
    沒進手寫檔的專案否則一律拿不到 root，整批 follow-up 只會得到 `no-root`。
    純讀取，不寫入被查的 repo 檔案——只有 followups ledger 本身會多一筆事件。

    `followups.enabled` 的 gate 內建在 `followups.verify` 本身（比照 extract_all），
    這裡不重複判斷；停用時 summary 會帶 `"skipped": "followups.disabled"`。
    """
    from . import followups as fu
    from .importer.config import default_projects_path
    from .importer.registry import default_registry_path, load_union_projects_config

    root = Path(args.memory_root)
    projects_cfg = load_union_projects_config(
        default_projects_path(root), default_registry_path(root))
    roots_by_project = {p.slug: p.roots for p in projects_cfg.projects}
    summary = fu.verify(root, roots_by_project=roots_by_project, now=_followups_now(),
                        project=args.project)
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


def _followups_close(args: argparse.Namespace) -> int:
    """手動關閉一筆 follow-up（issue #136 fix 5）；id 不存在時非零 exit。"""
    from . import followups as fu

    root = Path(args.memory_root)
    if not fu.close(root, args.id, reason=args.reason, now=_followups_now()):
        print(f"followups close: 找不到 id：{args.id}", file=sys.stderr)
        return 1
    return 0


def _followups_extract(args: argparse.Namespace) -> int:
    """從 knowledge notes 抽取可行動語句（issue #136 fix 5）；預設 dry-run，--apply 才落 ledger。

    review round 1 finding 3：runtime_flags.followups_enabled 閘門已內建進
    `followups.extract_all` 本身（`enabled=None` 時 best-effort 讀 config）——這裡不重複
    判斷，直接把 `apply` 原樣傳下去；config 關掉時 summary 會帶 `"skipped":
    "followups.disabled"`，落不落 ledger 一律以 `extract_all` 的決定為準。
    """
    from . import followups as fu

    root = Path(args.memory_root)
    summary = fu.extract_all(root, apply=bool(args.apply), now=_followups_now(), project=args.project)
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


def _usage_mark_applied(args: argparse.Namespace) -> int:
    """applied 顯式訊號（契約 8）：agent 主動回報某條記憶實際影響了做法。

    寫入前反查 offered.jsonl：同 (session_id, tool) 必須存在先行 offered 記錄，且
    slice_id 必須屬於那些 offered slices，否則 exit 1 並拒絕寫入偽造事件。

    v5 BLOCKER #1/#4：offered.jsonl 以逐行 iterator 讀取（不使用
    ``Path.read_text().splitlines()``），I/O 與單行 parse 錯誤 fail-soft，且此
    函式只讀取 offered.jsonl，不會改寫它。
    """
    led_dir = Path(args.memory_root) / "runtime" / "ledger"
    session_seen = False
    offered_slices: set[str] = set()
    offered_path = led_dir / "offered.jsonl"
    diagnostics = usage_ledger.new_diagnostics()
    for e in usage_ledger.iter_ledger_events(offered_path, diagnostics):
        if e.get("session_id") != args.session_id or e.get("tool") != args.tool:
            continue
        session_seen = True
        for offered in e.get("offered", []):
            sid = offered.get("sl_id") if isinstance(offered, dict) else offered
            if sid:
                offered_slices.add(str(sid))
    if not session_seen:
        print(
            f"hippo usage mark-applied: error: 查無 (session_id={args.session_id}, "
            f"tool={args.tool}) 的先行 offered 記錄——拒絕寫入（applied 只能回報真實被 offer 的記憶）",
            file=sys.stderr,
        )
        return 1
    if args.slice_id not in offered_slices:
        print(
            f"hippo usage mark-applied: error: slice_id={args.slice_id} 不在 "
            f"(session_id={args.session_id}, tool={args.tool}) 的 offered slice 集合內——拒絕寫入",
            file=sys.stderr,
        )
        return 1
    ev = {
        "kind": "applied",
        "session_id": args.session_id,
        "slice_id": args.slice_id,
        "tool": args.tool,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    led_dir.mkdir(parents=True, exist_ok=True)
    with (led_dir / "memory_usage.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    print(json.dumps(ev, ensure_ascii=False))
    return 0


def _load_policy(override_path: str | None):
    if override_path is None:
        return memory_policy.load_policy()
    return memory_policy.load_policy(override_path=override_path)


def _read_payload(payload_file: str) -> str:
    path = Path(payload_file)
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise PayloadReadError(f"cannot read payload file {path!s}: {exc}") from None
    except OSError as exc:
        raise PayloadReadError(f"cannot read payload file {path!s}: {exc}") from None


def _check(text: str, *, session_ref: str, project_slug: str, policy):
    return memory_policy.check_boundary(
        BOUNDARY,
        text,
        project_slug=project_slug,
        session_ref=session_ref,
        policy=policy,
    )


def _summary(result, *, skipped_overrides: list[dict[str, object]], override_path: str | None) -> dict[str, object]:
    metadata = dict(result.ledger_metadata)
    metadata.update(
        {
            "boundary": BOUNDARY,
            "hits": [_hit_summary(hit, BOUNDARY) for hit in result.hits],
            "policy_version": result.policy.policy_version,
            "effective_policy_hash": result.policy.effective_policy_hash,
            "skipped_overrides": skipped_overrides,
            "override_path": str(override_path) if override_path else None,
        }
    )
    return metadata


def _hit_summary(hit, boundary: str) -> dict[str, object]:
    return {
        "rule_id": hit.rule_id,
        "detector": hit.detector,
        "line_no": hit.line_no,
        "action": hit.action,
        "boundary": boundary,
    }


def _skipped_overrides(text: str, *, policy, session_ref: str, boundary: str) -> list[dict[str, object]]:
    skipped: list[dict[str, object]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for rule in policy.secret_rules.values():
            if rule.detector != "regex" or not memory_policy.is_rule_disabled(policy, rule.rule_id, session_ref):
                continue
            if re.search(rule.pattern, line):
                skipped.append(
                    {
                        "rule_id": rule.rule_id,
                        "detector": rule.detector,
                        "line_no": line_no,
                        "action": "skipped",
                        "boundary": boundary,
                    }
                )
    return skipped


def _artifact(result) -> str:
    classification = result.classification
    return "".join(
        (
            "---\n",
            f"classification_level: {_yaml_scalar(classification.level)}\n",
            f"classification_reason: {_yaml_scalar(classification.reason)}\n",
            f"classification_policy_hash: {_yaml_scalar(classification.policy_hash)}\n",
            f"classification_source: {_yaml_scalar(classification.source)}\n",
            "---\n\n",
            result.text,
        )
    )


def _yaml_scalar(value: str) -> str:
    if (
        not value
        or value != value.strip()
        or "\n" in value
        or "\r" in value
        or ": " in value
        or "#" in value
    ):
        return json.dumps(value)
    return value


def _append_replay_audit(result, *, session_ref: str, audit_path: Path) -> None:
    boundary_policy = result.policy.boundaries.get(BOUNDARY)
    if boundary_policy is None or not boundary_policy.audit_required:
        return
    memory_policy.append_policy_audits(
        audit_path,
        memory_policy.build_policy_audit_events(
            boundary=BOUNDARY,
            component=str(result.ledger_metadata["redaction_stage"]),
            session_ref=session_ref,
            policy=result.policy,
            hits=result.hits,
        ),
    )


def _replay_audit_path(out: Path) -> Path:
    return out.with_name(f"{out.stem}.policy-audit.jsonl")


def _ops_init(args) -> int:
    from paulsha_hippo import ops

    return ops.run_init(
        memory_root=args.memory_root,
        backend=args.backend,
        model=args.model,
        assume_yes=args.yes,
    )


def _ops_doctor(args) -> int:
    from paulsha_hippo import ops

    return ops.run_doctor(
        fix_backend=getattr(args, "fix_backend", False),
        live_probe=getattr(args, "probe_live", False),
        probe_profiles=getattr(args, "probe_profiles", False),
    )


def _ops_install_hooks(args) -> int:
    from paulsha_hippo import ops

    return ops.run_install_hooks(memory_root=args.memory_root, repo_root=args.repo_root)


def _ops_install_service(args) -> int:
    from paulsha_hippo import ops

    return ops.run_install_service(enable=args.enable)


def _ops_install_all(args) -> int:
    from . import deployment

    package_root = Path(__file__).resolve().parent
    manifest = Path(args.manifest) if args.manifest else package_root / "install-manifest.json"
    target_root = Path(args.target_root) if args.target_root else paths.hippo_config_root()
    try:
        runtime_plan = Path(args.runtime_plan) if args.runtime_plan else package_root / "install-runtime-plan.json"
        runtime = _load_install_runtime(
            runtime_plan,
            deployment,
            target_root,
            manifest_path=manifest,
            package_root=package_root,
        )
        result = deployment.install_all(
            manifest_path=manifest,
            target_root=target_root,
            package_root=package_root,
            force=bool(args.force),
            dry_run=bool(args.dry_run),
            transaction_root=args.transaction_root,
            runtime=runtime,
        )
    except deployment.DeploymentError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, ensure_ascii=False, sort_keys=True))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


def _install_plan_hash(payload: dict) -> str:
    unsigned = dict(payload)
    unsigned.pop("review", None)
    canonical = (json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode(
        "utf-8"
    )
    return hashlib.sha256(canonical).hexdigest()


def _load_install_runtime(
    value: str | Path,
    deployment,
    target_root: Path,
    *,
    manifest_path: Path,
    package_root: Path,
):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    from . import ops

    try:
        payload = json.loads(Path(value).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise deployment.DeploymentError("invalid install runtime plan") from exc
    if not isinstance(payload, dict):
        raise deployment.DeploymentError("install runtime plan root must be an object")
    allowed = {
        "schema_version", "runtime_kind", "review",
        "commands", "rollback_commands", "profile_id", "command_timeout",
        "drain_timeout", "lock_timeout", "rollback_timeout",
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise deployment.DeploymentError(
            f"unknown install runtime plan field: {unknown[0]}"
        )
    if str(payload.get("schema_version", "")) != "1":
        raise deployment.DeploymentError("unsupported install runtime plan schema")
    runtime_kind = str(payload.get("runtime_kind", "reviewed-override"))
    if runtime_kind not in {"package-default", "reviewed-override"}:
        raise deployment.DeploymentError("unsupported install runtime plan kind")
    if runtime_kind == "package-default" and Path(value).resolve() != (
        package_root / "install-runtime-plan.json"
    ).resolve():
        raise deployment.DeploymentError("package-default runtime plan must come from the release package")
    review = payload.get("review")
    if not isinstance(review, dict) or review.get("status") != "approved":
        raise deployment.DeploymentError("install runtime plan requires approved review")
    try:
        manifest_sha256 = hashlib.sha256(manifest_path.resolve().read_bytes()).hexdigest()
    except (OSError, UnicodeError) as exc:
        raise deployment.DeploymentError("install manifest is unavailable for runtime review") from exc
    if review.get("manifest_sha256") != manifest_sha256:
        raise deployment.DeploymentError("install runtime plan is not bound to this manifest")
    plan_sha256 = _install_plan_hash(payload)
    if review.get("plan_sha256") != plan_sha256:
        raise deployment.DeploymentError("install runtime plan review hash mismatch")
    commands = payload.get("commands")
    rollback_commands = payload.get("rollback_commands")
    if runtime_kind == "package-default":
        from . import install_runtime

        executor = install_runtime.package_runtime_executor
    else:
        install_runtime = None
        executor = None
    runner = deployment.AllowlistedCommandRunner(
        commands, executor=executor, location=sys.executable, target_root=target_root
    )
    rollback_runner = deployment.AllowlistedCommandRunner(
        rollback_commands, executor=executor, location=sys.executable, target_root=target_root
    )

    def doctor_static(context):
        if runtime_kind == "package-default":
            assert install_runtime is not None
            return install_runtime.doctor_gate(context)
        sink = io.StringIO()
        previous = os.environ.get("HIPPO_CONFIG_ROOT")
        os.environ["HIPPO_CONFIG_ROOT"] = str(context.target_root)
        with redirect_stdout(sink), redirect_stderr(sink):
            try:
                rc = ops.run_doctor(live_probe=False, probe_profiles=False)
            finally:
                if previous is None:
                    os.environ.pop("HIPPO_CONFIG_ROOT", None)
                else:
                    os.environ["HIPPO_CONFIG_ROOT"] = previous
        return {"ok": rc == 0, "status": "passed" if rc == 0 else "failed"}

    def profile_probe(context, profile_id):
        if runtime_kind == "package-default":
            assert install_runtime is not None
            return install_runtime.profile_gate(context, profile_id)
        sink = io.StringIO()
        previous = os.environ.get("HIPPO_CONFIG_ROOT")
        os.environ["HIPPO_CONFIG_ROOT"] = str(context.target_root)
        with redirect_stdout(sink), redirect_stderr(sink):
            try:
                rc = ops.run_doctor(live_probe=False, probe_profiles=True)
            finally:
                if previous is None:
                    os.environ.pop("HIPPO_CONFIG_ROOT", None)
                else:
                    os.environ["HIPPO_CONFIG_ROOT"] = previous
        return {
            "ok": rc == 0,
            "status": "passed" if rc == 0 else "failed",
            "profile_id": profile_id,
        }

    return deployment.InstallRuntime(
        commands=commands,
        rollback_commands=rollback_commands,
        command_runner=runner,
        rollback_runner=rollback_runner,
        doctor_static=doctor_static,
        profile_probe=profile_probe,
        profile_id=str(payload.get("profile_id", "default")),
        command_timeout=float(payload.get("command_timeout", 60.0)),
        drain_timeout=float(payload.get("drain_timeout", 60.0)),
        lock_timeout=float(payload.get("lock_timeout", 30.0)),
        rollback_timeout=float(payload.get("rollback_timeout", 60.0)),
        runner_location=sys.executable,
        rollback_runner_location=sys.executable,
        rollback_target_root=target_root,
        plan_sha256=plan_sha256,
        plan_source=Path(value).resolve(),
        runtime_kind=runtime_kind,
    )


def _upgrade(args: argparse.Namespace) -> int:
    from . import upgrade as upgrade_tx

    try:
        if args.upgrade_command == "plan":
            command_plan = _load_upgrade_command_plan(args.command_plan, upgrade_tx)
            result = upgrade_tx.plan_upgrade(
                args.candidate,
                target_root=args.target_root,
                profile_id=args.profile_id,
                artifact_name=args.artifact_name,
                **command_plan,
            )
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        elif args.upgrade_command == "prepare":
            result = upgrade_tx.prepare_upgrade(args.plan, transaction_root=args.transaction_root)
        elif args.upgrade_command == "apply":
            result = upgrade_tx.apply_upgrade(args.manifest, force=bool(args.force), dry_run=bool(args.dry_run))
        else:
            result = upgrade_tx.rollback_upgrade(args.manifest)
    except upgrade_tx.UpgradeError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, ensure_ascii=False, sort_keys=True))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


def _load_upgrade_command_plan(value: str | None, upgrade_tx) -> dict[str, object]:
    if value is None:
        return {}
    try:
        payload = json.loads(Path(value).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise upgrade_tx.UpgradeError("invalid upgrade command plan") from exc
    if not isinstance(payload, dict):
        raise upgrade_tx.UpgradeError("upgrade command plan root must be an object")
    allowed = {
        "phase_commands",
        "rollback_commands",
        "command_timeout",
        "max_commands",
        "allowed_executables",
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise upgrade_tx.UpgradeError(
            f"unknown upgrade command plan field: {unknown[0]}"
        )
    return payload


def _config_migrate(args: argparse.Namespace) -> int:
    from . import config_migration

    try:
        if args.migrate_command == "plan":
            canonical = Path(args.canonical) if args.canonical else paths.atomizer_config_path()
            legacy = (
                Path(args.legacy)
                if args.legacy
                else paths.config_path("atomizer.override.yaml")
            )
            result = config_migration.plan_migration(canonical, legacy).as_dict()
        elif args.migrate_command == "apply":
            result = config_migration.apply_migration(
                args.plan,
                resolution=args.resolution,
                dry_run=bool(args.dry_run),
            )
        else:
            result = config_migration.rollback_migration(args.report)
    except config_migration.MigrationError as exc:
        print(
            json.dumps(
                {"status": "blocked", "reason": str(exc)},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 1
    rendered = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    out = getattr(args, "out", None)
    if out:
        output_path = Path(out)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


def _requeue(args: argparse.Namespace) -> int:
    from . import requeue as requeue_mod

    if bool(args.session_key) == bool(args.all_parked):
        print("error: 需指定 <session-key> 或 --all-parked（擇一）", file=sys.stderr)
        return 2
    root = Path(args.memory_root)
    now = (args.now or datetime.now(timezone.utc).isoformat()).replace("+00:00", "Z")
    summary = requeue_mod.requeue(
        root,
        session_key=args.session_key,
        all_parked=args.all_parked,
        now=now,
        reason=args.reason,
    )
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    # Codex 複驗 B2：無「有效且屬於該 session」fragment 的 parked session 被 gate
    # 擋下（維持 parked）時必須非零 exit＋stderr 說明——早前 exit 0 會把「沒東西
    # 可重走」誤報成功。有效 = pipeline `_read_fragment` 讀得動且 frontmatter 相符。
    no_valid_entries = [
        entry
        for entry in summary["skipped"]
        if entry.get("reason") == "no-valid-fragments"
    ]
    for entry in no_valid_entries:
        print(
            f"error: {entry['session_key']} 無有效 fragment（inbox 的 _slices 下"
            "無 frontmatter 完整（project／source_session）且屬於該 session 的 "
            "fragment 檔）——維持 parked 未 requeue；送回 split 會永久卡非終態",
            file=sys.stderr,
        )
    if no_valid_entries:
        return 1
    if not summary["requeued"] and summary["skipped"]:
        return 1
    return 0


def _dream_supervise(args) -> int:
    from paulsha_hippo import ops

    extra = ["--memory-root", args.memory_root] if args.memory_root else []
    if args.max_load is not None:
        extra += ["--max-load", str(args.max_load)]
    if args.promoter:
        extra += ["--promoter", args.promoter]
    # dream run 的 argparse 對重複旗標 last-wins：extra 的 --promoter/--max-load
    # 覆蓋 run_dream_supervise 內建的 --require-idle --promoter llm 基底。
    return ops.run_dream_supervise(interval=args.interval, extra_argv=extra, once=args.once)


def _locks_cleanup_legacy(args: argparse.Namespace) -> int:
    from paulsha_hippo import ops

    result = ops.cleanup_legacy_locks(Path(args.memory_root), apply=args.apply)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if (result.get("blocked") or result.get("busy")
            or result.get("unknown") or result.get("unsafe_locks_dir")):
        return 1
    return 0


def _archive_gc(args: argparse.Namespace) -> int:
    from paulsha_hippo import archive_gc

    now = None
    if args.now:
        try:
            now = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
        except ValueError:
            print(f"hippo archive gc: error: invalid --now: {args.now}", file=sys.stderr)
            return 2
    result = archive_gc.run_archive_gc(
        Path(args.memory_root),
        now=now,
        retention_days=args.retention_days,
        include_no_findings=args.include_no_findings,
        apply=args.apply,
        list_out=args.list_out,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if result.get("error") or result.get("blocked") or result.get("failed"):
        return 1
    return 0


def _ledger_repair(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from paulsha_hippo.ledger import integrity

    now = args.now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    results = integrity.repair_ledger_dir(
        Path(args.memory_root), apply=args.apply, now=now
    )
    print(json.dumps(results, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
