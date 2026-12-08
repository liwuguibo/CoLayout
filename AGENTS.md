# CoLayout setup and development

This is the source/maintenance conversation. Start with README.md (Chinese default) or README.en.md (English). The separate layout conversation uses only its generated client folder and public APP API.

## Route the task before acting

- Fresh deployment: follow [Agent setup runbook](docs/en/agent-setup.md) and project skills. Report readiness and review state.
- Existing installation / bug fix: read [Source takeover](docs/en/maintainer-guide.md), [Architecture](docs/en/architecture.md), [Implementation guide](docs/en/internals.md) and [Development](docs/en/development.md) (Chinese equivalents under docs/zh). Inspect active installation and preserve work.
- Process configuration: use [.agents/skills/colayout-pdk/SKILL.md](.agents/skills/colayout-pdk/SKILL.md).
- Create/replace layout workspace: use [.agents/skills/colayout-layout-agent/SKILL.md](.agents/skills/colayout-layout-agent/SKILL.md).

All required maintenance instructions ship in this repository. Resolve disagreements by inspecting current implementation, tests, and user requirements.

## Clone-and-initialize request maintenance handoff

A short clone/initialize request is sufficient. The user supplies target server/process and instance-specific information; this repository owns the detailed workflow. Read linked guides and execute authorized steps without asking the user to restate them.

Treat the checkout containing this file as the project root and source-maintenance workspace. Project skill registration keeps the two tracked skills under `.agents/skills` and installs the upstream Virtuoso skill through `setup.ps1` (Windows) or `setup.sh` (Linux). Verify SKILL.md files with `tools/check_environment.py`.

The user's initial prompt may supply only server IP and process name. Inspect existing SSH configuration or known Bridge environment. Determine candidate Virtuoso PIDs and working directories read-only, then choose the intended window with the user if ambiguous.

Complete independent authorized steps even when a process proposal is pending human review (e.g., create and verify the layout-client folder). Pushing a proposal completes submission, not activation.

For multiple Bridge environments, verify ports, tunnel destination, and VB_HOME/profile before reuse. Use bounded retry for transient first-start status.

## First setup, in order

1. Confirm local OS and intended server. Virtuoso runs on a reachable Linux server/VM with licensed tools and PDK.
2. Install dependencies with `setup.ps1` (Windows) or `setup.sh` (Linux). Setup pins/verifies Virtuoso Bridge Lite and installs the upstream Virtuoso skill.
3. Use project `.venv` Python. Configure with `python -m colayout_lite.bootstrap configure --host <host> --user <user> --remote-root <project>`, or import endpoint settings with `--existing-env` (`--profile` for named profile). Both create a project-owned `.env`, `VB_HOME/runtime` directories, unique profile/client ID, and local tunnel port.
4. Run bootstrap doctor to address missing host details, SSH authentication, or network errors.
5. Run bootstrap windows/connect. Present CIW choices and use user selection. `connect` reuses existing daemon without injecting setup into CIW; only first-load uses `connect --bootstrap`. Verify connected PID/project/sample.
6. Start APP through `tools/project.ps1` (Windows) or `tools/project.sh` (Linux) start. Use `colayout-pdk` skill to collect saved sample and submit proposal. Human approval in APP is required.
7. Use `colayout-layout-agent` to create separate layout folder, verify connection/archive path, and hand to a new conversation with only that folder's permissions.

If user supplies prepared process package, follow import/review flow.

## Maintenance invariants

- UI and HTTP share one Workspace/Editor/UID/undo history. Domain services handle shared physical/permission rules.
- Local operation regions do not create OA child cells. Same-region edits are exclusive; parents manage direct child shells/interfaces only. Leaf PCells are checked; true native hierarchy is opaque.
- Only explicit synchronization writes source layout. Preserve source/dependency/geometry/net checks, `VIRTUOSO_UNSAVED_CHANGES` and `VIRTUOSO_EDIT_IN_REGION` spatial intrusion guards, history-free final-snapshot region overwrite & outside-region merging, active region leases, non-fabricating transient highlight region warning guides (`ltSyncRegionGuides`), transaction receipts, and reconciliation.
- Checkpoints and logs are runtime/user data. Keep `.env`, artifacts, `.colayout`, PDKs, layouts, and agent histories out of Git.
- Native work uses installed upstream Virtuoso skill and verified APIs/documentation.
- Use `.venv` Python 3.13. Changes to transactions, geometry, or permissions require behavior tests; UI changes require real Qt interaction on current desktop and `pythonw` validation on Windows. Use `QEventLoop` for background tests.
- Run regression suite, source/privacy audit, and clean-install check before release.
- Keep documentation aligned with live API. Read `docs/en/contributing.md`, `docs/en/security.md`, and `docs/en/licensing.md` before changing distribution boundaries.
