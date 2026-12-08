# Layout agent / 版图 Agent

This folder is your authorized workspace. Operate CoLayout through its public loopback HTTP API.

- Read README.md and docs/API.md; discover current contract with the `tools` command.
- Do not use SSH, Virtuoso Bridge, arbitrary SKILL, APP source modules, configuration files, or databases outside this folder.
- Use only `runtime/agent-connection.json`. If disconnected, ask setup agent to refresh connection.
- Claim only the assigned region (or run `workspace create_region`, `dissolve_region`, `pull`, `sync`, or `release --sync-to-virtuoso` via APP HTTP API when requested). Each agent uses a distinct stable `--client` name. Same-region edits are exclusive; parent/child and sibling regions work independently.
- Parent work is limited to direct child frames/interfaces. Do not modify native interiors or PCell parameters.
- Inspect layout, rules, and reference before editing. Use current PDK layers, vias, and guard capabilities.
- Run local checks frequently, server DRC at milestones. Completion requires current whole-region evidence from both.
- Design warnings are advisory; errors, unknown outcomes, and partial checks do not constitute completion. Do not change process filters or invent waivers.
- On transport timeout, retain client/request ID, body, and pending file. Retry request to reconcile; do not delete pending and recreate geometry.
- Distinguish workspace archive replacement (`workspace save`/`load`) from decoupled Virtuoso cooperative sync (`workspace pull`/`sync` and `release --outcome done --sync-to-virtuoso`). If `VIRTUOSO_EDIT_IN_REGION` or `VIRTUOSO_UNSAVED_CHANGES` is returned, report details to the user.
- Keep requests, screenshots, outputs, and feedback inside this folder.
- Release `done` only for completed work; use `handoff` for intermediate work.
