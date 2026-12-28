from __future__ import annotations

import argparse
import fcntl
import hashlib
import itertools
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from paulsha_hippo import paths
from paulsha_hippo.atomizer import cli as atomizer_cli
from paulsha_hippo.atomizer import config as atomizer_config
from paulsha_hippo.agent_health import ProfileHealthStore, profile_health_path
from paulsha_hippo.agent_profiles import (
    FIXED_TIMEOUT_SECONDS,
    ExternalAgentRouter,
)

from .loop import SkillOptError, optimize_skill
from .optimizer_acp import make_router_optimizer
from .rollout import make_atomize_rollout
from .scorer import make_hybrid_score
from .valset import build_valset

HookFactory = Callable[[], Callable[..., Any]]
DEFAULT_ALPHA = 0.4
DEFAULT_VAL_RATIO = 0.2
DEFAULT_MIN_PROJECT_SAMPLE = 2
DEFAULT_JUDGE_TIMEOUT = 600
# 一輪呼叫數約為 val×4 + train + 1；inbox 有數萬個 fragment，不設上限會燒掉十多萬次。
DEFAULT_VAL_SAMPLE = 12
DEFAULT_TRAIN_SAMPLE = 8
DEFAULT_REFERENCE_SAMPLE = 3
# judge 評分有波動；小於此幅度視為雜訊，不改寫 skill。
DEFAULT_MIN_GAIN = 0.05
_SAMPLE_BODY_CHARS = (400, 12_000)
_SOURCE_CHARS = 12_000


@dataclass(frozen=True)
class SkillOptConfig:
    alpha: float = DEFAULT_ALPHA
    val_ratio: float = DEFAULT_VAL_RATIO
    min_project_sample: int = DEFAULT_MIN_PROJECT_SAMPLE
    judge_timeout: int = DEFAULT_JUDGE_TIMEOUT
    val_sample: int = DEFAULT_VAL_SAMPLE
    train_sample: int = DEFAULT_TRAIN_SAMPLE
    reference_sample: int = DEFAULT_REFERENCE_SAMPLE
    min_gain: float = DEFAULT_MIN_GAIN


class SkillOptConfigError(ValueError):
    """Raised when the optional skillopt config is invalid."""


def _default_skillopt_config_path() -> Path:
    return paths.agents_path("config", "skillopt.yaml")


def _default_skillopt_config(
    atomizer_cfg: atomizer_config.AtomizerConfig | None,
) -> SkillOptConfig:
    del atomizer_cfg
    return SkillOptConfig()


