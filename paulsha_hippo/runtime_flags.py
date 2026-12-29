"""issue-136-knowledge-hygiene flags：從 canonical config.yaml best-effort 讀取，缺鍵／壞檔一律預設。"""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from paulsha_hippo import paths
from paulsha_hippo.push_shadow import PushShadowConfig, parse_config as _parse_push_shadow

_READ_HINTS = ("read", "show")


@dataclass(frozen=True)
class HygieneFlags:
    collapse_same_topic: bool = True
    read_hint: str = "show"
    followups_enabled: bool = True
    # #158（#148 H1）：push shortlist 確定性收窄 shadow 量測；預設關閉，開啟後注入不變、
    # 只多寫 runtime/ledger/push_shadow.jsonl。鍵：`shortlist.push_shadow.*`。
    push_shadow: PushShadowConfig = PushShadowConfig()
    # #182（R1）：有界短清單與送達觀測受控旗標；預設關閉，僅涵蓋具相符版本與能力檢查通過的 prompt wrapper。
    bounded_delivery: bool = False
    # #222：跨電腦共用筆記的資料夾；空字串表示不啟用。判定見 `shared_knowledge.locate`。
    shared_knowledge: str = ""
    # 刻意不含 `episodic_filter`：那個鍵由 atomizer 自己讀（`AtomizerConfig.
    # episodic_filter` → `pipeline._publish` 的降層分支），這裡再放一份沒有任何
    # 讀取端，只會讓人以為改這裡就會生效。`atomizer.yaml` 的鍵本身保留不動。


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def load_flags(config_path: Path | None = None) -> HygieneFlags:
    path = Path(config_path) if config_path is not None else paths.atomizer_config_path()
    try:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return HygieneFlags()
    data = _mapping(data)
    shortlist = _mapping(data.get("shortlist"))
    followups = _mapping(data.get("followups"))
    hint = shortlist.get("read_hint")
    shared = data.get("shared_knowledge")
    return HygieneFlags(
        collapse_same_topic=_bool(shortlist.get("collapse_same_topic"), True),
        read_hint=hint if hint in _READ_HINTS else "show",
        followups_enabled=_bool(followups.get("enabled"), True),
        push_shadow=_parse_push_shadow(shortlist.get("push_shadow")),
        bounded_delivery=_bool(shortlist.get("bounded_delivery"), False),
        shared_knowledge=shared.strip() if isinstance(shared, str) else "",
    )
