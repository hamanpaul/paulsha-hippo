from __future__ import annotations

from .schema import PHASES


def build_lifecycle_template(
    *,
    project: str,
    current_slice: str,
    workflow_version: str = "0.1.0",
) -> dict[str, object]:
    return {
        "project": project,
        "current_slice": current_slice,
        "current_phase": "research",
        "workflow_version": workflow_version,
        "last_ship": None,
        "open_rework": [],
        "open_rewind": [],
        "stale_spikes": [],
        "gates": {
            phase: {
                "last_check": None,
                "status": None,
            }
            for phase in PHASES
        },
    }
