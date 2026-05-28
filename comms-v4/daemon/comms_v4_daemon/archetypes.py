"""Role archetype registry for Agent C2.

Archetypes are advisory metadata. They help humans and agents agree on what a
role usually owns, but they do not restrict custom project roles.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


BUILTIN_ARCHETYPES: list[dict[str, Any]] = [
    {
        "id": "orchestrator",
        "label": "Orchestrator",
        "summary": "Routes work, owns priority, queue placement, dispatch, and system cadence.",
        "default_queues": ["orchestrator-route"],
        "aliases": ["lead", "dispatcher"],
    },
    {
        "id": "architect",
        "label": "Architect",
        "summary": "Turns goals into specs, integration boundaries, acceptance criteria, and review gates.",
        "default_queues": ["architecture", "design"],
        "aliases": ["spec", "systems"],
    },
    {
        "id": "implementation",
        "label": "Implementation",
        "summary": "Ships code against tickets and specs, with tests and closeout evidence.",
        "default_queues": ["implementation", "build"],
        "aliases": ["implementer", "developer", "dev"],
    },
    {
        "id": "research",
        "label": "Research",
        "summary": "Investigates unknowns, validates assumptions, gathers references, and reports options.",
        "default_queues": ["research", "audit-pool"],
        "aliases": ["analysis"],
    },
    {
        "id": "qa",
        "label": "QA",
        "summary": "Validates acceptance criteria, regressions, smoke checks, and human-test queues.",
        "default_queues": ["qa", "review", "validation"],
        "aliases": ["test", "validation"],
    },
    {
        "id": "audit",
        "label": "Audit",
        "summary": "Reviews behavior, risks, invariants, code surfaces, and evidence quality.",
        "default_queues": ["audit", "review"],
        "aliases": ["reviewer"],
    },
    {
        "id": "data",
        "label": "Data",
        "summary": "Owns data pipelines, imports, exports, migrations, and source-data integrity.",
        "default_queues": ["data", "pipeline"],
        "aliases": ["etl"],
    },
    {
        "id": "tooling",
        "label": "Tooling",
        "summary": "Maintains developer tooling, scripts, packaging, CI, and local automation.",
        "default_queues": ["tooling", "infra"],
        "aliases": ["infra", "devtools"],
    },
    {
        "id": "builder",
        "label": "Builder",
        "summary": "Assembles demos, prototypes, integration surfaces, and visible end-to-end slices.",
        "default_queues": ["builder", "demo"],
        "aliases": ["prototype"],
    },
]


def list_archetypes() -> list[dict[str, Any]]:
    archetypes = {item["id"]: dict(item) for item in BUILTIN_ARCHETYPES}
    for item in _load_extension_archetypes():
        archetype_id = item.get("id")
        if not archetype_id:
            continue
        existing = archetypes.get(archetype_id, {})
        merged = {**existing, **item}
        merged.setdefault("aliases", [])
        merged.setdefault("default_queues", [])
        archetypes[archetype_id] = merged
    return sorted(archetypes.values(), key=lambda item: item["id"])


def known_role_ids() -> tuple[str, ...]:
    ids: set[str] = set()
    for archetype in list_archetypes():
        ids.add(archetype["id"])
        ids.update(archetype.get("aliases") or [])
    return tuple(sorted(ids))


def _load_extension_archetypes() -> list[dict[str, Any]]:
    path = os.environ.get("QTC_ARCHETYPES_PATH")
    if not path:
        return []
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, dict):
        data = data.get("archetypes", [])
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]
