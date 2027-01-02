<!-- translated-from: docs/zh-CN/dev/TESTING.md sha256:3f8648354901 -->

# Testing

**English** · [简体中文](../zh-CN/dev/TESTING.md)

This document is for contributors who change Peach code: how to run tests after a change, which tests `auto` selects, what new tests should look like, what CI runs, and how to install development dependencies. For the test runner's own sharding, resuming, test records, machine-wide slots, and CI proof, see [Test runner](TEST_RUNNER.md). For the pre-release dependency upgrade batch, artifact smoke tests, and in-place upgrade acceptance, see [Releasing](../maintain/RELEASING.md).

## Quick start

### Official entry point

Each platform has exactly one test entry point. Run it from the root of the current [isolated worktree](GLOSSARY.md). The entry point prepares the environment, selects tests, and issues the test record. You can use hand-built `unittest` or `npm test` commands for troubleshooting, but they don't produce a valid record.

Windows (PowerShell):

```powershell
& .\scripts\test.ps1
```

macOS/Linux:

```sh
./scripts/test.sh
```

Without arguments, the entry point selects tests from your changes (`auto`). To run everything explicitly, use `-Scope full` on Windows, or pass `full` as the first argument on macOS/Linux.

Before running tests, the entry point completes these preparation steps in order:

- An isolated worktree syncs its own `.venv` with `uv sync --locked --all-extras`. If the local environment is missing, the entry point uses the Python of the [main checkout](GLOSSARY.md) to start preparation, but tests still run in the newly created local environment. The sync ignores external `VIRTUAL_ENV` and `UV_PROJECT_ENVIRONMENT`, and rejects a `.venv` that points outside the worktree.
- If the isolated worktree has no `frontend/node_modules` yet, the entry point runs `npm ci` once from the lock file. If the directory exists but doesn't match the lock file, or npm can't be found, it exits with `3` and prints the command to run. It doesn't reinstall automatically, so it never leaves a half-installed directory while a preview server holds it.
- The main checkout only checks dependencies, read-only ([ADR-0091](../adr/0091-restart-prepares-runtime.md)), and exits with `3` when a package is missing. The restart flow syncs the main checkout's dependencies.
- The entry point confirms that the loaded `peach` comes from the current worktree's `src/`, and then probes the external tools (Node, ffmpeg, Chrome, and so on) that the selected scopes need.

The last line of output is always `Peach test exit: <exit code>`, so you can still read the result when output is truncated or piped. Finish installing dependencies and editing code before you start the final verification; if files change during the run, it exits with `4`.

### Common parameters

On macOS/Linux, the first argument must be the scope (`auto`, `full`, or a scope name), followed by the other arguments, for example `./scripts/test.sh auto --gate`.

