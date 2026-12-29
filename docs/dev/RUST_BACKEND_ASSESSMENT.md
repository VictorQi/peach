<!-- translated-from: docs/zh-CN/dev/RUST_BACKEND_ASSESSMENT.md sha256:6cc9fb12e48c -->

# Keeping the Peach React UI while replacing Python with Rust

**English** · [简体中文](../zh-CN/dev/RUST_BACKEND_ASSESSMENT.md)

**Use the Peach fork as the product repository and keep its React UI, player, tray and installer. Start by moving local video probing and contact sheets to Rust. Python retains control over scope, ledger writes and publication.** Replacing Python is architecturally feasible. The current Peach Next executable cannot take over the service port directly. The first release still needs Python.

[Find requests and Python handlers by page](REACT_PYTHON_ROUTES.md) · [Migration matrix](NATIVE_MIGRATION.md) · [Codebase map](CODEBASE_MAP.md)

## Scope

The baselines are Peach `52bc6a576` and Peach Next `f3c843a568e0`. The assessment follows React actions and queries through URL builders, HTTP methods, shared modules, FastAPI registration and handlers. CodeGraph and Codebase Memory helped cross-check callers. TypeScript and Python syntax trees identified imports, constants and dispatch tables. Source inspection resolved callbacks and SQL triggers. These are static relationships. The two backends have yet to run together.

| Entry points | Unique method and route pairs | Interpretation |
| --- | ---: | --- |
| Direct requests in React | 298 | 427 call sites using `apiGet`, `apiSend`, `apiSendBytes`, legacy `api` and native `fetch`. |
| Including React forms, resources and links | 309 | Includes the login form, images and download URLs supplied by the server. |
| Including shared modules | 340 | Four of their 35 pairs overlap with React. The combined total is 167 GET, 170 POST, 2 PUT and 1 HEAD. |

Of the 340 pairs, 318 use `/api/`. Methods count separately. Query parameters, action variants and response branches remain visible at the call sites. Several pages can share a request and one call site can select several destinations. Arbitrary runtime image URLs, browser-generated requests, deep links and external clients are outside the exhaustive count. Unlisted endpoints may have other consumers.

## From the page to Python

