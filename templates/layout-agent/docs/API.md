# Client workflow

Coordinates for edit calls are workspace-absolute micrometres unless specified. Native via definitions expose DBU dimensions; use `dbu_per_micron` to convert.

1. `tools`: inspect live tools/actions.
2. `claim_region`: use exact region ID from user. Keep session token private.
3. `inspect_region`: layout, rules, reference, net projections, and on-demand RC parasitics (`kind="parasitics"`).
4. `edit_region`: supply `expected_revision` and reviewed operation batch.
5. `check_region`: asynchronous local connectivity, rules, and advisory checks.
6. `server_drc_region`: asynchronous server DRC using isolated native copy.
7. `capture_region`: scoped screenshots for review.
8. `release_region`: `done` requires complete-region evidence (optionally with `sync_to_virtuoso=true` / `release --outcome done --sync-to-virtuoso`); `handoff` preserves intermediate work.

`route_region` is disabled by default until enabled in process UI. `reference_cases` manages references, `workspace` handles explicit snapshots, operation-region frame management (`create_region`, `dissolve_region`, `sync_regions`), and decoupled Virtuoso cooperative `pull`/`sync`.

## Cooperative Virtuoso <-> CoLayout sync

CoLayout supports decoupled spatial collaboration: while agents work inside local `OperationRegion`s, humans can edit outside in Virtuoso GUI.

- `api.py --client <name> workspace status`: returns `revision`, `pending_operations`, `active_regions`, and `regions` summary.
- Region frame management:
  - `api.py --client <name> workspace create_region --bounds XMIN YMIN XMAX YMAX [--name <name>] [--pin-mode fixed|directional] [--parent-id <id>] [--blocked-layers L1 L2 ...] [--note <text>]`
  - `api.py --client <name> workspace dissolve_region --region-id <id>`
  - `api.py --client <name> workspace sync_regions`
- `api.py --client <name> workspace pull`: fetches outside-region Virtuoso edits and merges them beneath final region snapshots.
- `api.py --client <name> workspace sync [--region-id <id>]`: pushes non-leased region edits or completed region subtree onto Virtuoso's latest layout via final-snapshot overwrite.
- `api.py --client <name> release --outcome done --sync-to-virtuoso`: releases accepted region and pushes subtree to Virtuoso.
- **Guard errors (`VIRTUOSO_UNSAVED_CHANGES` & `VIRTUOSO_EDIT_IN_REGION`)**: if Virtuoso has unsaved changes, save (`F2`) or revert and retry. If an edit overlaps an `OperationRegion`, `pull`/`sync` aborts and reports conflicting object names, kinds, layers, coordinates, and region names so the human can move or remove shapes in Virtuoso and save (`F2`).

Useful conventions:
- Build interior with directional PINs, tighten region, select fixed PIN mode, and route to boundary access.
- Tightening adds half largest own/child PIN dimension per axis plus 10% (at least one grid step), rounded outward.
- Internal-metal contact warning is advisory.
- Server report filtering follows approved process policy; `include_waived=true` shows filtered records.
- Unknown outcome: retain pending and use same request ID/body.

Read `api.py --help` for CLI usage.

## Preparing a raw edit

Run `api.py --client <name> inspect layout` and use top-level revision as `expected_revision`. Save action arguments JSON under `requests/`, then call `api.py --client <same-name> call edit_region --args requests/edit.json --wait-seconds 20`.