| Windows | macOS/Linux | Effect |
| --- | --- | --- |
| `-Scope <scope>` | First argument | `auto` (default), `full`, or a [test scope](#test-scopes-and-auto-test-selection) |
| `-Focus <selector>` | `--focus <selector>`, repeated once per selector | [Focused debugging](#focused-debugging); doesn't issue a record |
| `-Gate` | `--gate` | Pre-push self-check: runs only the fast gate and the frontend build and unit tests in the current scope; doesn't issue a record |
| `-Fresh` | `--fresh` | Actually runs the requested scope without reusing existing results |
| `-Resume` | `--resume` | Resumes a full verification with the same batch as before the interruption; mutually exclusive with `-Fresh` |
| `-RerunFailures` | `--rerun-failures` | After a focused run fails, reruns each failed file once on its own |
| `-Base <commit>` | `--base <commit>` | Baseline that `auto` compares changes against; defaults to `master` |
| `-Jobs <n>` | `--jobs <n>` | Local concurrency; defaults to `auto` (based on core count, at most 4 workers); `1` runs serially |

`-ShardIndex` and `-ShardCount` (`--shard-index`, `--shard-count`) are for CI sharding. Don't use them locally.

### Exit codes

| Exit code | Meaning | What to do |
| --- | --- | --- |
| `0` | Verification is valid and a record was issued (focused debugging and `-Gate` don't issue one) | — |
| `1` | Test failures | Reproduce with `-Focus`, fix, and then run `auto` again |
| `2` | Invalid arguments, or timed out waiting for a lock | Check the arguments; after a lock timeout, start again |
| `3` | Environment preflight failed: dependencies, uv, lock file, frontend dependencies, or external tools are unavailable | Fix the environment with the printed commands, then rerun unchanged |
| `4` | Code or dependencies changed during verification, so there's no complete record for the current state yet | Stop editing and run `auto` again; unaffected results are kept |

If an external tool's path exists but the tool can't start with the current permissions, the entry point exits with a single environment verdict before creating shards, instead of scattering the same permission error across many tests. Run the whole entry point in a PowerShell or shell with normal permissions. If permissions are insufficient, grant them and rerun unchanged; don't split the run into single tests or skip tests. Only tools that the selected scopes use count as failures; other tools that can't start print a one-line notice. When you're sure the run doesn't involve external tools, you can skip this preflight with `PEACH_SKIP_PREFLIGHT=1`.

### What to run when

1. While debugging, run the relevant tests first (`-Focus`). When a test fails, reproduce it with a focused run; don't hand-write per-scope loops that rerun shared tests.
2. After the code is frozen and before you push, run `-Gate` once to catch fast-gate and frontend build and unit-test errors before the full regression.
3. For ordinary changes, the official proof is GitHub Test on the PR by default ([ADR-0178](../adr/0178-one-verification-per-content.md)). If you change the test proof or execution protocol, need local desktop or real-data acceptance, or have no network, get the official record from a local `auto` run. A valid record for the same code, environment, and scope is reused.

## Test scopes and auto test selection

Tests are split into 11 scopes by feature. They're registered in the pure data file `scripts/scope_registry.toml`, which `scripts/test_runner.py` reads. The table below lists what each scope mainly covers; the registry is the authority on the exact file lists.

| Scope | Main coverage |
| --- | --- |
| `checks` | Read-only repository checks: docs and copy, dependency policy, Python lint, complexity and the source assertion ratchet, completeness of the test selection registry |
| `follow` | Follow and subscription updates |
| `catalog` | Collection, [entities](GLOSSARY.md) such as people and studios, downloads, tags, the main web APIs, and page scripts |
| `media` | Playback, transcoding, previews, frame extraction, the task center, and media sources of all kinds |
| `sync` | Sync, mounts, tray, certificates, LAN discovery, and the standalone macOS bundle |
| `metadata` | Source scraping, codes (release IDs), avatars and marks, entity merging, metadata packs |
| `tooling` | Maintenance scripts, CLI, diagnostics and feedback, update and release scripts, configuration |
| `delivery` | Delivery infrastructure such as worktrees, integration, test proof, and machine-wide slots |
| `web` | Frontend build, Vitest, browser tests, and UI scripts |
| `core` | Authentication, configuration, migrations, platform paths, mounts, tray, certificates, and Windows updates |
| `packaging` | Packaging entry points, bundled tools, wheel, Docker entry point, and build scripts |

### How auto selects

`auto` compares the current worktree with `-Base` (defaults to `master`), selects scopes for each changed file, and takes the union across files:

- If the registry has a full-path mapping for the file, it uses that mapping; otherwise it uses the first matching path prefix.
- `tests/test_*.py` selects the scopes it's registered in. A module under `src/peach/` is inferred by "module name ↔ test file name" (`media.py` → `test_media.py` → `media`), plus the scopes of tests that import it directly. For a module with no inferable test, it adds the scopes inferred from the source files that import it directly.
- A change to `scripts/<name>.py` selects `tooling`, and then adds, per file, the tests that use it along the import chain inside `scripts/`. The added tests appear by name in the selection result, for example `tooling, test_agency_reject.py`.
- Markdown selects `checks` by default. Docs that the registry explicitly maps to runtime acceptance follow that mapping.
- Python and TOML changes that only touch comments or formatting, and npm manifest changes that only touch description/keywords, select `checks`. Python docstrings, runtime strings, and type annotations count as real content. Changes to Python build metadata select `packaging`.
- Build and release scripts, `release.yml`, and `upgrade-smoke.yml` select `packaging` and `tooling`. Workflows listed in `tooling_workflows` in the `[ci]` section of `scope_registry.toml` select only `tooling`.
- When `resources/locales/*/server.json` or `cli.json` changes, besides `web` and `tooling`, it also tests the test files that read the changed entries.

For details (changes to the registry itself, the import graph, locale reader detection, and extra tests for the first-run setup page), see [Test selection details in Test runner](TEST_RUNNER.md#test-selection-details).

### When a full run is required

For the following changes, `auto` falls back to a full run on its own, so you don't need to decide:

- Real dependency changes: dependencies in `pyproject.toml`, `uv.lock`, and `package.json` and `package-lock.json` at the root and in `frontend/`.
- Migrations: any file under `migrations/`.
- Shared test infrastructure: `tests/support/`, `conftest.py`, and the test runner, test selection, record, and CI plan scripts themselves.
- Unregistered workflows, execute-permission changes and symlinks on existing files, changes that can't be parsed, files that don't map to any scope, and cases where the Git diff can't be obtained.

When you need a full proof, use `-Scope full` (first argument `full` on macOS/Linux). By default it actually runs every test and doesn't reuse old results. After an interruption, use `-Resume` to resume the same batch.

### Adding test files

Register each new `tests/test_*.py` in a scope in `scripts/scope_registry.toml`. The source paths it reads must also map to that scope. `test_test_planning.py` in `checks` looks up the registry from the paths each test actually reads, so a missing registration fails locally. Ordinary `scripts/` scripts already have the `tooling` prefix mapping, so you don't need an exact mapping when they're in the same scope.

### Static checks that run with the entry point

- **Python lint**: the development dependency Ruff scans all of the repository's own Python files (application, scripts, tests, and packaging entry points) with every official test scope. The rule set is in `[tool.ruff.lint]` in `pyproject.toml`: Pyflakes, the Pylint error rules that Ruff supports, mutable default arguments, jumps in `finally`, useless expressions, loop closures, and invalid escapes. Naming, line count, blank lines, and complexity preferences aren't in this rule set. The generated `downloads_clouddrive_pb2.py` is excluded. Declare publicly re-exported imports with an explicit same-name alias. Write Windows paths as raw strings or with double backslashes.
- **Docs and copy**: seiso stable rules and final-state checks; see [Docs and UI copy](WRITING.md#checks-and-review) for usage. seiso is pinned as a development dependency; running Peach doesn't need it.

## Native media tests for scanning and direct playback

The media scope runs `test_native_media` through the official runner, which tests and builds the locked Cargo workspace. Use stable Rust with edition 2024 support, a working linker and FFmpeg and FFprobe with `fd:` support. The Windows and macOS browser cases require Node, frontend dependencies and Chrome. Windows also requires PowerShell 7. Both use the existing browser harness with temporary files and ledgers.

The rescan comparison checks all nine crops and their dimensions against OCR recordings for the two synthetic pixel ratios. The Windows UI case launches the normal console executable. Only when Windows explicitly reports a missing Simplified Chinese OCR language pack does the test child replay the recorded recognition results while running the same CLI, real media processing and ledger writes. A separate failure case verifies a partial result with a retryable item and a readable published sheet. The product does not ship these recordings.

```powershell
& .\scripts\test.ps1 -Focus test_native_media,test_media_probe,test_processing_control
& .\scripts\test.ps1 -Focus test_native_stream,test_streaming,test_stream_lifecycle
& .\scripts\test.ps1 -Focus test_native_picture,test_previews,test_sample_images,test_avatar_picker,test_fastapi_api
& .\scripts\test.ps1 -Focus test_native_portrait,test_studio_icon_variants,test_entity_redirect,test_fastapi_api
& .\scripts\test.ps1 -Focus test_native_playback,test_segments,test_mkvindex,test_streaming,test_stream_lifecycle,test_transcodes,test_hardware_transcode
& .\scripts\test.ps1 -Focus test_native_captions,test_subtitles,test_subtitle_search,test_subtitle_memory,frontend/e2e/player-subtitles.test.ts
& .\scripts\test.ps1 -Focus test_native_timeline,test_native_indexes,test_timeline_sources,test_timeline_sheets,test_bif,test_web_timeline_thumbnails
& .\scripts\test.ps1 -Focus test_native_resume,test_native_loudness,test_subtitle_memory,test_ledger_revision,frontend/e2e/playback-resume.test.ts
& .\scripts\test.ps1 -Focus test_native_players,test_native_player_files,test_external_playback,test_interaction,frontend/e2e/external-playback.test.ts
& .\scripts\test.ps1 -Focus test_native_catalog,test_rm_web,test_search_suggest,test_media_libraries,test_media_folders,test_web_library_shortcuts
& .\scripts\test.ps1 -Focus test_native_versions,test_related,test_rm_web,test_custom_metadata,test_web_links
& .\scripts\test.ps1 -Focus test_native_entities,test_native_portrait,test_native_picture,test_agency_entity,test_label_maker
& .\scripts\test.ps1 -Focus test_native_lists,test_web_library_shortcuts,frontend/test/react/playlists.test.tsx
& .\scripts\test.ps1 -Focus test_native_stats,test_native_taste,frontend/test/react/taste.test.tsx
& .\scripts\test.ps1 -Focus test_native_folder_save,test_native_folders,test_native_directory,test_native_media
& .\scripts\test.ps1 -Focus test_native_jobs,test_task_runs,test_task_control,test_task_center_integration,test_followups,test_update_tasks,test_downloads_retry
& .\scripts\test.ps1 -Focus test_native_scan,test_scan,test_record_rehome,test_processing_inventory,test_processing_traffic,test_media_probe,test_media_io
& .\scripts\test.ps1 -Focus test_native_personal,test_native_lists,test_web_library_shortcuts,test_interaction
& .\scripts\test.ps1 -Focus test_native_edit,test_native_user_cover,test_native_relations,test_native_tags
& .\scripts\test.ps1 -Focus test_native_cleanup,test_native_maintenance
& .\scripts\test.ps1 -Focus test_native_organize
& .\scripts\test.ps1 -Focus test_native_repair
& .\scripts\test.ps1 -Focus test_native_sidecar
& .\scripts\test.ps1 -Focus test_native_scrape
& .\scripts\test.ps1 -Focus test_native_avatarpick
```

`test_native_stream` builds a debug extension in a separate output directory and compares regular files, virtual MP4 responses, SMB ranges and STRM text against the original implementation. Its concurrency case occupies every streaming thread, cancels an equal number of queued requests and checks open counts and cleanup. The Windows and macOS UI cases log in, load the release extension and verify audio decoding, fullscreen, subtitles, seeking, resume and handle release. In a synced Windows environment run `& .\scripts\build_native_media.ps1 -TargetDirectory target` to build both native components.

On macOS, prepare a temporary data root and synthetic clips as described in [isolated validation](NATIVE_MAC.md). The tests restore a Windows path fixture and access the files through mapped folders. They check the release extension mapped by the loopback server with `lsof`. The browser decodes audio while muted. Check speakers separately. To build the components with license notices and run focused tests, use these commands.

```sh
.venv/bin/python -X utf8 scripts/build_native_media.py --target-directory target
./scripts/test.sh auto --focus test_native_media --focus test_native_stream --focus test_native_playback --focus test_macos_media
```

`test_native_picture` compares source coordinates, orientation, format and all nine preview cells across implementations. Twelve simultaneous requests for one sample check both successful and failed download counts. Source replacement must invalidate old output. The Windows UI case uses a synthetic cover and two photos to verify lightbox navigation and close, crop adjustment, reopening, automatic framing and file release. Originals and the temporary ledger stay in the test directory.

The Windows browser case in `test_native_portrait` visits the performer index and five profiles. The synthetic ledger uses the normal entity and agency membership operations. Separate comparisons cover local approvals, variants, malformed sidecars, regeneration and the dark-image error. Site mark tests use a stub transport with no live sites.

On Windows and macOS, `test_native_playback` starts from search and checks two segments, decoded audio, seeking, fullscreen, subtitle switches and resume over loopback. It compares 4096 browser and track combinations and 320 device configurations. Cases cover cancellation, deep cache paths, Matroska boundaries, MP4 fast start and replacement at the same path. When a local extension exists, the PowerShell entry point refreshes it before loading to avoid locking a stale DLL.

`test_native_captions` compares all two-byte inputs, 4096 generated byte strings, byte-order marks, 1024 generated subtitle files and directory matches. It checks file size limits, linked directories, unavailable mounts and concurrent resume writes. The Windows browser fixture imports UTF-16 ASS, shifts it by 500 ms, then closes and reopens the player using the real memory and track endpoints.

`test_native_indexes` compares timestamps, crops and rejected manifests. `test_native_timeline` covers generated frames, coalescing, cancellation preserving previous sheets, root changes, card hover and scrubbing in the original player.

`test_native_resume` replays progress, subtitles, rotation, rate, heartbeats and notifications in separate ledgers and manifests. The browser resumes at six seconds. `test_native_loudness` compares mono, stereo and silence and checks that cancellation prevents cache publication.

`test_native_players` compares grants, launch arguments and progress sequences including a failed first transaction and retry. `test_native_player_files` covers reveal paths, pipe backpressure and both player responses. The browser uses loopback only and masks the address in screenshots.

`test_native_catalog` compares searches, filters, pages and playback queues on independent ledgers. Another ledger drives the original home page through ascending import order, scrolling, alias search and reload.

`test_native_versions` compares details, queue order, versions, related ranks and reasons on two independent ledgers. The original page switches between a 1080p full movie and its 720p parts and checks decoded width.

`test_native_entities` compares conflicting names, redirects, grouped totals, member scope, child labels and photo pages on independent ledgers. The original UI opens a profile by alias, follows the agency and its member, and displays the tagged work.

`test_native_lists` compares lists, faces, favorites and saved filters across two ledgers. The original page skips a missing file and reopens the selected third item after refresh.

`test_native_stats` publishes a scan mid-read and opens both coverage lists on the original page. `test_native_taste` uses a synthetic browser profile to verify range selection, one refresh, checkpoint recovery and rejection of invalid windows.

`test_native_folder_save` injects failures when publishing configuration, scan requests and reload signals. `test_native_folders` compares root and mount identities. `test_native_directory` exercises 96 listing queries, 480 paths, moves and restoration. The original UI applies one rule while preserving a manual edit. `test_native_media` verifies all three prior identities, the new task, search and playback.

`test_native_jobs` compares 1,024 command sequences on isolated ledgers, an interrupted parent behind 501 children, restart and failed cancellation. The original UI pauses after the first item, restarts and runs only items two and three. Separate races check the activity list and polling response.

`test_native_scan` compares two temporary ledgers across restart, single-file ingest, 1,024 filenames and 512 duration candidate sets. It injects transfer and undo failures. The original page runs a full scan and two incremental scans after rename and return, verifies three jobs and one movie, then searches for its manual title and plays the renamed file.

`test_native_personal` replays 96 seeded operations, including profile boundaries, concurrency, sparse ranks, limits and rollback tests. The original page saves a queue, preference note, two ordered movies and a filter, then reopens and verifies the ledger after restart.

`test_native_edit`, `test_native_user_cover`, `test_native_relations` and `test_native_tags` compare ownership, stale revisions, cover rollback, same-count replacements, redirects, deep label chains, tag snapshots and undo. Isolated original pages save and restore a cover, hand back just the title after a restart and confirm a profile merge. Tests inspect the backup and foreign keys.

`test_native_cleanup` and `test_native_maintenance` cover same-count substitutions, dismissals after confirmation, stale undo, file replacement, failed restoration, offline roots, changed links and cache use. The isolated original page transfers ratings, likes and history, reopens playback after restart and checks foreign keys and the transfer count.

`test_native_organize` compares 1,024 template cases and 20 plans, then exercises changed selections, rename races, duplicate entries, interruptions and reversal. The original page renames a movie, restarts, rolls back and plays it. The test checks its digest, rating, foreign keys, journal and backups.

`test_native_repair` compares movie headers and timing tables and tests replacement and recovery. The original maintenance page repairs a synthetic movie with B frames and checks 300 frames and streaming after restart. With `PEACH_UNTRUNC` pointing at the verified bundled tool the same command also restores a copy with its index removed, checks the retained original and resumes after restart.

`test_native_sidecar` compares 105 encoded descriptions and 128 folder combinations. The original collection page runs with and without a release code and verifies posters, pending titles, manual edits and repeat collection after restart.

`test_native_scrape` compares candidate ordering, redirects, limits, retries and cover decisions, including interrupted gallery writes. The original source and detail pages reuse a synthetic cover and two samples after restart without outbound traffic. Provider responses and site marks are fixtures.

`test_native_avatarpick` compares alias conflicts, candidate groups and crop coordinates in isolated ledgers. It injects provenance write failures, reassignment and interrupted alias batches. With `PEACH_FACE_MODELS` set to the verified bundled models, the original page selects the cover and then the fifth tile of a synthetic video. After restart, check the active and historical images and confirm background refresh preserves the manual selection.

For a source checkout, run `cargo build --release --locked -p peach-media --target-dir target`. Scans pick up the binary under `target/release`. The Windows packaging entry calls `scripts/build_native_media.ps1`, checks the binary and target dependency licenses and puts them under `tools/native`. Focused tests do not produce delivery evidence. See the [migration matrix](NATIVE_MIGRATION.md) for behavior and remaining Python dependencies.

## Standalone entry points

Use PowerShell 7.2 or newer in a Windows worktree. Building requires the Rust toolchain and built frontend assets. Tests use temporary data roots and synthetic video. Browser checks require local Chrome, Node and FFmpeg.

```powershell
& .\scripts\test.ps1 -Focus test_native_retire
& .\scripts\build_native_portable.ps1
```

Extract the ZIP from `build/native-portable` and run `peach-tray.exe`. The default data directory is `%LOCALAPPDATA%\Peach Native\peach-data`. Quit the preview tray before using a separate copy and set `PEACH_DATA_ROOT` to that copy. Check the schema with `peach.exe migrate status`. Use `peach.exe migrate upgrade --yes` to upgrade the copy. To run the service directly, `peach.exe serve --port 0` prints its local address.

Inspect the runtime directory, PATH, process tree and loaded libraries. Verify setup, passwords, revocation, scanning, search, playback, resume, pause and cancellation. Add a second folder from Settings, save and scan, then verify that earlier records remain intact. The preview is unsigned. See the [migration matrix](NATIVE_MIGRATION.md) for installation and production requirements.

## Phase 6 regression tests

Use a temporary data root and synthetic fixtures. The first command covers backups, device revocation, deep links and service restarts on the same port. The second covers task recovery, duplicate CLI runs, tray shutdown and the saved update preference.

```powershell
& .\scripts\test.ps1 -Focus test_native_backup,test_native_auth,test_native_pages,test_native_service
& .\scripts\test.ps1 -Focus test_native_scheduler,test_native_cli,test_native_desktop
```

On macOS, pass one `--focus` per module to `./scripts/test.sh auto`. Follow the [isolation guide](NATIVE_MAC.md) and record platform skips separately. The desktop tests use the original settings page and stand-ins for system operations. Signed installation and production cutover require separate verification.

## Focused debugging

`-Focus` accepts Python modules, classes, methods, or repository-relative paths, and can take an array. When called through `pwsh -File`, it also accepts a single comma-separated argument. On macOS/Linux, pass `--focus` once per selector.

Run one Python test module:

```powershell
& .\scripts\test.ps1 -Focus test_test_evidence
```

Run one browser file, including its desktop and mobile tests:

```powershell
& .\scripts\test.ps1 -Focus frontend/e2e/jav-detail.test.ts
```

```sh
./scripts/test.sh auto --focus frontend/e2e/jav-detail.test.ts
```

Run one or more Vitest files (paths start at `frontend/test/`):

```powershell
& .\scripts\test.ps1 -Focus frontend/test/jav-card-title.test.ts
```

Pre-push self-check:

```powershell
& .\scripts\test.ps1 -Gate
```

Rules:

- Browser tests accept only individual `frontend/e2e/*.test.ts` files, not directories. To run several, list each one in the array. The entry point refuses to run when a selector doesn't exist, a browser path is outside `frontend/e2e`, or focus is combined with shard arguments.
- Don't combine `-Gate` with `-Focus`, `-Fresh`, `-Resume`, or shard arguments.
- Focused debugging and `-Gate` don't issue records and can't serve as delivery proof for `ready` / `integrate`.
- The official entry point rejects leftover `PEACH_TEST_FOCUS`, `PEACH_E2E_FILES`, and `PEACH_VITEST_FILES`, so a partial run can't be signed as a whole scope. The entry point sets these variables itself, only while debugging.
- After a focused run fails, you can add `-RerunFailures` to rerun each failed file once on its own and tell flaky failures from real ones (rules in [Flaky reruns](TEST_RUNNER.md#flaky-reruns)).

## What tests to write

A test should fail when behavior that users can notice goes wrong. Verify each failure mode at the cheapest layer that can actually trigger it:

| What you verify | Where to write it |
| --- | --- |
| Behavior: what request a click sends, how state changes, what value is computed | Vitest (`frontend/test/`) or `tests/test_web_js.py`; on the backend, call the real function or real endpoint |
| Pure HTTP request contracts | `route_client` in `tests/support/web.py`: requests go through the real routes, middleware, and dependencies without starting background services; the caller still prepares a complete temporary ledger |
| Service startup, recovery, and shutdown | Integration tests that use the normal lifespan |
| Design decisions the user has made | The area's `frontend/e2e/design-*.test.ts` (sharing `design-fixture.ts`), reading computed styles with `getComputedStyle` |
| Layout and runtime invariants | `frontend/e2e/smoke.test.ts` |
| CSS cascade, themes, sizes, and styles after interaction | Browser tests that read computed values |

Use source text checks only for general conventions, privacy boundaries, build artifacts, dependencies, and cross-language constant consistency. Don't add standalone checks for component names, variable names, whether a function is called, how many times an endpoint literal appears, or the exact wording of a doc. Don't compare source code piece by piece in Python for business branches that a component test already verifies.

**Source text assertions only go down, never up.** `tests/test_source_assertion_ratchet.py` counts source text assertions per file and blocks new ones. Delete implementation text assertions that behavior or browser tests already cover. Add a test only when there's a real behavior gap, and lower the count baseline at the same time.

How to write tests:

- List the failure modes before writing tests. When behavior changes, first find all related feature and design tests by existing expectations, UI selectors, or call entry points, and update their expectations to match the confirmed behavior. When several scenarios at the same layer check the same constraint, share the assertion, while each scenario still covers its own entry point.
- To fix a bug, first write a test that fails and watch it go red, then fix. After fixing, search elsewhere for the same pattern and fold any similar code into a shared implementation. Changes with no behavior gap (copy, pure styling) don't need regression tests.
- Verify the intermediate state of async requests with a manually released Promise. A fake fetch that returns within the same `act` hides timing problems while a request is still pending.
- Tests that use the application lifespan prepare ledger state explicitly: normal background services use a fully migrated temporary ledger; when verifying a missing ledger or unfinished migration, assert that background services stay stopped. Cover startup, requests, and normal exit with `assertNoLogs("peach", level="ERROR")`; for fault injection, check the expected reason with `assertLogs`. Don't let unexpected background errors pass just because the endpoint returned success, and don't suppress error logs globally.
- Unhandled background thread exceptions count as test errors in both the official entry point and focused debugging, with the original traceback kept. When an assertion fails, background thread tests still release events, request a stop, and wait for the thread to exit before cleaning up the temporary ledger.
- Test databases are generated from real migrations as a template, and each test copies its own temporary database; migration tests run migrations directly. Test ledgers, repository fixtures, and ports are isolated from one another; each test reclaims its own temporary resources.
- Tests of retry logic inject a sleeper and assert the backoff sequence instead of actually waiting.
- `seed_repository` in `tests/support/gitrepo.py` finishes Git auto-maintenance before the command returns, and the repository turns off background maintenance locally, to avoid racing with template copying and temporary directory cleanup. Don't change the machine's Git configuration.
- Starlette TestClient depends on the development dependency `httpx2`; the application's own HTTP client is installed from the runtime manifest.
- Keep business tests such as name mapping: they run when related scopes change, and in full runs. Keep only one copy of tests that are inherited repeatedly.
- Don't write tautological tests: asserting that a constant equals itself, or mocking out the object under test and asserting the mock was called, proves nothing.

## Browser tests

### How they run

- Cover all `*.test.ts` under `frontend/e2e`, including subdirectories. `setup.test.ts` runs against the first-run setup server; the other files run against a configured demo library server.
- Files run concurrently; tests within a file run serially. Concurrency comes from `PEACH_E2E_CONCURRENCY`. If it isn't set, it's a quarter of the logical cores locally (at most 4), and 1 on CI.
- Each file starts its own Node process with a 600-second limit and gets its own complete TAP. A freed lane picks up the next file right away.
- When running concurrently, files are queued longest first by the measured seconds in `scripts/ci-browser-timings.json`; unmeasured files count as 30 seconds. Files that measure animations, density switches, and wait-state replacement (`TIMING_SENSITIVE_SUITES` in `tests/test_web_e2e.py`) run one at a time after all concurrent files finish.
- The browser keeps Playwright's default process model and mute settings. Native browser launch has a 60-second limit, and waiting for the page body has a 15-second limit; process launch and page behavior are accepted separately.
- If one file fails, the other files still run to completion, and at the end the output and log paths of each failed file are summarized. If any file fails or times out, the whole verification fails.
- The console prints pass/fail and duration as each file finishes. Each file's `e2e-<file name>.tap`, the first-run `setup.tap`, and the server access log `serve.log` are saved in `build/agent-verification/browser/`.

### Outbound isolation and network logs

Both test server groups are cut off from the internet: the environment proxy points to a local proxy inside the test process, and Python processes additionally allow only loopback addresses through `sitecustomize`. Any outbound connection that slips through fails on the spot instead of waiting for a timeout. The proxy answers the system's connectivity-check addresses as usual, so the server stays online.

If the server log has an `[e2e-offline]` entry or the proxy receives a request, the whole run fails and lists the targets; the surrounding access log entries point to the endpoint that triggered it. Endpoints that query source sites (such as `/api/jav/detail`) are answered by tests with `page.route` or the stubs in `item-fixture.ts`.

The browser's Chromium network event log is set by `PEACH_E2E_NET_LOG_DIR`, in `HeavilyRedacted` mode, and saved in `build/agent-verification/browser/network/`. A file that passes deletes its own log, so only logs from failed files remain. When troubleshooting network errors such as `ERR_NO_BUFFER_SPACE`, check both the TAP and that browser's network events. Don't infer the machine's resource state from the error text, and don't add allowance retries.

The Windows loopback connection defect ([Chromium 572515601](https://issuetracker.google.com/issues/572515601)) is avoided by `TcpPortRandomizationWin`, which Playwright disables by default. The isolated browser doesn't pass its own `--disable-features`, because the last value of a switch with the same name overrides the whole default string; `browser-launch.test.ts` checks that the default list is kept and contains this item.

### Test data

- Route smoke tests use a temporary demo library. When a test depends on a specific count, order, state, or combination, it installs synthetic data for that scenario before the first navigation. The first-screen shape and entries of new releases on the home page share one fixture; the collection and the trash each paginate by request.
- For pages that need task status stubs, install the responses through the preparation callback of `visit` before the first navigation, and check task status after the corresponding React body appears. Running tasks aren't used as a body wait state.
- Tests wait for the target to appear before checking styles or performing actions. If the target is missing, the test fails; it can't skip the assertion.
- Concurrent files share one server and demo library: write requests triggered by a test may land only on state that other tests don't assert on. Otherwise, intercept them with `page.route`, or move the test into a timing-sensitive serial file.
- Clean up with the fixture's `close()`, or `context.close()` created by `launch()`. The fixture blocks new requests first, then removes page stubs and stops the page.
- When you change the parameters or response shape of a shared browser fixture, search the whole repository for callers first, then run each caller's tests with a focused run. Frontend type checking doesn't include `frontend/e2e`, so only the browser regression verifies these calls.
- When investigating sample changes, check the actual requests and responses against the TAP of the first failure, the server log, or the test history. After confirming data drift, reproduce the relevant file first, fix the scenario data or readiness condition, and then verify by affected scope.

### Prerequisites

Tests that need external prerequisites (Node, ffmpeg, Chrome, and so on) are skipped locally when a prerequisite is missing, and fail on CI (`GITHUB_ACTIONS=true`). The decision is centralized in `missing_prerequisite` in `tests/support/conditions.py`. When a new test is missing a prerequisite, call it instead of writing your own skip.

### Failure evidence and how to write tests

- The failure output for search suggestions, keyboard column resizing, and nested popovers also keeps the input, focus, popovers, wait state, and accessibility tree at the time, with the original exception kept as the cause. When waiting for the page body fails, it keeps the URL, closed state, collected runtime problems, and the accessibility tree. Collecting evidence doesn't extend waits, retry interactions, or ignore runtime errors.
- When a React Aria table first gets focus, it sets up row navigation first. Keyboard column resizing tests first enter a row and confirm the public focus state, then focus the handle, check the real `activeElement`, and press Enter. Don't treat the return of `focus()` as proof that focus is still on the handle, and don't use wait durations or repeated key presses to remove a race.
- If the same file flakes repeatedly, its waiting approach or time limit needs fixing. `python scripts/test_history.py flaky` ranks tests by flaky count, and `--folder` can additionally read downloaded CI history artifacts.

## Regression boundaries for scraping, tasks, and metadata

For fixes that affect an existing ledger, task checkpoints, source snapshots, or derived caches, verify from the normal upgrade entry point with synthetic old state: where applicable, assert that the target items automatically enter repair and produce results, that a repeated start processes only unfinished items, and that manual decisions and unrelated entries are kept. Put these tests in an official test scope so they run with the corresponding PR checks. For which fixes need this kind of verification, see "How fixes reach existing users" in the [Development guide](DEVELOPING.md).

Cover only the real risks of this change, and reuse existing samples and the right test layer. Related fixes can share temporary samples and verification; don't expand each task into a full run separately.

| Scope of change | What to verify |
| --- | --- |
| Code parsing and source matching | From a real failing file name through the canonical code and site queries to the candidate identity. Cover separator, prefix/suffix, and zero-padding variants that really must be equivalent, as well as counterexamples that must not merge; a site's own spelling alone can't prove that the pipeline input is valid. Don't merge multiple works with the same code directly by string equivalence. |
| Pause, cancel, and resume | Check the parent task, work already started, follow-up tasks, the browser, and checkpoints separately against the declared control boundaries; a page or status field showing "paused" alone doesn't prove execution has stopped. |
| Source failures and diagnostics | Distinguish success, normal no-result, and failure; related records can be linked to the task, video or file, source, stage, exception reason, and the applicable build or scraper version, and redaction is verified. Fields unrelated to the fault aren't forced to be filled. |
| Manual metadata and source refresh | Verify field protection according to [Manual metadata and identity boundaries](IDENTITY.md), and the separate semantics of clearing, restoring the source, changing ownership, and identity merging. |

Native directory watching tests verify ingestion with real file events, and batch probing is verified separately, so throughput changes caused by local load aren't mistaken for lost events.

Test conclusions state the actual environment, coverage, skipped items, and "not obtained" items; the number of tests doesn't replace acceptance of the original scenario.

### Source recording and replay

`tests/fixtures/source-replay/<source>/<code>.json` is a recording of real site responses. `tests/test_metadata_replay.py` uses `ReplayTransport` in [`sources/replay.py`](../../src/peach/sources/replay.py) to rerun the same `query` offline, and the outcome must match the day of recording: on success the whole payload matches key by key; on failure the detail level and wording match.

Replay rules:

- During replay, socket connections and DNS resolution always raise errors. A request that isn't in the recording, and a recorded request that is never asked, both fail.
- Requests match by "method + normalized URL + request body SHA-256"; request headers aren't compared.
- Responses store only the status, final URL, and `content-type`. Images store only dimensions and a hash, and replay generates a gray image of the same size; videos store only the byte count.
- The payload in a recording is the parser's output on that day, reviewed by a person; the test additionally checks the shape of the code, title, date, actresses, studio, and cover URL.
- If you change how pages are fetched or what the parser returns, check the differences and then re-record.

Recording rules:

- Record online only with `scripts/record_source_fixtures.py source:code`; on CI the script refuses to run. Existing recordings are re-recorded only with `--update`.
- The script copies the proxy settings, connection settings, and production cooldown records into a temporary root before making requests, so sites in cooldown still aren't contacted. It doesn't write to the ledger or to the production cooldown.
- Cookies aren't sent by default. Use `--with-credentials` only for sites where the work page can't be reached without signing in; cookie values, CSRF tokens, and account identifiers are replaced with fixed fake values.
- After removing blocks unrelated to parsing, such as scripts and styles, the redaction and slimming steps are each replayed once; if the outcome changes, that step isn't adopted.
- Connection failures, cooldowns, rate limiting, verification pages, bans, and region restrictions aren't written to recording files; they're recorded as "not obtained".
- Pick codes from public works on the site, not from your personal collection.

## What CI runs

GitHub's `Test` workflow (`.github/workflows/test.yml`) runs on PRs, pushes to `master`, and manual triggers. Its jobs are:

| Job | What it does |
| --- | --- |
| `workflow-lint` | Checks the syntax, expressions, dependencies, and scripts of all workflows with a pinned actionlint |
| `plan` | `scripts/ci_plan.py` generates the matrix from the changes, exports the content and verification plan, and uploads `test-proof-<attempt number>` |
| `web-bundle` | On Ubuntu, runs frontend type checking, copy checks, lint (requiring no diagnostics and more than zero scanned files), Vitest, and the build, checks that `web/dist` matches the source, and runs the frontend npm high-severity audit |
| `web-vendor` | Checks the pinned frontend dependencies at the root against `web/vendor`, and runs the npm high-severity audit |
| `frontend-ready` | Aggregates the selected frontend checks; on failure, the later full regression doesn't start |
| `python` | Runs the Python regression through the official entry point on macOS and Windows; sharded when needed |
| `web-e2e` | Browser regression, spread across 6 Windows runners |
| `wheel-build`, `wheel-smoke` | Builds the wheel and runs one minimal out-of-tree install smoke test each on Windows and macOS |
| `verified` | Checks required jobs against the plan; missing, failed, cancelled, or skipped required jobs all count as failures |

How broad the coverage is depends on the commit type:

| Scenario | Verification |
| --- | --- |
| PR | Python 3.14; both macOS and Windows verify by affected scope, and frontend, vendor, wheel, and browser jobs are selected by the changes |
| Push to `master` | If the merge commit's content tree already passed on the PR, that proof is reused and only the plan and summary jobs remain; otherwise, it verifies by affected scope relative to the most recent successful mainline Test that is an ancestor of the current commit |
| Real dependencies, migrations, shared test infrastructure, unknown affected surfaces, or no verified baseline | Full Python 3.14 on both platforms, plus all frontend, browser, and wheel jobs |
| Manual trigger | Full matrix |

Some differences from local runs:

- **Docs-only changes**: the `python` job still runs `checks` on both platforms, but doesn't install frontend dependencies or FFmpeg, and doesn't configure Chrome. When mixed with runtime changes or unknown inputs, the full tooling is kept.
- **Python sharding**: for a full run, or when `auto` selects 150 or more test files, Windows splits into 4 shards and macOS into 2, each on its own runner; smaller `auto` runs use a single shard on both. The Python job hands frontend tooling tests to `web-bundle` and the two browser container tests to `web-e2e` (list in the `[ci]` section of `scope_registry.toml`); other tests in the same module run as usual.
- **Browser jobs**: selected by changes to the UI, Web API, authentication, and browser tests; ordinary backend unit tests don't trigger them. Each shard has its own server, demo library, and logs, and runs its assigned files through the official entry point's `-Focus` and `-RerunFailures`. Translations and glossaries that belong only to a language synced back from translation (languages other than the source and English under `resources/locales/` and `scripts/locales/`) don't trigger browser jobs, because the frontend statically bundles only the source language and English.
- **Management workflows**: changes only to workflows listed in `tooling_workflows` in the `[ci]` section of `scope_registry.toml` (board, Docker, star chart, and so on) select `tooling` and the workflow check; other workflow changes are handled as a full run.
- **Prerequisites**: rows in the `python` matrix other than `checks` also install Node, and Windows rows additionally install ffmpeg and Chrome, because tests missing prerequisites fail on CI.
- **Logs**: Python shards upload the complete test output, and browser shards upload TAP, server logs, and redacted network logs, all kept for 14 days. Tests that passed only on a flaky rerun are marked as warnings in the job summary.
- **npm audit**: fails directly on any high vulnerability not checked against a patch, or any critical one; transient network errors are retried at most three times, and unknown responses aren't treated as passing.
- **Cancellation and retention**: when a PR is updated, outdated runs for the same PR are cancelled; `master` Test results are kept per commit.

For release and artifact workflows such as `Release`, `Windows in-place upgrade check`, and `Docker`, see [Releasing](../maintain/RELEASING.md). Mirrors pushed to GitGud carry `ci.skip`, and GitGud doesn't run tests ([ADR-0183](../adr/0183-github-only-release-pipeline.md)).

## Environment and lock files

uv reproduces Python dependencies exactly from `uv.lock`. An isolated worktree uses its own `.venv`, which the official entry point syncs automatically. To prepare it manually:

Install all development and test dependencies:

```text
uv sync --locked --all-extras
```

Frontend dependencies:

```text
npm --prefix frontend ci
```

Select only build dependencies for a build environment:

```text
uv sync --locked --extra build
```

When you add a direct dependency, update the manifest and lock file together, and pin the exact version:

```text
uv add "package==version"
```

Rules:

- Commit `pyproject.toml` and `uv.lock` together. CI uses `--locked` to reject an outdated lock file.
- Use `uv pip install` only for temporary environments or installing artifacts, not for maintaining project dependencies.
- Dependabot proposes dependency updates; for taking over an upgrade PR locally, see [Releasing](../maintain/RELEASING.md).
- Container images used in CI live in a local Docker action (such as `.github/actions/actionlint/Dockerfile`): Dependabot doesn't update `uses: docker://…` references in workflows, so their versions would stay where they are.
- Frontend install scripts are registered one by one in `allowScripts` in `frontend/package.json`; `frontend/.npmrc` (`strict-allow-scripts`) refuses to install unregistered ones. `@sentry/cli` uses the platform binary package from the lock file, and the optional native build of `fsevents` is also disabled. After upgrading, check the actual install, build, and CLI availability; don't allow scripts in bulk.
- The version number comes from `src/peach/__init__.py` and is part of uv's cache key ([uv dynamic metadata](https://docs.astral.sh/uv/concepts/cache/#dynamic-metadata)); after the source version changes, syncing again refreshes the install metadata.
- `tests/test_dependency_policy.py` checks exact dependency pinning, ownership declarations for external imports, and Dependabot coverage.

## More

- [Test runner](TEST_RUNNER.md): fast gate, sharding, resuming and test records, environment identity, machine-wide slots, delivery preflight, trusted CI proof, and test result history.
- [Releasing](../maintain/RELEASING.md): dependency upgrade batches, release checks, artifact smoke tests, and in-place upgrade acceptance.
