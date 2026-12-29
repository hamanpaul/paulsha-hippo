# paulshaclaw/memory/moc/faceout.py
from __future__ import annotations

from pathlib import Path

from ..ledger import lifecycle


def mark_faceout(memory_root: Path) -> None:
    wiki = memory_root / "knowledge" / "wiki-moc.md"
    if not wiki.exists():
        return
    folded = lifecycle.fold_lifecycle(lifecycle.read_events(memory_root))
    lines = ["", "## Faceout", ""]
    for rid, rec in sorted(folded.items()):
        if rec["last_state"] == "decayed":
            lines.append(f"- {rid} — decayed: {rec['last_reason']}, since {rec['last_event_ts']}")
    with wiki.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