The [request layer](../../frontend/src/api.ts#L49) scopes applicable GET requests to the current library, sends same-origin credentials, handles cancellation and preserves error status and body. JSON submissions and [raw uploads](../../frontend/src/api.ts#L73) share error semantics. Login also uses an [HTML form](../../frontend/src/react/pages/login/login-page.tsx#L57). [Application setup](../../src/peach/api.py#L1200) mounts dedicated routers before the [GET](../../src/peach/routes_api.py#L851) and [POST](../../src/peach/routes_api.py#L896) catch-alls, which consult the [dispatch tables](../../src/peach/web_router.py#L600). Preserve match order, identity and local access rules, field errors and read revision snapshots.

### Adding a fourth folder to an existing library

| Action | React to Python | Observable behavior |
| --- | --- | --- |
| Add a folder in settings | [Read settings](../../frontend/src/react/settings/configuration.ts#L38) → `GET /api/configuration` → `read_configuration`. [Pick a folder](../../frontend/src/react/settings/media-settings.tsx#L75) → `POST /api/pick-folder`. | The picker returns a selection. Canceling submits nothing. Saving preserves existing root identities and library membership. |
| Save or save and scan | [Submit buttons](../../frontend/src/react/settings/media-settings.tsx#L418) → [save](../../frontend/src/react/settings/media-settings.tsx#L227) → `POST /api/configuration` → [save_configuration](../../src/peach/routes_configuration.py#L2104). | The payload includes the directory list, source rows when available, port and revision. Conflicting revisions return 409. Both saves request a reload. Only save and scan writes a `configured` scan request. |
| Reload the Windows tray service | [SetupGate.poll](../../src/peach/tray.py#L1149) → `start_first_scan` → `peach process configured` → [CLI](../../src/peach/cli.py#L570) → [process_library](../../src/peach/library_processing.py#L4068). | Configured sources define the scope. Existing roots may be visited again. The CLI registers the run and queues follow-ups. A save receipt confirms persistence only. |
| Add the first folder to an empty library | [LibraryImportPanel](../../frontend/src/react/catalog-grid/library-import-panel.tsx#L99) → `POST /api/library-imports` → [add_library_folder](../../src/peach/routes_configuration.py#L2069) → [enqueue](../../src/peach/media_imports.py#L61) → [executor](../../src/peach/followups.py#L369) → [run](../../src/peach/media_imports.py#L112). | An outstanding task is reused by root ID. Only the selected root is projected. Progress resumes by run ID. The add controls appear only for an empty library. |
| Open scanning and collection | [Read estimates, directories and progress](../../frontend/src/react/library-processing/library-processing.ts#L132) and [send commands](../../frontend/src/react/library-processing/library-processing-card.tsx#L196) → `GET/POST /api/library-processing` → the `process` callback inside [w_library_processing](../../src/peach/web_library_processing.py#L738). | GET uses `q_library_processing`. Only commands that start work enter processing. Preserve stage, selection, directory, checkpoints and job identity. |

Validate the first release through settings on a populated library. The fourth folder should appear once, the original three should retain their ownership, scanning should honor settings and the new items should be searchable and playable. Limiting future runs to the new root could reuse the single-root task but changes the scope of save and scan and warrants a separate design.

### Scanning, contact sheets, covers and classification

1. [Scanning](../../src/peach/library_processing.py#L2791) maintains per-root checkpoints and calls `scan_location`. Full runs proceed through `_prepare_processing_media → _probe_sources` as enabled. Scan-only and preview-only runs have separate early exits.
2. [Probing](../../src/peach/media_probe.py#L145) goes through `probe_unmeasured → _record → _measure_batches` and dispatches `measure → probe_file` on a thread pool. Python commits duration, display dimensions, codec, frame rate, audio presence and three classification fields per item. **Local probing can modify source files.** [prepare_local](../../src/peach/mp4layout.py#L200) adjusts four bytes in eligible MP4/M4V files in place and maintains a recovery journal. Read-only workflows must branch before that step and verify writes across the whole path.
3. [Local metadata](../../src/peach/library_processing.py#L3528) reads NFO files and companion posters under field ownership rules. Eligible videos with previews enabled go through [frame extraction](../../src/peach/library_processing.py#L3235), retries, tiling, validation and atomic publication. The update to `asset.snapshot_path` checks ID, path, location and active status. The outer loop handles OCR, timeouts, retries and checkpoints.
4. [External collection](../../src/peach/library_processing.py#L3023) checks metadata, cover, network and budget policies separately. Candidates flow through `_merge_candidates → _apply_finished_candidates → auto_apply_metadata`. [Applying candidates](../../src/peach/metadata_auto_apply.py#L1798) respects ownership for studio and series fields and entity links. Performers have a dedicated branch. Fields that fail automatic acceptance remain subject to review. [Finalization](../../src/peach/library_processing.py#L3135) schedules official samples, portraits and studio artwork according to scope and settings. Images can still be pending after the main job finishes.

### Home, task overlay and indexes

- **Home** goes from [fetchCatalogPage](../../frontend/src/react/catalog-grid/catalog-grid.ts#L72) through `GET /api/items` to [q_items](../../src/peach/web_catalog.py#L659). Preserve numeric IDs, pagination, file and work totals, multipart groups and editions. An empty first page triggers a one-item unfiltered query to distinguish an empty library from a filter with no matches. Details require a separate `/api/item` request.
- **Progress** comes from the [global poll](../../frontend/src/running-tasks.ts#L24) of `/api/result-updates`. The task center has separate [list and control requests](../../frontend/src/react/activity/tasks.ts#L152). [q_result_updates](../../src/peach/web_tasks.py#L37) separates progress from data revisions. While busy with no foreground generation change, background versions are coalesced over 30 seconds. The [refresher](../../frontend/src/react/result-updates.tsx#L36) invalidates affected query groups. Extracting frames should not reload the whole page. Measure grid width, column count and scroll position across overlay transitions separately. Backend throttling cannot establish layout stability.
- **Performers, studios, series and agencies** use [indexUrl](../../frontend/src/react/index/index-data.ts#L219) and `/api/index → _get_index → q_index`. Details use `/api/entity`. The [agency branch](../../src/peach/web_entity.py#L878) counts people through `entity_membership`, derives works through members and looks up the official link icon. Migrating work-to-performer links alone loses this relationship.
- **Artwork** follows the [card rules](../../frontend/src/card-art/markup.ts#L111) for entity images, studio logos, covers, representative portraits and site icons. Preserve cover versioning, size tiers and front cropping. [Hover](../../frontend/src/card-art/hover.ts#L119) can cycle through `/poster` tiles or seek in the source over `/stream`. This path does not require a separate preview video file per item at scan time.

### Playback, exit and resume

[Source selection](../../frontend/src/player/stream.ts#L83) calls [stream_plan](../../src/peach/routes_media.py#L464), tries the original, a direct stream or HLS as directed, and cancels by session on exit. Replacing [stream](../../src/peach/routes_media.py#L394) requires Range, HEAD, repaired headers, mounted sources and transcoding fallback. [Telemetry](../../frontend/src/player/telemetry.ts#L70) writes viewing activity to `/api/activity`. Separately, [syncPosition](../../frontend/src/player/progress.ts#L55) sends `PUT /api/player/memory`, sharing [remember_subtitles](../../src/peach/routes_subtitles.py#L125) with subtitle state. The client checks the returned `position.updated_at` so stale acknowledgements cannot supersede newer progress.

## Where Rust fits

Among the 318 API pairs, 14 distinct path strings in Next match 16 client requests. At least two methods differ. Peach reads `GET /api/diagnostics`, while Next provides POST there. Peach saves through `POST /api/settings`, while Next exposes GET there. Even with matching methods, Peach needs history and parent-child relationships from `GET /api/tasks`. Next returns roots and capabilities. Path overlap cannot establish compatibility.

| Delivery order | Reuse and ownership | Verification and rollback |
| --- | --- | --- |
| 1. Local probing and contact sheets | Extract `invoke`, `probe`, `extract` and `assemble_contact` from Next’s `src/local/preview.rs`. Python invokes a bundled Rust worker for authorized files and receives probe values, temporary images and error categories. Python owns scheduling, cancellation, publication and all ledger writes. | Add a fourth folder first, then check empty-library import and manual processing. Test bad frames, cancellation, restart and repeated commands. Restore the original functions without migrating tables. |
| 2. Media reads and queries | Move local byte delivery first, then home, detail and index reads. Preserve sessions, errors and revision publication. | Compare headers, byte ranges and cancellation on the same file. Compare sorting, grouping, artwork and resume on the same ledger. Revert individual routes to Python. |
| 3. Writes and host lifecycle | Transfer task recovery, metadata review and field ownership by domain, then login, page assembly, upgrades, backups and tray lifecycle. | Keep one writer per state. Remove Python after clean install, upgrade, restart recovery and rollback work without it. |

**Scope of the first release.** Download post-processing and upgrade repairs also call `process_library`. [Idle work](../../src/peach/web_idle_work.py#L142) generates previews directly. Limit the first integration to intended callers. Leave Next’s `local_app`, `run`, `Job::save` and `next_preview` out of the port. Keep a single tray, service and production ledger. Before switching, reconcile any Next-only folders, manual edits, playback positions and outstanding jobs by file identity.

**Measured differences.** Three synthetic 720 × 576 H.264 clips at 25 fps used pixel aspect ratios of 1:1, 16:15 and 8:9. The original [display_dimensions](../../src/peach/media_probe.py#L60) produced widths of 720, 768 and 640. Next’s `parse_probe` produced 720 for all three. Peach samples nine midpoints in the central 94% of the video. Next uses nine midpoints over the full duration. Match the current behavior first, then compare elapsed time, CPU, memory and cancellation cleanup on the same files. FFmpeg already runs natively. Rust speedup remains unmeasured.
