"""Minimal config helpers for Stage 2 memory importer."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import yaml

from paulsha_hippo import paths


LOGGER = logging.getLogger("paulsha_hippo.importer")


@dataclass(frozen=True)
class ProjectConfig:
    slug: str
    roots: tuple[str, ...] = ()
    remotes: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectsConfig:
    projects: tuple[ProjectConfig, ...] = ()
    aliases: dict[str, str] | None = None
    families: tuple[tuple[str, ...], ...] = ()

    def __post_init__(self) -> None:
        if self.aliases is None:
            object.__setattr__(self, "aliases", {})


def default_projects_path(memory_root: str | Path | None = None) -> Path:
    return paths.projects_config_path(memory_root)


def _strings(value: object) -> tuple[str, ...]:
    return tuple(item for item in value if isinstance(item, str) and item) if isinstance(value, list) else ()


def parse_projects_config(text: str) -> ProjectsConfig:
    """解析 projects.yaml；hook 路徑也會讀它，壞檔記 warning 後視為空設定，不中斷。"""
    try:
        # BaseLoader 保留純量原文：slug／alias 寫 on、001 時不得變成 True、1。
        data = yaml.load(text, Loader=getattr(yaml, "CBaseLoader", yaml.BaseLoader))  # noqa: S506
    except yaml.YAMLError as exc:
        LOGGER.warning("projects.yaml is not valid YAML, ignoring it: %s", exc)
        return ProjectsConfig()
    data = data if isinstance(data, dict) else {}
    entries = data.get("projects")
    projects: list[ProjectConfig] = []
    for name, entry in (entries if isinstance(entries, dict) else {}).items():
        entry = entry if isinstance(entry, dict) else {}
        slug = entry.get("slug")
        projects.append(
            ProjectConfig(
                slug=slug if isinstance(slug, str) and slug else name,
                **{key: _strings(entry.get(key)) for key in ("roots", "remotes", "aliases")},
            )
        )
    raw_families = data.get("families")
    families = [_strings(family) for family in raw_families] if isinstance(raw_families, list) else []

    aliases: dict[str, str] = {}
    for project in projects:
        for alias in project.aliases:
            if alias in aliases:
                LOGGER.warning(
                    "alias collision for %s: keeping %s, ignoring %s",
                    alias,
                    aliases[alias],
                    project.slug,
                )
                continue
            aliases[alias] = project.slug
    return ProjectsConfig(projects=tuple(projects), aliases=aliases, families=tuple(families))


def load_projects_config(path: str | Path | None) -> ProjectsConfig:
    if path is None:
        return ProjectsConfig()
    config_path = Path(path)
    if not config_path.exists():
        return ProjectsConfig()
    return parse_projects_config(config_path.read_text(encoding="utf-8"))
