# comms v4 cutover checklist

Status: not approved for cutover.

This checklist is the operational gate between the active v3 markdown comms system and the v4 daemon. Phase 8 ships the migration tooling and bridge mode only; Phase 9 must not start until every item below is checked and the user explicitly says "go".

## Required gates

- [x] Phases 0-8 implementation code shipped.
- [x] v3 import script exists: `scripts/import-v3.py`.
- [x] Bridge mode exists behind explicit `QTC_BRIDGE_V3_ROOT`.
- [ ] Bridge mode has run for at least 7 days.
- [ ] Daily v3-v4 diff checks show zero discrepancies for the bridge window.
- [ ] Every active agent has run `qtc inbox` and verified its state.
- [ ] User has opened the dashboard Italy projection, node projection, concern graph, and one task detail panel.
- [ ] End-to-end thread test passed: `qtc send`, recipient sees it, recipient replies with `--re`, sender resolves.
- [ ] Daemon crash/restart test passed and recovered from `state.db`.
- [ ] Architect has committed `comms/FROZEN.md` only after user approval.
- [ ] User explicitly said "go" on cutover.

## Revert path

If v4 cutover fails, keep v3 readable and revert the cutover commit. Agents resume the v3 prompt, read their own `comms/agents/<id>/status.md`, and continue using the per-channel markdown files. The v4 database and exported markdown remain as migration evidence, not the active comms surface.
