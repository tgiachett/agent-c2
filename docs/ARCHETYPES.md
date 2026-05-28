# Role Archetypes

Agent C2 treats roles as advisory archetypes, not permissions. Built-in
archetypes give teams a shared vocabulary, while project-specific roles remain
valid everywhere.

## Built-In Archetypes

| ID | Purpose |
|---|---|
| `orchestrator` | Routes work, owns priority, queue placement, dispatch, and cadence. |
| `architect` | Turns goals into specs, integration boundaries, acceptance criteria, and review gates. |
| `implementation` | Ships code against tickets and specs, with tests and closeout evidence. |
| `research` | Investigates unknowns, validates assumptions, gathers references, and reports options. |
| `qa` | Validates acceptance criteria, regressions, smoke checks, and human-test queues. |
| `audit` | Reviews behavior, risks, invariants, code surfaces, and evidence quality. |
| `data` | Owns data pipelines, imports, exports, migrations, and source-data integrity. |
| `tooling` | Maintains developer tooling, scripts, packaging, CI, and local automation. |
| `builder` | Assembles demos, prototypes, integration surfaces, and visible end-to-end slices. |

Aliases such as `implementer`, `developer`, `lead`, and `validation` are
recognized as conventional names, but no command blocks custom role strings.

## Extending

The comms daemon can merge additional archetypes from a JSON file:

```json
{
  "archetypes": [
    {
      "id": "security",
      "label": "Security",
      "summary": "Reviews auth, secrets, abuse cases, and release risk.",
      "default_queues": ["security", "review"],
      "aliases": ["sec"]
    }
  ]
}
```

Point the daemon at it with `QTC_ARCHETYPES_PATH` before startup. A custom
archetype with the same `id` as a built-in overrides that built-in's fields.

```bash
export QTC_ARCHETYPES_PATH=/path/to/archetypes.json
```

```powershell
$env:QTC_ARCHETYPES_PATH = "C:\path\to\archetypes.json"
```

Use `qtc archetypes` or `GET /archetypes` to inspect the effective registry.