def _read_optional_mapping(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SkillOptConfigError(f"cannot read {path}: {exc}") from exc

    try:
        import yaml

        payload = yaml.safe_load(text) or {}
    except ImportError:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SkillOptConfigError(f"cannot parse {path}: {exc}") from exc
    except Exception as exc:
        raise SkillOptConfigError(f"cannot parse {path}: {exc}") from exc

    if not isinstance(payload, dict):
        raise SkillOptConfigError(f"{path} root must be a mapping")
    return dict(payload)


def _parse_ratio(value: object, *, field_name: str, default: float) -> float:
    parsed = float(default if value is None else value)
    if not 0.0 <= parsed <= 1.0:
        raise SkillOptConfigError(f"{field_name} must be between 0 and 1 inclusive")
    return parsed


def _parse_positive_int(value: object, *, field_name: str, default: int) -> int:
    parsed = int(default if value is None else value)
    if parsed <= 0:
        raise SkillOptConfigError(f"{field_name} must be positive")
    return parsed


def load_skillopt_config(
    *,
    atomizer_cfg: atomizer_config.AtomizerConfig | None,
    config_path: Path | None = None,
) -> SkillOptConfig:
    resolved = (
        Path(config_path).expanduser()
        if config_path is not None
        else _default_skillopt_config_path()
    )
    defaults = _default_skillopt_config(atomizer_cfg)
    if not resolved.exists():
        return defaults

    payload = _read_optional_mapping(resolved)
    if "judge_command" in payload:
        raise SkillOptConfigError(
            "judge_command is retired; configure canonical external_agents.profiles instead"
        )
    return SkillOptConfig(
        alpha=_parse_ratio(payload.get("alpha"), field_name="alpha", default=defaults.alpha),
        val_ratio=_parse_ratio(
            payload.get("val_ratio"),
            field_name="val_ratio",
            default=defaults.val_ratio,
        ),
        min_project_sample=_parse_positive_int(
            payload.get("min_project_sample"),
            field_name="min_project_sample",
            default=defaults.min_project_sample,
        ),
        judge_timeout=_parse_positive_int(
            payload.get("judge_timeout"),
            field_name="judge_timeout",
            default=defaults.judge_timeout,
        ),
        min_gain=_parse_ratio(payload.get("min_gain"), field_name="min_gain", default=defaults.min_gain),
        **{name: _parse_positive_int(payload.get(name), field_name=name, default=getattr(defaults, name))
           for name in ("val_sample", "train_sample", "reference_sample")},
    )


def _copy_gold_with_judge(gold: dict[str, Any], *, enabled: bool) -> dict[str, Any]:
    copied = dict(gold)
    judge = copied.get("judge")
    judge_config = dict(judge) if isinstance(judge, dict) else {}
    judge_config["enabled"] = enabled
    copied["judge"] = judge_config
    return copied


def _prepare_dataset(
    items: list[dict[str, Any]],
    *,
    judge_enabled: bool,
) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for item in items:
        gold = item.get("gold")
        gold_dict = dict(gold) if isinstance(gold, dict) else {"value": gold}
        source = "\n\n".join(f.body for f in item.get("input") or [])[:_SOURCE_CHARS]
        if source:
            gold_dict["source"] = source
        prepared.append(
            {
                **item,
                "gold": _copy_gold_with_judge(gold_dict, enabled=judge_enabled),
            }
        )
    return prepared


def _rank(seed: str, value: object) -> str:
    return hashlib.sha256(f"{seed}|{value}".encode("utf-8")).hexdigest()


def _sample(items: list[dict[str, Any]], limit: int, seed: str) -> list[dict[str, Any]]:
    """取至多 limit 筆：各 project 輪流，順序由 seed 決定；過短或過長的 fragment 不具代表性。"""
    if len(items) <= limit:
        return items
    low, high = _SAMPLE_BODY_CHARS
    usable = [i for i in items if low <= sum(len(f.body) for f in i["input"]) <= high] or items
    by_project: dict[str, list[dict[str, Any]]] = {}
    for item in sorted(usable, key=lambda i: _rank(seed, i["id"])):
        by_project.setdefault(str(item["gold"].get("project")), []).append(item)
    queues = [by_project[name] for name in sorted(by_project, key=lambda n: _rank(seed, n))]
    picked = [item for layer in itertools.zip_longest(*queues) for item in layer if item is not None]
    return picked[:limit]


def _attempted(stage: str, call: Callable[..., Any], failure: dict[str, str]) -> Callable[..., Any]:
    """單次外部失敗重試一次；仍失敗才讓整輪 fail-closed，並只留下階段與例外型別供診斷。"""
    def run_call(*args: Any) -> Any:
        try:
            return call(*args)
        except Exception:
            pass
        try:
            return call(*args)
        except Exception as exc:
            failure.update(error_stage=stage, error_type=type(exc).__name__)
            raise
    return run_call


def _noop_optimizer(text: str, failures: list[dict[str, Any]]) -> str:
    del failures
    return text


def run_optimize(
    *, skill_path: Path, dry_run: bool = False, tuned_path: Path | None = None, **options: Any
) -> int:
    """持有改寫目標的跨行程鎖執行一輪；每週 timer 與人工執行撞在一起時，後到者回傳 2。"""
    options.update(skill_path=skill_path, dry_run=dry_run, tuned_path=tuned_path)
    if dry_run:
        return _run_optimize(**options)
    lock_path = Path(tuned_path or skill_path).parent / ".skillopt.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"skillopt: another run holds {lock_path}; nothing was changed.")
            return 2
        return _run_optimize(**options)


def _run_optimize(
    *,
    inbox_root: Path,
    reference_root: Path,
    skill_path: Path,
    record_path: Path,
    now: str,
    make_rollout: HookFactory,
    make_score: HookFactory,
    make_optimizer: HookFactory,
    config: atomizer_config.AtomizerConfig | None = None,
    skillopt_config: SkillOptConfig | None = None,
    budget: int = 1,
    dry_run: bool = False,
    tuned_path: Path | None = None,
) -> int:
    resolved_skillopt = skillopt_config or _default_skillopt_config(config)
    datasets = build_valset(
        inbox_root=Path(inbox_root),
        reference_root=Path(reference_root),
        config=config,
        val_ratio=resolved_skillopt.val_ratio,
        min_project_sample=resolved_skillopt.min_project_sample,
    )
    if not datasets["val"]:
        print(
            "skillopt: no validation items available yet. Run importer first to "
            "populate the inbox; if the inbox already exists, the current split "
            "settings may still leave everything in train (for example "
            "min_project_sample/val_ratio)."
        )
        return 2

    # 每週換一批樣本，避免 skill 只貼合固定幾筆；同一個 now 的選擇固定。
    year, week, _ = datetime.fromisoformat(now.replace("Z", "+00:00")).isocalendar()
    seed = f"{year}-W{week:02d}"
    train_set = _prepare_dataset(
        _sample(datasets["train"], resolved_skillopt.train_sample, seed), judge_enabled=False)
    val_set = _prepare_dataset(_sample(datasets["val"], resolved_skillopt.val_sample, seed), judge_enabled=True)
    for item in val_set:
        references = sorted(item["gold"].get("reference_slices") or [],
                            key=lambda r: _rank(seed, (r.get("title"), r.get("body"))))
        item["gold"]["reference_slices"] = references[:resolved_skillopt.reference_sample]
    failure: dict[str, str] = {}
    optimizer = _noop_optimizer if dry_run else _attempted("optimizer", make_optimizer(), failure)

    packaged = Path(skill_path)
    target = atomizer_cli.effective_skill_path(packaged, tuned_path)
    seeded = tuned_path is not None and target != tuned_path and not dry_run
    if seeded:
        # 尚無有效改寫版：先放一份與出貨版相同的副本和 base 標記（此時採用哪份都一樣），
        # 之後改寫只剩 optimize_skill 內的單一原子替換，與 ledger 一起成功或一起回滾。
        marker = atomizer_cli.skill_base_marker(tuned_path)
        base_bytes = packaged.read_bytes()
        tuned_path.parent.mkdir(parents=True, exist_ok=True)
        tuned_path.unlink(missing_ok=True)
        marker.write_text(hashlib.sha256(base_bytes).hexdigest() + "\n", encoding="utf-8")
        tuned_path.write_bytes(base_bytes)
        target = tuned_path

    try:
        result = optimize_skill(
            target,
            rollout=_attempted("rollout", make_rollout(), failure),
            score=_attempted("judge", make_score(), failure),
            train_set=train_set,
            val_set=val_set,
            optimizer=optimizer,
            budget=0 if dry_run else budget,
            now=now,
            record_path=Path(record_path),
            accept_threshold=resolved_skillopt.min_gain,
        )
    except SkillOptError as exc:
        print(f"skillopt: cannot optimize: {exc}")
        return 2
    finally:
        if seeded and tuned_path.is_file() and tuned_path.read_bytes() == base_bytes:
            tuned_path.unlink()
            marker.unlink(missing_ok=True)

    payload = dict(result)
    errored = payload.get("reason") == "error"
    if errored:
        payload.update(failure)
    payload.update(
        {
            "dry_run": dry_run,
            "train_items": len(train_set),
            "val_items": len(val_set),
        }
    )
    print(json.dumps(payload, sort_keys=True))
    return 1 if errored else 0


def _default_memory_root() -> Path:
    return paths.memory_root()


def _default_reference_root() -> Path:
    return paths.notes_root()


def _resolve_skill_path(args: argparse.Namespace, config: atomizer_config.AtomizerConfig) -> Path:
    if args.skill_path:
        return Path(args.skill_path).expanduser()
    return atomizer_cli._resolve_skill_path(config)


def _build_default_hooks(
    config: atomizer_config.AtomizerConfig,
    skillopt_config: SkillOptConfig,
    *,
    memory_root: Path | None = None,
    dry_run: bool = False,
) -> tuple[HookFactory, HookFactory, HookFactory]:
    known_projects = atomizer_cli._known_projects(config.known_projects_file)
    # issue #157：與 dream 共用 profile 健康狀態。rollout 是 atomization task
    # class、送同一份 atomize prompt，確定性必敗的 profile（例如 cg 的呼叫
    # 格式錯誤）在這裡同樣會發生；judge／optimizer 記在 skillopt task class。
    # dry-run 只讀不寫。
    health = (
        ProfileHealthStore(profile_health_path(memory_root), read_only=dry_run)
        if memory_root is not None
        else None
    )

    def make_rollout():
        agent = ExternalAgentRouter(
            config.external_profiles,
            task_class="atomization",
            deadline_seconds=config.router_deadline_seconds,
            max_attempts=config.router_max_attempts,
            max_agent_calls=config.router_max_agent_calls,
            health=health,
        )
        return make_atomize_rollout(agent, known_projects, config=config)

    def make_score():
        judge = ExternalAgentRouter(
            config.external_profiles,
            task_class="skillopt",
            deadline_seconds=min(
                max(int(skillopt_config.judge_timeout), 1),
                FIXED_TIMEOUT_SECONDS,
            ),
            health=health,
        )
        return make_hybrid_score(judge, alpha=skillopt_config.alpha)

    def make_optimizer():
        optimizer = ExternalAgentRouter(
            config.external_profiles,
            task_class="skillopt",
            deadline_seconds=min(
                max(int(skillopt_config.judge_timeout), 1),
                FIXED_TIMEOUT_SECONDS,
            ),
            max_attempts=config.router_max_attempts,
            max_agent_calls=config.router_max_agent_calls,
            health=health,
        )
        return make_router_optimizer(optimizer)

    return make_rollout, make_score, make_optimizer


def run(args: argparse.Namespace) -> int:
    try:
        config, _ = atomizer_config.load_config()
    except atomizer_config.AtomizerConfigError as exc:
        print(f"skillopt: cannot load atomizer config: {exc}")
        return 2
    try:
        skillopt_config = load_skillopt_config(atomizer_cfg=config)
    except SkillOptConfigError as exc:
        print(f"skillopt: cannot load skillopt config: {exc}")
        return 2
    memory_root = Path(args.memory_root).expanduser()
    now = args.now or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    make_rollout, make_score, make_optimizer = _build_default_hooks(
        config, skillopt_config, memory_root=memory_root, dry_run=bool(args.dry_run)
    )
    return run_optimize(
        inbox_root=memory_root / "inbox",
        reference_root=Path(args.reference_root).expanduser(),
        skill_path=_resolve_skill_path(args, config),
        record_path=memory_root / "runtime" / "ledger" / "skillopt.jsonl",
        now=now,
        make_rollout=make_rollout,
        make_score=make_score,
        make_optimizer=make_optimizer,
        config=config,
        skillopt_config=skillopt_config,
        budget=args.budget,
        dry_run=args.dry_run,
        tuned_path=None if args.skill_path else atomizer_cli.tuned_skill_path(config),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="psc memory skillopt")
    subparsers = parser.add_subparsers(dest="skillopt_command", required=True)
    run_parser = subparsers.add_parser("run", help="optimize the atomize skill")
    run_parser.add_argument("--memory-root", default=str(_default_memory_root()))
    run_parser.add_argument("--reference-root", default=str(_default_reference_root()))
    run_parser.add_argument("--skill-path", default=None)
    run_parser.add_argument("--budget", type=int, default=1)
    run_parser.add_argument("--dry-run", action="store_true")
    run_parser.add_argument("--now", default=None)
    run_parser.set_defaults(func=run)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
