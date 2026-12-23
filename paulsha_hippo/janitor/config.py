"""
Janitor configuration loader and hash.
"""
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from paulsha_hippo import paths
from paulsha_hippo.config_migration import deep_merge as _deep_merge


class JanitorConfigError(Exception):
    """Configuration error in janitor subsystem."""
    pass


@dataclass
class JanitorConfig:
    """Janitor configuration dataclass."""
    schema_version: str
    default_decay_age_days: int
    by_artifact_kind: dict[str, int]
    check_provenance_path: bool
    check_provenance_commit: bool
    decay_superseded: bool


DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent
_SUPPORTED_SCHEMA_VERSION = "1"
_DEFAULT_SENTINEL = object()


def _load_yaml(path: Path) -> dict:
    """Load YAML file, fallback to JSON if PyYAML unavailable."""
    try:
        import yaml
    except ImportError:
        # Fallback to JSON - lifecycle.yaml is valid YAML but we need yaml for this
        raise JanitorConfigError(
            f"PyYAML not available and {path.name} requires YAML parsing"
        )

    try:
        with path.open('r') as f:
            return yaml.safe_load(f)
    except JanitorConfigError:
        raise
    except OSError as exc:
        raise JanitorConfigError(f"Cannot read config file {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise JanitorConfigError(f"Invalid YAML in config file {path}: {exc}") from exc


def _compute_hash(config_dict: dict) -> str:
    """Compute deterministic sha256 hash of config."""
    canonical = json.dumps(config_dict, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _typed(mapping: dict, key: str, kind: type, label: str | None = None) -> Any:
    """取出 ``key`` 並檢查型別；整數另外必須為正，且不接受 bool。"""
    value = mapping.get(key)
    label = label or key
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise JanitorConfigError(f"{label} must be a{'n' if kind is int else ''} {kind.__name__}")
    if kind is int and value <= 0:
        raise JanitorConfigError(f"{label} must be positive")
    return value


def _parse_config(merged: dict) -> JanitorConfig:
    """Parse merged config dict into JanitorConfig."""
    ttl = _typed(merged, "ttl", dict)
    default_decay_age_days = _typed(ttl, "default_decay_age_days", int)
    by_artifact_kind = _typed({"by_artifact_kind": {}, **ttl}, "by_artifact_kind", dict)
    for kind in by_artifact_kind:
        _typed(by_artifact_kind, kind, int, f"by_artifact_kind[{kind!r}]")
    source_checks = _typed(merged, "source_checks", dict)
    return JanitorConfig(
        schema_version=str(merged.get("schema_version", "")),
        default_decay_age_days=default_decay_age_days,
        by_artifact_kind=by_artifact_kind,
        check_provenance_path=_typed(source_checks, "check_provenance_path", bool),
        check_provenance_commit=_typed(source_checks, "check_provenance_commit", bool),
        decay_superseded=_typed(_typed(merged, "supersede", dict), "decay_superseded", bool),
    )


def load_config(
    default_dir: str | Path | None = None,
    override_path: str | Path | None | object = _DEFAULT_SENTINEL
) -> tuple[JanitorConfig, str]:
    """
    Load janitor configuration with optional override.
    
    Args:
        default_dir: Directory containing lifecycle.yaml (default: janitor module dir)
        override_path: Override config path. If sentinel (default), checks
            ~/.config/paulshaclaw/janitor.override.yaml if it exists.
            If None, no override is used.
    
    Returns:
        Tuple of (JanitorConfig, config_hash)
    
    Raises:
        JanitorConfigError: On unsupported schema version or invalid config
    """
    if default_dir is None:
        default_dir = DEFAULT_CONFIG_DIR
    else:
        default_dir = Path(default_dir)
    
    # Load base config
    lifecycle_path = default_dir / "lifecycle.yaml"
    if not lifecycle_path.exists():
        raise JanitorConfigError(f"lifecycle.yaml not found at {lifecycle_path}")
    
    base_config = _load_yaml(lifecycle_path)
    
    # Determine override path
    if override_path is _DEFAULT_SENTINEL:
        override_path = paths.config_path("janitor.override.yaml")
        if not override_path.exists():
            override_path = None
    elif override_path is not None:
        override_path = Path(override_path)
    
    # Merge with override if present
    if override_path is not None:
        override_config = _load_yaml(override_path)
        if override_config is None:
            override_config = {}
        elif not isinstance(override_config, dict):
            raise JanitorConfigError(
                f"Override config must be a dict, got {type(override_config).__name__}"
            )
        merged = _deep_merge(base_config, override_config)
    else:
        merged = base_config
    
    # Check schema version
    schema_version = str(merged.get("schema_version", ""))
    if schema_version != _SUPPORTED_SCHEMA_VERSION:
        raise JanitorConfigError(
            f"Unsupported schema_version: {schema_version}. "
            f"Supported: {_SUPPORTED_SCHEMA_VERSION}"
        )
    
    # Parse config
    config = _parse_config(merged)
    
    # Compute hash
    config_hash = _compute_hash(merged)
    
    return config, config_hash
