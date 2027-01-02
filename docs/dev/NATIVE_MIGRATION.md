<!-- translated-from: docs/zh-CN/dev/NATIVE_MIGRATION.md sha256:9f03b1ae3f4f -->

# Peach Native migration matrix

**English** · [简体中文](../zh-CN/dev/NATIVE_MIGRATION.md)

[Assessment](RUST_BACKEND_ASSESSMENT.md) · [UI call sites](REACT_PYTHON_ROUTES.md) · [Endpoint ownership](NATIVE_ROUTES.tsv) · [Local media boundary](../adr/0198-native-media-worker.md)

**Phase 6 on `master`.** All seven paths passed verification through the original pages or commands. [Changes from backup through desktop](https://github.com/VictorQi/peach/compare/9a9a7bd13...c4845f591) include the implementation, tests and fallback boundaries. Python still hosts ASGI, manages transactions and timers, and controls desktop processes. The Rust extension still uses PyO3.

Phase 7 is validating the standalone entry points. In the Windows preview, `peach-tray.exe` starts the adjacent `peach.exe`. Setup, sign-in, incremental folder scans, search, direct playback and resume use a separate data directory. The existing release keeps its current launcher. See [Standalone entry points](TESTING.md#standalone-entry-points).

To replay a library, freeze a consistent copy of its ledger, storage identities and required caches. Verify upgrades, history, links, pagination, search and playback before adding a folder to that same copy. Scan just the added folder, compare the original records and check the results after a rescan. Keep previous hosts' job records without executing those jobs. Keep verification evidence and personal data out of Git.

## Rust replacement and distribution criteria

**Peach still requires both Python and Rust. A standalone Rust release is not ready.** Verify each target platform and architecture separately. React assets and declared native dependencies such as FFmpeg can stay. Development and tests may use Python. Installing and running Peach must be independent of Python.

| Conclusion | Required verification |
| --- | --- |
| Production Python replaced (`retire`) | Exercise every migration row and endpoint without Python, including dynamic routes, jobs, maintenance commands and error recovery. Rust starts the service, CLI and desktop app. No production path calls or falls back to Python. Inspect build dependencies, unpacked artifacts, process trees and loaded libraries for embedded interpreters, Python runtimes, PyO3 bridges and Python subprocesses. All must be absent from production. |
| Ready for distribution (`setup`) | After `retire`, build a candidate from the same commit using the lockfiles. Verify signatures, dependency licenses and checksums. Install on a clean system without Python, source code or developer tools. Exercise setup, login, scan, search, playback, task cancellation and recovery after restart, backup and restore, CLI commands and desktop exit. With a synthetic library from the previous version, verify in-place upgrade, interrupted upgrade recovery, data retention on uninstall and rollback. Compare the ledger, paths and user settings. |
| Released (`accept`) | With separate authorization, verify in production and publish the same tested artifact. Record the version, artifact checksum and rollback results. |

Record the commit, OS and architecture, build commands, artifact inventory, runtime evidence, test results and reasons for skips per platform. Any failed, skipped or undocumented applicable check leaves that criterion open. Results apply only to the tested platform.

## Migration status

Each row represents an independently verifiable user path. The module identifies the local Beads issue `native-<module>`. Prerequisites give the verification order. A path moves through pending analysis, behavior characterized, tests established, Rust implemented, contract verified, original UI verified, Python implementation removed and delivered. A transitional change can merge earlier. Delivery requires retiring all production Python callers for that path and recording verification and integration.

The inventory uses `52bc6a576` as its baseline. Deduplicating by method and path gives 340 entries with identified React call sites under `react`. Another 246 candidates under `supplement` cover pages, HEAD, browser integrations, redirects, development endpoints, static resources and dispatch templates. The inventory includes 168 entries registered by `web_router`, alongside FastAPI decorators, explicit registrations and static mounts. Each wildcard counts once. Conditional reachability, dynamic callbacks and URLs returned to other clients still need separate runtime checks. Counts only help find omissions.

| Phase | Module | User path | Baseline / additional | Requires | Current state |
| --- | --- | --- | --- | --- | --- |
| 0–1 | `media` | Scan the fourth folder and publish a nine-frame preview | — | — | Original UI verified |
| 2 | `read` | Seek and close direct playback | 1 / 3 | media | Original UI verified |
| 2 | `picture` | View artwork, photos and thumbnails | 13 / 7 | read | Original UI verified |
| 2 | `portrait` | Load people and organization images | 6 / 12 | picture | Original UI verified |
| 2 | `hls` | Plan playback, transcode and cancel sessions | 4 / 0 | read | Original UI verified |
| 2 | `captions` | Switch audio and subtitle tracks | 7 / 3 | hls | Original UI verified |
| 2 | `timeline` | Preview the timeline and hover cards | 1 / 4 | picture, hls | Original UI verified |
| 2 | `resume` | Restore playback, volume and watch history | 7 / 0 | captions, timeline | Original UI verified |
| 2 | `players` | Launch an external player and locate the file | 4 / 3 | read, resume | Original UI verified |
| 3 | `catalog` | Browse and search within a library | 9 / 1 | players | Original UI verified |
| 3 | `detail` | Inspect editions, parts and related titles | 7 / 0 | catalog | Original UI verified |
| 3 | `index` | Browse people, tags and organization membership | 2 / 2 | detail | Original UI verified |
| 3 | `lists` | Read favorites, queues and playlists | 2 / 0 | catalog | Original UI verified |
| 3 | `stats` | Review statistics and taste | 7 / 1 | index, lists | Original UI verified |
| 4 | `folders` | Save folders, mounts and library identities | 15 / 0 | stats | Original UI verified |
| 4 | `jobs` | Control and recover background jobs | 10 / 0 | folders | Original UI verified |
| 4 | `scan` | Scan incrementally and reconnect moved files | 5 / 0 | jobs | Original UI verified |
| 4 | `personal` | Edit playlists, queue and search preferences | 5 / 0 | jobs, lists | Original UI verified |
| 4 | `edit` | Protect manual edits, tags and cover crops | 18 / 2 | scan | Original UI verified |
| 4 | `cleanup` | Review duplicates and restore discarded files | 18 / 4 | edit, personal | Original UI verified |
| 4 | `organize` | Preview, apply and roll back file organization | 5 / 0 | cleanup | Original UI verified |
| 4 | `repair` | Repair a damaged media file | 2 / 0 | organize | Original UI verified |
| 5 | `sidecar` | Read local NFO files and sidecar artwork | — | repair | Original UI verified |
| 5 | `scrape` | Fetch metadata and official artwork in source order | 24 / 0 | sidecar | Original UI verified |
| 5 | `avatarpick` | Review and choose portraits and aliases | 5 / 0 | scrape | Original UI verified |
| 5 | `review` | Review evidence, relationships and historical repairs | 16 / 2 | avatarpick | Original UI verified |
| 5 | `jav` | Browse remote titles and track wanted items | 12 / 4 | scrape | Original UI verified |
| 5 | `follow` | Follow creators and play subscription media | 24 / 10 | review | Original UI verified |
| 5 | `feeds` | Refresh feeds and scheduled discoveries | 11 / 0 | follow | Original UI verified |
| 5 | `download` | Submit downloads and finish post-processing | 19 / 2 | jav, feeds | Original UI verified |
| 5 | `browser` | Identify titles from the browser bridge | 4 / 14 | download | Original UI verified |
| 5 | `ai` | Run configured assistant tasks | 23 / 0 | review | Original UI verified |
| 5 | `diag` | Inspect failures and export redacted diagnostics | 13 / 1 | browser, ai | Original UI verified |
| 6 | `backup` | Upgrade, back up and restore the existing ledger | 3 / 0 | diag | Original UI verified |
| 6 | `auth` | Complete setup and enforce library access | 16 / 3 | backup | Original UI verified |
| 6 | `pages` | Serve the existing pages and assets | 0 / 161 | auth | Original UI verified |
| 6 | `service` | Start the service, check readiness and save network settings | 11 / 5 | pages | Original UI verified |
| 6 | `scheduler` | Resume scheduled jobs and file discovery | — | service | Original UI verified |
| 6 | `cli` | Preserve CLI and maintenance commands | — | scheduler | Original UI verified |
| 6 | `desktop` | Start, update and quit from the Windows tray | 11 / 2 | cli | Original UI verified |
| 7 | `retire` | Remove Python from the runtime and build output | — | desktop | Core local workflows verified through the standalone entry points. Other endpoints and failure paths are in progress. |
| 7 | `setup` | Sign, install, upgrade and roll back on Windows | — | retire | Pending analysis |
| 7 | `accept` | Approve and verify production rollout | — | setup | Pending analysis |

## Adding the fourth folder

The existing settings page sends `POST /api/configuration`. After a revision check the service saves root identities and requests a scan. The tray consumes the request once and runs `process configured`. The task center displays progress and controls the same `task_run`. Rust calls FFprobe and FFmpeg for eligible local files. The existing writer checks asset identity and publishes the validated image. The home page finds the film through `GET /api/items`. The original detail player opens `GET /stream`.

`tests/test_native_media.py` uses independent synthetic inputs to check display size, duration, frame rate, codec, audio, nine sample times and pixels. Separate cases cover invalid files, missing tools, pause, cancellation, timeout, repeat saves, stale results and MP4 recovery. The Windows browser test saves from the original settings page. The harness restarts an isolated server, invokes the tray's first-scan entry, pauses the scan, resumes it from the task center, then searches and plays. Installed tray behavior, real libraries, remote acquisition and system upgrades remain unverified.

The macOS test adds an empty fourth folder in the original settings page and preserves the first three roots and their library IDs. The tray consumes one scan request for the configured folders. Rust probes a synthetic video from a preloaded Windows ledger and generates its contact sheet. During a pause, search, zoom and scroll position survive opening and closing the progress panel. After a server restart, the task center resumes the same run. Search and playback work after completion. The Mac test blocks new asset rows and path changes at runtime. The Windows case covers registering a new file in the fourth folder.

Rust currently executes local probes and contact sheets for selected operations. Python owns configuration, access, jobs, classifications, MP4 journals, ledger writes and image publication. Other ingestion paths, remote media, source checkouts without the worker and legacy repairs still call Python.

## Seek, close and resume

The original player requests a playback plan and `GET /stream`. External tickets are checked by the existing route. The locator supplies the current library root and file identity. The [Rust reader](../adr/0199-native-direct-playback.md) serves direct and virtual MP4 ranges from one read-only handle. The HTTP layer retains HEAD, conditional requests, session cancellation and disconnect handling. Rust also parses SMB ranges and STRM text. Python retains network connections and external request policy.

`tests/test_native_stream.py` compares headers and bodies for separate files, stale validators, unsatisfiable ranges and multipart responses. Negative cases cover replacement, directory escapes, late cancellation and queued opens. The Windows and macOS cases play synthetic video and audio with two subtitle tracks, enter fullscreen, seek, close and reopen. Each checks that the server loads the release extension and releases the media handle. Python still owns resume records, subtitle discovery, transcoding, virtual header generation and the paths for unstable file identities and source installations without a build.

The Mac app ships `peach-media` and `lib_peach_native.dylib` under `Contents/Frameworks/tools/native` and target-specific notices under `Contents/Resources/tools/native`. The bundle check uses synthetic media to verify probing, a nine-frame contact sheet and exact range bytes. A relocated app must load its own extension during authenticated playback after restart. Restore the previous app as a unit to roll back. The ledger schema is unchanged.

## Photos, covers and samples

From the existing card, open the details, adjust the crop, save, reopen and restore automatic framing. From the photo tab, open the lightbox, switch originals and return with Esc. Both cover sizes, the photo wall and samples use [Rust image processing](../adr/0200-native-picture-cache.md). Posters keep the sheet’s cell positions. The original routes serve `/cover`, `/photo`, `/photo-thumb`, `/thumb`, `/poster`, `/sample-image` and `/sample-thumb` in the current session and media scope.

`test_native_picture`, `test_fastapi_api` and `test_avatar_picker` compare dimensions, orientation, alpha, all nine preview cells, framing, concurrent replacement and conditional requests. Concurrent first views share one sample download. A restart can rebuild from a local original. Python still selects roots, authorizes reads, records signatures, publishes files, downloads and verifies samples, computes automatic framing, writes sidecars and handles network resources and other formats.

## Entity portraits

The performer index requests the 640 variant. Performer, creator, series, agency and studio profiles use the original files and existing brand rules. The list and profile share the entity ID and version. Rust chooses local and packaged marks, reads directory versions, inspects candidates and crops representative avatars from preview sheets. See the [image processing decision](../adr/0200-native-picture-cache.md).

`test_native_portrait` and `test_fastapi_api` cover the original UI, five kinds of full and thumbnail images, logo variants, broken type sidecars, library isolation, site marks, old-ID redirects and duplicate generation. Python retains ledger relations, redirects, providers and review, external fetch and refresh, avatar selection and writes, static compression and compatibility for installations without native components.

## Playback plans, conversion and cancellation

Open an MPEG-4 Part 2 movie from the existing search results. The player requests two HLS segments following the [playback decision](../adr/0201-native-playback.md). The page decodes audio, seeks to second 6, enters and leaves fullscreen, switches between English and Simplified Chinese and resumes the saved position. Reusing the closed session returns 410. The source handle and conversion processes are released.

`test_native_playback`, `test_segments` and `test_stream_lifecycle` cover slice and whole-file byte equality, unavailable hardware, cache isolation, slow reads, cancellation and re-entry. Rust owns encoder parameters, processing choices, timestamps, playlists and local media children. Python retains HTTP, device probes, file location and indexing, session and cache publication, remote sources and unbuilt source installations. The temporary ledger and synthetic media do not verify speakers or every GPU.

## Player subtitles

The original player selects a Simplified Chinese sidecar and imports UTF-16 ASS with a comma in the text. Shift it by 500 ms, close and reopen. The player restores the imported track, the actual cue start and the position at second 6. The test also checks the private manifest and exact WebVTT bytes. Container and conversion rules continue to choose the audio stream. There is no separate audio selector in the original player.

`test_native_captions` covers [compatibility](../adr/0201-native-playback.md), input limits, unknown encodings, bitmap subtitles, linked directories and exact-name priority. Rust handles scoped local enumeration and reads, matching, decoding, conversion and preferred Chinese tracks. Python retains authorization, listing caches, shared terms, catalog-code fallback, ledger registration, search, SMB, memory files and unbuilt source installations.

## Timeline and hover previews

Leaving the original card hides the muted preview even when a frame arrives late. Scrubbing shows the expected pictures at two different points. Rust reads local WebVTT, BIF, static DASH, HLS image playlists and Jellyfin tiles, and generates preview pages at the original timestamps. Python retains authorization, source selection, scheduling, cache publication and the unbuilt fallback.

## Resume and viewing history

The original player enables loudness compensation and records one start. After seeking to six seconds and closing, the notification center offers the same position. Rust merges per-video settings, records starts and heartbeats in the active transaction, selects recent videos within the original limits and measures loudness and true peak for single tracks. Python retains authorization, transactions, file locks, manifest publication, card assembly and idle scheduling.

## External playback and file location

The original detail page offers a network playback address. Its playlist, HEAD and partial read identify the same movie. Rust handles the expiring grant, launch arguments, mpv and VLC responses, progress and data-root resolution. Python retains authorization, discovery, desktop activation, process launch, IPC transport, ledger transactions and the source fallback. Loopback and simulated desktop boundaries leave installed players and file managers for device verification.

## Home, search and directories

[Catalog reads](../adr/0202-native-catalog.md) keep the original React application and ledger. Rust owns page order, content filters, completion queries, facets, history reads, folder counts and saved queue filters. Python retains SQLite connections, revision caching, configuration identities, vocabulary, entity resolution, card assembly, recommendation providers and the source fallback. The original page handled 131 records and an alias search. Predecessor batches and remote delivery are still pending.

## Parts, editions and related works

Rust groups versions using file names, duration and resolution, preserves evidenced part order and clusters duplicate copies. Details, recommendation candidates, upgrade goals and link totals use the same connection. Ranking accounts for shared identities and penalizes near duplicates. Rust checks saved source identifiers. Python retains the release vocabulary, title ownership, field validation, card projection, localization, SQLite connections and custom score callbacks. Reverting requires no migration.

## Names, members and galleries

Rust reads identities, redirects, rosters, releases, profiles, galleries and tags. Live IDs take priority, ambiguous aliases remain unresolved, and both agency views omit missing members. Shared photos count once. Invalid suggestion IDs leave valid results intact. Python retains connections, revision caches, classification and name dictionaries, redaction, subscriptions and localization. No schema change is required to revert.

## Playlists, favorites and resume

Rust reads playlists and members within the current profile snapshot and ranks faces by frequency and first appearance. If a bookmark points to a missing file or a different list, cards and details choose the first playable item without writing back. Cards without thumbnails keep the existing placeholder. Favorites coalesce by current identity and ignore invalid IDs. Python retains settings, online tag policy, image availability, card projection and writes. No schema change is required to revert.

## Statistics and taste windows

Inventory, coverage lists, watch totals and recent rows each use one consistent ledger snapshot per request. Disk probes run outside it. Rust counts visible files, deduplicates playback and volumes, and builds time windows, rankings and signal totals. Window validation precedes source discovery. The original task center alone manages refresh jobs and checkpoints. Python retains SQLite connections, browser parsing and identity resolution, local time, text, caches and presentation. Reverting requires no schema change.

## Save a fourth folder, assign a purpose and restore files

When a fourth root is saved, Rust matches existing identities using explicit bindings, legacy identifiers, locations and mounts. Reconnection keeps the prior library. Python still handles platform spelling, credentials and configuration files. The save lock protects the final revision check. The writer backs up the old settings and publishes the reload signal after the configuration and scan request are visible. A publication error restores both. Scan request consumption uses the same lock. A crash between separate file replacements still needs recovery testing.

Directory enumeration stays in the existing interruptible mount worker. Rust handles natural order, range and choice filters, facets and focus before paging. The most specific applicable rule wins. Protected fields and manually removed performers contribute to conflicts. Preview and save compute the same version. Moves prepare all ledger changes ahead of time and check the recycle receipt against the original rows. The original transaction checks both paths again after the move, including an initially unindexed source. A concurrent change triggers a reverse move with a distinct failure response if compensation fails. Python retains the filesystem operations, SQLite commits and rule link and withdrawal writes. Revert this batch and rebuild the extension to roll back. The schema is unchanged.

## Pause, exit and resume from the task center

The task center and scanner keep their run IDs and ledger. Rust handles control intent, pause acknowledgement, restart decisions, retry delays, idle windows, followup deduplication and limits. It issues guarded inserts, claims, suspends, resumes, progress and settlement through the existing transaction. Only a conflict on the active mutex index counts as duplicate work. Progress requires a running row. Suspension retains committed checkpoints. A failed pending cancellation can settle on a repeated request. Startup walks all batches by ID. The task page and poll each read task state in one snapshot.

Python still owns command files, threads and processes, OS probes, domain callbacks, notifications and database connections. The table and atomic file formats stay compatible. Stop admission and let current transactions finish before rolling back this batch and rebuilding the matching extension and host.

## Scanning and returning movies

The original full and incremental scan commands use one background job. Rust `peach-scan` orders directories and cursors, classifies sidecars, groups ambiguous paths, restores missing rows, relocates unambiguous file identities, pairs durations and transfers personal references. Only confirmed insertions enter pending work. Manual trash stays untouched. Each transfer and undo uses a savepoint on the original connection. Undo restores pending work and failed receipts leave no partial edits.

Python retains the mount subprocess, identity observations, platform path normalization, batch commits, subtitle pairing, code and creator matching, snapshot serialization and progress. Only one implementation runs per transaction. Stop work and revert this batch to roll back. No table changes.

## Playlist and personal edits

The original detail, list and queue controls persist watch-later, likes and notes, creation, additions, removal, renaming, order, resume and deletion. Rust `peach-personal` reads scoped members in the existing write transaction, enforces the total limit after deduplication, and compacts ranks through vacant positions without replacing addition times. Favorites, saved filters and shared search history keep their original scopes.

The transitional Python host owns login, command types, local profile selection, online tag lookup, URL validation, settings serialization and commit. A request runs one implementation. Drain writes before reverting. No schema changes.

## Manual edits, covers and profile merges

`peach-edit` handles ownership, revision checks, manual cast and tag decisions, roster and batch marks, relationship transfers and redirects on the original SQLite connection. Tag paging, duplicate selection and assignment conflicts use the existing vocabulary. React returns the reviewed selection on confirmation. Changed relationships return 409. Legacy direct calls without a preview token remain compatible. A merge savepoint protects earlier work in the same transaction on late failure. `peach-picture` decodes and crops supported manual covers. Originals, portrait and attribution publish or roll back together. Python still handles HTTP, SQLite connections and backups, existing Unicode and source vocabulary, subscription and preference hooks, file locking and publication, other image formats, validation and atomic storage of source settings. Remote lookups remain in the collection phase.

## Cleanup, recycle bin and cache retention

`peach-cleanup` performs conditional recycle, missing item and link updates on the existing ledger connection. It compares duplicates, selects candidate matches for orphan records, interprets link checks and orders cache eviction under the retention policy. React confirms the filtered selection. The writer rechecks dismissals, disposal and undo inside its transaction. Old requests retain count validation. Purges verify scanned identity and staged files and attempt each restoration on failure. Python still owns jobs, backups, file and mount operations, upstream probes, record transfers and compatibility fallback. Tests use disposable files and loopback data. Remote deletion was not exercised.

## File organization and rollback

`peach-organize` parses optional template groups, assigns names in ledger order and classifies moves, renames, collisions and skips. It writes through the original connection only while the path and active status match. Execution compares the reviewed plan, and undo names the confirmed journal. Forward and reverse operations save intent and file identity. Recovery commits only on matching evidence and leaves a changed file for inspection. Older requests without a preview token keep the original confirmation flow. Python still binds paths, applies Unicode rules, reads fields, writes CSV and backups, owns jobs and journals and operates mount workers and cloud receipts. Tests use temporary roots and simulated cloud providers.

## Media timing and index repair

`peach-repair` reads and rebuilds bounded MP4 metadata, validates frame order, corrects presentation and edit timing, and moves 32-bit and 64-bit chunk offsets. For missing indexes Rust selects references, checks durations and decode results and updates the existing ledger under path, active-status and media guards. Staging uses exclusive creation. Replacement checks both files, retains the original alongside the movie and restores it on ledger failure. On Windows a replacement can inherit the previous name’s creation time. That case still requires matching file ID, size and modification time. Python retains the mount worker, tool launches, jobs, scratch directories, file exchange, SQLite connection and legacy sidecar compatibility. Only synthetic movies were changed.

## Local movie metadata and artwork

`peach-sidecar` selects exact, single matching, shared multipart or single-movie descriptions and excludes numbered stills. Input is limited to 1 MiB. The reader rejects DTD and entity declarations, honors the original encoding, repairs only bare ampersands and retains the exact evidence bytes. `peach-picture` validates and converts artwork while preserving user covers. Code assignment checks the active movie, path, location and prior code. Cover publication checks the source identity before and after reading. The host retains directory and mount I/O, release aliases, scheduling, atomic file publication, SQLite connections and review. A title without a confirmed release code stays in review.

## Providers, verified covers and sample images

`peach-scrape` filters the configured provider chain, groups collection stages and preserves field-specific evidence priority, display order and stable ties. Rust handles request budgets, cooldowns, redirect header filtering, retry selection, cover comparisons and the 24-hour reuse decision. A single SQL statement fills an empty gallery as a group inside the caller’s transaction. Truncated images are rejected and deferred requests remain retryable. Only credential presence flags enter the public status projection. Python retains transport, provider parsers, credential storage, scheduling, studio recognition and cache management. The native image module verifies the downloaded bytes.

### File names and split products

The original metadata action keeps the Windows path and filename of a synthetic release with a site watermark. It selects the correct product even when a different volume ranks first. `peach-scrape` parses complete standard codes, checks leading zeroes and AVBase work and product IDs, generates DMM queries, deduplicates results, extracts numeric FC2 IDs and checks standard content IDs. Alternate queries share the same budget. Repeated collection and restart reuse evidence for the same product.

Python retains custom rules, special identifiers, ledger normalization, source routing, requests, page decoding, evidence files and transactions. Verification used a loopback site and isolated synthetic data. Restoring the previous host and extension requires no ledger changes. See [site product IDs](SCRAPING_INTERNALS.md#file-names-release-codes-and-site-product-ids).

## Portrait selection and alias review

`peach-avatarpick` handles candidate grouping and order, name deduplication, face selection, crop geometry, model status, manual choice priority and alias decisions. It checks video ownership and inserts an alias batch on the existing connection. Withdrawn, reassigned and stale artwork is rejected. The original UI and ledger are unchanged. Python still handles providers, glyph normalization, model inference, cache management, file locking and transaction boundaries. An exception during publication restores files changed by that attempt. Power loss remains untested.

## Evidence and decision history

On the original review page, defer a creator suggestion, restart, restore it and approve it. The ledger retains one previous decision and both tag projections. `peach-review` deduplicates candidates in source order, checks evidence freshness and classifies each queue once for both counts and cards. Rust checks the video scope, records decisions, genre mappings and field revisions, archives prior decisions and reverts verified writes in the existing transaction. Reverts recheck the decision, field value and owner. Empty scopes, stale revisions and concurrent restores leave no partial writes.

`test_native_review` compares access, responses and independent ledgers for five `/api/review` endpoints, including interrupted writes, repeated approvals, manual edits and restart. Python retains HTTP, authorization, CSV reading, provider and entity rules, image installation, backups, transaction boundaries and the path for builds without the extension. Restoring the previous build requires no schema migration.

## Local name suggestions and sharing previews

Submit a suggested translation from the original profile editor, preview it in settings and cancel. The suggestion remains local and sharing stays off. `peach-review` reads the profile and public references, keeps local identifiers out of the preview and omits the entire cast of a title when an edition contains a personal display name. Rust checks preview expiry, schema, size limits, scope changes, weekly attempts and late receipts. Disabling invalidates outstanding previews. Revoked or superseded permissions cannot authorize a later attempt.

`test_native_sharing` compares authentication, local access, origin checks, suggestion files, previews, concurrent choices and restart across seven endpoints. The tests use synthetic data with no external delivery. The host retains public data validation, file locking, atomic writes, compression, scheduling and transport. Source installations without the extension also reject mistyped versions and outdated previews.

## Resource reconciliation and personal history

The original resource page scans, cancels, then confirms with a sustained press. It removes only the confirmed empty directory and shows the receipt after reload. Ratings, likes and play counts from a missing item can be attached to a selected video and persist after restart. Tests use an isolated mount and a synthetic Windows ledger. [ADR 0087](../adr/0087-vanished-files-keep-personal-records.md) governs active and trashed items.

`peach-cleanup` compares directory listings, distinguishes missing from unreadable entries, checks all profiles, summarizes the selection and validates progress. The write transaction rechecks the current path, source, state, revision and personal history. Replacing a local root invalidates the previous confirmation. Reads have bounded concurrency and the status response omits internal checkpoints. Python retains path translation, file operations, jobs, access control, transactions and cache removal. Restoring the previous build rolls back the implementation. Recovering permanently removed records still requires a backup.

## Repair scope and receipts

The existing settings page supports retry, start, pause, resume and reload. The native reader checks the review file identity on open and reads it in chunks. Tests compare the downloaded bytes with and without gzip. Contract tests cover all 18 endpoints across repairs, reconciliation, sharing and review. The four user paths run against synthetic ledgers through the original UI.

`peach-review` checks task ownership and file versions, schedules retries, selects the scope and projects both task and page status. The ledger receipt and the reset of failed items commit together. Cancelled items remain cancelled. Each code change rechecks the current file name, code and ownership. Only actual changes count towards the receipt and follow-up work. Python retains metadata parsing, custom rules, file locks, backups, execution and receipt publication. Restore the previous build to roll back the implementation. Recover changed data from the pre-repair backup.

## Want list, search state and undo

Enter `PCHX-701-CD1.mp4` and then `pchx701` in the original list. One entry remains after reload. Ambiguous titles, paths, control characters and inputs longer than 512 characters are rejected. Registration shares the catalog file name rules. Existing videos block duplicates. Cover images and vanished videos do not. Registering a discovery or followed item keeps its original identity and clears the corresponding ignore flag.

`peach-catalog` registers, filters, removes and restores items on the existing ledger connection. It derives phases and search counts from the local calendar. Unreleased and acquired items skip resource lookup. Late results are checked against the original entry. For removal and reset, the page sends the identities of up to 1,000 selected items alongside the IDs. A stale item aborts the batch. Older clients can still submit IDs alone. Undo returns `previous` unchanged, including a list revision on its first row. Only the ten most recent receipts can be used, in reverse order. Altered, expired or replayed receipts fail. Restarting or restoring the ledger invalidates earlier receipts.

`tests/test_native_wants.py` covers 80 consecutive changes, concurrent undo, rollback, reused IDs and late results. The original page reads, writes and checks resources using synthetic metadata and a local cache. Authenticated desktop and mobile contexts cover retries for a single source, filtering and reload. Python retains requests, transactions, receipt history, special file names, covers, source access and scheduling. Restore the previous application and web bundle to roll back without a schema change.

## New releases and metadata retrieval

Open New releases, filter the list by studio and clear the filter. Reading the list or progress does not start work. The page requests metadata for unread titles in the current selection separately, in batches of up to 100 distinct codes. JavDB may receive the regular code, a verified short alias or the numeric FC2 identifier. Details still have to match the original release. DMM and r18.dev share the remaining request, byte and time budgets. Both the publisher code and product identifier are checked.

`peach-catalog` classifies compilations and excerpts, recognizes full-width durations, selects the latest visible record for a ledger key and computes ordering, filters, facets and retrieval state. Tag blocks retain their original scope. Upcoming titles keep the existing official placeholder policy. The list reuses each title's projection. Cancellation stops further requests. In-flight results cannot overwrite newer records and stopping a finished job leaves its final state intact. Cache reads skip conflicting codes. A failed write preserves the last file and in-memory records.

`tests/test_native_releases.py` compares two isolated data sets and covers 2,048 duration and cast cases, shared fallback budgets, cancellation and restart. The authenticated page uses a loopback fixture to check three search terms, three detail responses, reload and studio filtering. Python retains identity rules, range parsing, tag policy, source transport, cache files and job threads. Restore the prior application to roll back. Ledger and cache formats are unchanged.

## External discovery and library exploration

Open discovery, order by preference, switch to source score and explore the library. A metadata refresh follows the displayed selection. Explicit cursors advance by stable record ID. Local history and preferences remain private. Changes committed to the SQLite write-ahead log invalidate cached results. Repeated visits to the same titles on the same day do not increase their weight.

`peach-catalog` reuses the related queue's rare-tag weights and diversity ranking. Discovery retains the original preference weights and limits its candidate pool to 4,000 items. Field sorting keeps missing values last. Catalog IDs and names without an ID remain distinct, with stable ordering for tied weights. Only the final cards need localized explanations.

`tests/test_native_discovery.py` compares rankings, shared tags, explanations, ties, batch selection, repeated visits and cache refresh. The original page uses a prebuilt synthetic ledger and a loopback source. Python retains evidence loading, name normalization, localization, cache management and job scheduling. Restoring the prior application requires no record or configuration conversion.

## Online catalog and product details

Switch to the online catalog list, filter the current page by `MXDLP-0343` and clear the filter. The returned product ID must match the requested ID. When a different product arrives, the list keeps its original title and link but discards the unrelated code, tags and duration. A subscription checks each product only once per pass, even across overlapping pages.

`peach-scrape` checks catalog filters, page bounds, product identifiers and performer selection. It queries unique performer matches on the existing connection. See [source matching](SCRAPING_INTERNALS.md) for site rules. `tests/test_native_catalog_page.py` covers 2,048 synthetic IDs, overlapping pages, suffixes, transport failures and large casts. The authenticated original page uses loopback responses and synthetic images. Python retains transport, cooldowns, date conversion, special codes and display projection. Roll back by restoring the prior application without changing any records.

## Sample image ownership

The library detail page displays the same samples in the same order after restart. `peach-scrape` checks the product behind DMM, r18.dev and MGS images before deduplicating originals. Missing samples may be requested from the next source. Existing galleries retain their batch ownership. See [sample images](SCRAPING_INTERNALS.md#sample-images).

`tests/test_native_sample_identity.py` covers identifiers, short serial numbers, suffixes, conflicting directories, fallback order and previously saved galleries. `tests/test_native_scrape.py` checks two different image sizes, thumbnails and restart in the original UI. Python retains transport, snapshot reads, special codes, file caching and write transactions. Restoring the previous application requires no schema changes. The existing batch operation can revert new samples. Historic galleries are not rewritten.

## Online work details and reviews

The original page looks up the full catalog number locally, searches using the provider's spelling and verifies both the returned number and the provider's work ID. A search for `LUXU-891` can identify `259LUXU-891`. Reviews and retries use the confirmed ID. Conflicts prevent reuse of old previews and reviews. Transient failures can reuse comments for the same identity.

`peach-catalog` validates input and preview evidence, selects the latest matching row and want state, and projects headings and paginated reviews. For reviews without IDs, the body, author, timestamp, score and occurrence on the page form a stable key. `tests/test_native_work_detail.py` compares two temporary ledgers, loopback responses and authenticated original pages across stale entries, pagination and reloads. Python retains requests, provider ID resolution, official alternatives, portraits, tags, caches and read connections. Restore the previous frontend, service and extension together to roll back without a migration.

## Remote stills and preview playback

In the original detail page, select a still, open a synthetic 12-second trailer, play, pause, seek to about 7.2 seconds and close it. GET and HEAD agree on object sizes. Images use complete validators, while preview ranges match the source bytes. A stable reference with a new source URL cannot reuse the previous video.

`peach-catalog` checks image formats, source references, preview types and playlists. Full files and individual ranges use the Rust reader on cache hits. Each saved range starts at its own first byte and retains the original content range. `tests/test_native_work_media.py` compares two isolated data sets, byte ranges, reloads, invalid manifests, damaged source records and 512 version combinations. Python retains authorization, provider requests, streaming capture, playlist rewriting and cache publication. The earlier URL keys and directory layout remain readable. Restore the previous service and extension to roll back without a schema change.

## Local metadata and online samples

In a local-only library the original collection page reads NFO files and local artwork. Two runs preserve a manual title and each produces one matching completed task card. These items do not schedule remote sample collection. Local detail and edit views can still use cached images.

`test_native_sample_scope` covers mixed libraries, duplicate codes, saved checkpoints, revocation, late responses and cached originals. `test_native_sidecar` checks task IDs, source traffic and the ledger through the original UI. Rust handles library steps and sample writes. Python retains root selection and transactions. See [sample images](SCRAPING_INTERNALS.md). Rolling back needs no migration. Keep earlier builds offline until their access policy has been checked.

## Work resources and editions

Open the original resource list to review provider, indexer and comment results. Reject titles that identify different releases together and links whose display name contradicts the title. Subtitle and resolution markers do not change release identity. The explicit choice of bonus edition remains effective. Browser reloads only reuse entries checked under the current rules.

`peach-catalog` extracts product tokens and ranks candidates by the existing preferences and quality rules. Python retains the catalog equivalence checks, provider requests, result merging, hash format validation, cooldowns and caches. The original page showed two verified candidates from four loopback providers. Details and the want list share these checks and create no downloads during search. See `test_native_resources`. Restore the previous UI, service and extension to roll back without changing the schema.

## Browsing and marking followed posts

The original feed uses `GET /api/follow` for the list, groups, counts and individual posts. Rust reads the current ledger and orders equal publication times by ID. Duration, score and seeded order retain the existing rules. Cached groups need no extra sort. The list, detail and bulk controls send the prior state and an identity derived from the provider, source and external post ID to `POST /api/follow/status`. Rust checks the full batch before writing by destination state. Any mismatch leaves that batch unchanged.

`test_native_follow_history` compares two isolated ledgers across page boundaries, repeated marks, late undo, post replacement, concurrent writes and rollback. Python retains request handling, grouping, filters, transactions, want list updates and compatibility without the extension. Roll back the service, extension and UI together.

## Opening images and playing followed videos

Followed posts retain the original attachment indices. Rust builds cache identities from the source, external ID, version and attachment data, and separates visible and hidden media using the saved keys. The detail page checks the revision before hiding or restoring an attachment. A stale action returns 409. The image feed fills missing dimensions only for the current revision. An unreadable visibility list stays intact and its post stays hidden without blocking other posts.

The existing player and feed use `/follow-stream`, `/follow-image`, `/follow-cover` and `/follow-qualities`. For complete cached videos, Rust uses verified file handles for playback and extracts the first non-black frame. The original UI calls `/api/follow/media/hide`, `/api/follow/image-dims`, `/api/follow/play` and `/api/follow/activity` to update visibility, dimensions, play counts and progress. Manually ignored posts stay ignored.

`test_native_post_media` covers reordering, restart, image and cover reads, seeking, progress, stale updates and closing the player. Python retains source access checks, remote requests, uncached frame extraction, transactions and publication. Roll back the service, extension and UI together. Existing cache cleanup rules remain in effect.

## Finding followed authors and editing online tags

The artist and tag pages use `GET /api/follow/authors` and `GET /api/follow/tags`. The add form uses `GET /api/follow/suggest` for known spellings. Python collects visible rows and confirmed identities. Rust indexes one ledger revision for repeated searches and pagination. The spelling from each source remains searchable. Ambiguous alias groups stay separate from individual confirmed owners. Internal search terms are omitted from the response.

The `/follow-avatar` GET and HEAD routes retain the existing cache keys. Ambiguous identities are rejected. Each URL is fetched once during selection and an invalid image allows the next size to be tried. The original detail page sends the post identity to `POST /api/follow/tag`. Stale edits return 409. Rust applies tag additions, hiding and restoration. Python commits user settings in the existing transaction without modifying source metadata.

`test_native_follow_index` compares two isolated ledgers for full-width spellings, renames, ambiguous identities, disabled sources, index refresh, avatar caching and tag changes. Python retains HTTP handling, permissions, entity and alias resolution, network access, image decoding, storage and compatibility. Roll back the service, extension and UI together.

## Confirming a creator and maintaining aliases across sources

The original subscriptions page uses `POST /api/follow/author-alias`. Adding an alias through another alias preserves the group's chosen name. Rust looks up all owners of names and aliases in one query and leaves multiple matches unresolved. The creator page sends the displayed group revision with `POST /api/follow/creator`. Changes to membership or source identities invalidate old confirmations with 409. Automatic creation rechecks the group in the write transaction before binding any source.

`test_native_follow_bindings` compares ambiguous ownership, repeated submissions, source replacement and batch creation. The original UI confirms two sources together. Python retains name normalization, evidence gathering, entity and channel link writes, transactions and compatibility. Roll back the service, extension and UI together. Manual confirmations persist. Automatic writes retain the existing batch rollback.

## Finding and managing followed sources

GET and HEAD requests to `/follow-manage` preserve the original query on the redirect to subscriptions. The UI posts to `/api/follow/resolve` and reads progress and current registration state with GET. Rust keeps the first occurrence of each provider and its canonical source identifier. Identifiers from different sites remain distinct. Only a user selection calls `POST /api/follow/source`. Repeated registration preserves existing metadata and disabled state.

Enable, pause and remove actions on the original page carry the source identity and prior state. Stale actions return 409. Removing a source first detaches each wanted snapshot while retaining its title and link. Reused row IDs cannot claim old snapshots. `test_native_follow_source` covers recovery, cancellation, cross-site identity, repeated submissions, both foreign key settings, rollback and hold-to-confirm. Python retains provider parsing, remote access, tasks, transactions and access checks. Roll back the service, extension and UI together. Restore confirmed removals from backup.

## Edit source settings on the subscriptions page

`GET /api/follow/credentials` and `POST /api/follow/credential` share one field declaration. Rust receives field names, sharing rules and counts. It identifies effective local fields, shared fallback fields, missing fields and which fields to keep or update. Partial edits leave other fields in place. Changing accounts requires both fields. When the shared copy belongs to another account, a partial edit only updates this device. If a newer shared copy is detected after the local operation, Peach keeps it and displays a notice.

The page submits the file revision with each operation. Stale edits and removals return 409. Only an explicit empty object clears settings. Invalid or blank fields cannot clear them. `test_native_follow_fields` uses dummy values to check edits, cancellation, hold to confirm, concurrent submissions and separate storage locations. Python still handles access control, file operations, account comparison and login tasks. Restore the previous service, extension and page together to roll back. Cleared settings must be entered again.

## Close the player while probing a file

Closing an item or leaving an immersive player cell aborts pending plan requests for that session. The original player still calls `POST /api/stream-cancel` to release media processes. Other sessions continue playing. `GET /api/stream-plan` returns 410 for cancellation during a probe and 503 for unavailable transcoding. A new session can probe the same source and play it again.

`test_native_playback` waits for the original player to register a real probe in an isolated service, closes the player and checks cleanup and reopening. `test_fastapi_api` covers cancellation during each probe stage. Rust still executes local media jobs. Python owns registration, cancellation and HTTP status codes. The UI and service can be rolled back together without changes to media, ledger or job formats.

## Check followed sources and adjust the schedule

`GET` and `POST /api/follow/check` show progress and check selected or due sources. `GET` and `POST /api/follow/schedule` read and update the switch and interval. `POST /api/follow/schedule/run` starts a check. Rust compares sources against the same instant, validates the interval and computes retry delays. Changing the interval preserves the switch. A failed save leaves the old settings in effect.

An explicit selection must be valid. The database returns only the selected sources. Replacing the interval or toggling the scheduler invalidates callbacks queued by the previous timer. Recovery intersects the original plan with the current request. Each write checks the source and its state again, so late results cannot reach a disabled, removed or replaced source. `test_native_follow_cycle` covers manual checks in the original UI, due times, cancellation, restart and failed writes. Python retains task control, site requests, transactions, timers and file writes. Restore the previous service, extension and page together to roll back. Existing task records and saved switches remain in place.

## Save a work from a followed post

The original feed and detail view send the displayed post identity to `POST /api/follow/save`. Rust checks the selected posts, source switches and existing assets in one query before attaching the selected assets. Saving again reuses the asset and preserves its path and manual edits. A stale selection rejects the batch. Saving, post status and want list changes share one transaction. A linked post without hidden attachments requires only an identity and link lookup. Older requests without post identity still check the source and asset, but cannot detect row number reuse by themselves.

`test_native_follow_save` checks repeated requests, row reuse, rollback and restart using a temporary ledger. On macOS, the original page uses prebuilt fixtures with writes to the asset table blocked. New online asset paths still require Windows validation. Python handles permissions, new registrations, transactions and caches. Restoring the previous service, extension and UI keeps confirmed saves.

## Refresh subscriptions and adjust the interval

`GET` and `POST /api/feeds/check` show progress or start a check. `GET` and `POST /api/feeds/schedule` read or update the schedule. `POST /api/feeds/schedule/run` checks due sources now. A manual selection can include a paused subscription. Only new works in that selection get follow-up jobs. Scheduled checks can still retry older discoveries. Recovery intersects the original plan with the current request. Each write checks ownership and status again.

Rust uses html5gum to read JavDB cards individually. The JavDB identifier field and DMM `makerContentId` are complete product identifiers. Meaningful trailing letters, publisher prefixes and date separators stay distinct. Empty fields and volume numbers cannot borrow a number from the title. After each DMM page, the service checks only the content IDs on that page and rechecks the subscription before requesting the product numbers for unseen IDs. For an existing video without a ledger code, subscriptions and the want list use the filename to establish ownership without rewriting the path or code. Conflicting numbers for one source key remain eligible for a corrected response. All new works are recorded, with up to 20 handed to follow-up collection per poll.

`test_native_feeds` uses synthetic pages to check duplicates, repeated polls, incomplete cards, cancellation and restart. Python still handles requests, provider rules, transactions and follow-up collection. Restoring the previous service, UI and extension preserves recorded discoveries.

## Find and manage performer subscriptions

The follow management page uses `GET /api/feeds/suggest` and `GET /api/feeds/lookup` to show matching JavDB and DMM pages. `GET /api/feeds` lists registered sources and `POST /api/feeds/source` updates the selection. The site and its identifier together identify each page. Equal digits on different sites have independent owners. Repeated cards count once. Ambiguous names require manual selection. A portrait can carry across sites only when both pages link to the same performer.

Rust looks up performers, aliases and page ownership in batches on the original connection. Adding a page preserves existing manual evidence. Pausing or removing it checks the displayed page and switch state again. Stale confirmations return 409. Removing a subscription keeps the source evidence. `test_native_subscriptions` covers search, selection, cancelled confirmation, pausing and restart using isolated data and the original UI. Python handles access control, provider requests, user confirmation and transactions. Restoring the previous UI, service and extension preserves confirmed subscriptions.

## View and mark new releases on a performer page

`GET /api/feeds/discoveries` filters out owned videos and applies the visibility, tag and cover rules before pagination. The default page has 24 items and the maximum is 100. Rust resolves names in batches, preferring an exact canonical name and then a unique alias. Equal dates use descending discovery ID to break ties.

The original page sends want, read and ignore actions to `POST /api/feeds/discovery`. The service checks each displayed identity and applies the selection in the same SQLite write transaction. A batch adds only newly selected works. Undo applies only to the additions the service confirmed. Rejected writes leave cards usable. Manual data and asset paths are preserved.

`test_native_feed_new` covers single and bulk actions, undo, duplicates and stale selections on the original page. Python retains access control, transactions, preferences and presentation. The existing scheduler manages follow-up collection. Restoring the previous service, UI and extension preserves the saved state. All 11 subscription routes have been exercised in the original UI.

## Configure indexers and look up a release

Settings use `GET` and `POST /api/configuration/indexers` to read and update the local configuration. The form sends the revision it displayed. An old revision cannot replace later changes. Changing the address clears the draft key. A stored API key is reused only for the same address and local identifier. The Rust configuration check receives only identifiers, name lengths and edit flags.

`GET /api/resources/search` sends digits for FC2 while preserving the complete product identifier in the list and results. Queries retain product letters, publisher prefixes, short serials and date separators. Rust combines duplicate sources by resource identity and keeps the first description and highest seeder count. It sorts by preference, resolution, availability and size. An invalid count does not hide other results. Filtering and reordering leave cached results unchanged.

`test_native_indexers` uses synthetic Torznab responses to check saved preferences, restart, search terms and candidates without submitting a download. Python handles access, settings persistence, network requests, XML parsing and remaining identity rules. Restoring the previous UI, service and extension preserves saved settings.

## Submit a download and manage it on the tasks page

`GET /api/downloads` counts and reads tasks and their linked titles in one read transaction. Rust handles paging, literal search and reconciliation filters. Explicit product identifiers keep their letters. For filenames, `ADN-516C.mp4` shows `ADN-516`, `IBW-483z.mp4` shows `IBW-483Z` and `259LUXU-1475A.mp4` retains its publisher prefix and final letter. Conflicting codes leave the filename unresolved. Existing library records are unchanged.

`POST /api/downloads`, `/api/downloads/cancel` and `/api/downloads/postprocess` continue to use the same task row. The original task page identifies the submission from its history. The service rejects old actions after a resubmission in the same second or after restoring the ledger during its lifetime. Rust selects how to handle duplicate requests, cancellation and post-processing retries. Read-only instances cannot schedule retries. Local tracking can still stop when remote cancellation is unavailable.

`test_native_downloads` checks concurrency, reloads, stale actions and retries with a simulated channel. Older clients without a submission identifier retain the existing behavior. Python handles permissions, transactions, channel interactions, scheduling and file operations. Reverting the UI, service and extension preserves existing tasks and their history.

## Save download channels and directory mappings

Settings check and save cloud and local channels separately. Rust validates the wait period, edition preferences and destination path. Cloud paths use forward slashes and client paths retain their drive letter where applicable. Invalid fields in existing settings are reported separately. A new invalid setting is rejected before contacting the channel.

The nine actions under `/api/configuration/downloads` cover legacy and cloud saves, saved and draft checks, client discovery, folder creation, both qBittorrent checks and local client actions. Each card checks the displayed directories, preferences and local connection file revision. Old saves and folder requests are rejected even if a connection update kept the same address. It releases the settings lock during network lookups and preserves changes to unrelated cards.

`test_native_download_channels` uses simulated clients and folders. Python manages permissions, settings persistence, discovery and network access. Older clients without a revision retain their previous behavior. Restoring the previous service, extension and UI keeps the existing settings.

## Verify the download and schedule post-processing

The task page keeps the existing download APIs. A qBittorrent response must identify the requested hash exactly once. Rust checks completion, progress, remaining bytes and any reported size. Moving, checking and incomplete downloads stay pending. Paths must be under the configured destination and explicit product identifiers must match the requested work.

Rust ranks videos using existing codes, filename evidence, promotional markers, duration, frame size and file size. A larger video cannot displace a matching one if its code conflicts. A retry retains a moved main video and leaves unrelated files in its former directory alone. The write transaction checks the current task, asset and manual code. After cancellation, editing or ledger restoration, a stale run cannot bind an asset, schedule a retry or overwrite the final state. A failed job can still resume. Python handles channel requests, directory mapping, some title matching, transactions and post-processing dispatch.

`test_native_download_landing` exercises two simulated reports from the original tasks page. Only the matching task links to the existing sample and reaches post-processing. No transfer or asset path change is required. Restoring the previous service and extension preserves existing records.

## Wait, cancel and sign out of a download account

The download settings page retains five actions under `/api/configuration/downloads/pikpak`. Users can confirm a form, sign out, open a window, read its status or cancel it. Read-only devices cannot submit changes. A waiting window opens only once and can be cancelled after reloading. New pages send a request identifier so an older action cannot cancel a later interaction. A late form response cannot persist changes or wake a job after sign-out or shutdown.

Rust chooses whether to start, reuse, reject or cancel an operation from its action and lifecycle flags. The original page clears completed inputs. Python manages permission checks, user confirmation, provider calls, local storage and shutdown. Older clients that omit a request identifier remain compatible.

`test_native_download_account` uses an in-memory form and simulated window. Together with indexer, download, configuration and post-processing tests, it covers all 21 download endpoints from the original UI or its loopback requests. Verification used no live accounts, provider login, media transfer or asset path edits. Returning to the previous service, extension and UI retains existing settings. It does not restore cleared entries.

## Identify and submit titles from a browser

Connect the current browser in download settings. Cancelling confirmation leaves the connection unchanged. The userscript identifies a title on a registered site and looks up its local status. Repeated clicks queue it once. Priority changes and acknowledgments take effect after the file is saved. Both the channel and the retry timer must be ready. Disconnecting during a channel check prevents a subsequent search.

Rust validates page addresses and query fields, selects pairing steps from local verification results, and handles queue retention, ordering, deadlines, empty search outcomes and acknowledgments. Python keeps access checks, credentials, site and catalog rules, file publication, network calls and ledger transactions. Performer and title pages accept only their own query fields.

`test_native_browser` and `test_downloads_jav_browser` cover settings, the script, identification, people, subscriptions, wants, queue operations, post-processing, updates and error reports. The original settings page uses the bundled script and isolated storage to cancel, pair, reload, identify and disconnect. No live site or downloader is needed. The previous service and extension can read the same queue and receipts. Disconnected browsers need to pair again.

## Configure the assistant, ask a question and review suggestions

Choose a connection in Settings, verify it and save it. The assistant can then search the library or run a saved task. With the model off, local keyword searches still work and requests with attachments are rejected. Removing the connection, revoking sharing, editing the active task or leaving the page discards late replies and stops further model calls. Reconnecting the same model does not revive old tasks. Routine authorization refreshes preserve active requests. Data already sent cannot be recalled.

Rust checks access, selects a connection, validates attachment type and text size in bytes, and filters model output into search criteria. It also checks translations, verbatim evidence and the entire tag selection. Suggestions belong to one library. Approval checks the asset revision and the source material again before writing. Python handles identity, credentials, image and video processing, model requests, usage records, signing and transactions on the original ledger.

`test_native_ai` compares the 23 routes on two temporary libraries and covers denied access, stale sources, timeouts and disconnects. The original Settings and assistant pages use a local stand-in to verify setup, search, saved tasks and removal. No data goes to a real model or account. To roll back, restore the service and extension together and regenerate pending suggestions. Existing settings and saved translations remain usable.

## Inspect failures and export diagnostics

Settings shows startup records, service health and library issues. Ignoring or restoring issues affects only the selected group. Diagnostic reports and fetch logs run in the background. You can cancel a paused export. Only the current completed export is available for download. Its link expires one hour after completion or sooner if you start another export or restart the service. Desktop deployments restrict downloads to the host. Docker also accepts direct connections from signed-in clients on private networks and rejects forwarded requests.

Rust determines severity, startup record retention and library issue groups. It checks client reports, export transitions, feedback destinations and selected public images, and saves item feedback in the existing ledger transaction. Python handles authentication, origin checks, sampling, log redaction, files, compression, scheduling and delivery. Manual feedback requires an explicit submission. A destination change or uncertain delivery stops further sends. Automatic reporting keeps its existing settings.

`test_native_diag` compares 14 endpoints on two temporary ledgers. The original Diagnostics page uses synthetic logs to cancel an export, start another and download a ZIP. Tests open the archive and check status codes and redactions. No feedback went to external services. To roll back, restore the service and extension together and export again. Saved item feedback and ignored issues remain available.

## Back up the ledger and restore task history

On the original Settings page, cancelling a restore leaves the same backup available. After confirmation, Peach checks the ledger, applies pending migrations and verifies foreign keys in a temporary copy. When the current ledger is readable, Peach saves it and carries its task history and revision counters into that copy. Only a verified copy reaches the live ledger. After an interruption, Peach checks the live ledger, staging and the saved copy in order. If none is usable, the marker stays in place and automatic migration and ledger-dependent background tasks stop.

Rust checks migration versions, checksums, backup names and retention, selects the recovery step and restores task history through the existing SQLite connection. Python handles permissions, the writer role, jobs, files, SQLite backups and migration execution. `test_native_backup` compares all three endpoints on separate temporary ledgers and verifies cancellation, confirmation and both jobs on the original Settings page. Migration files and storage formats stay unchanged. Settle any interrupted restore and retain the saved copy before rolling back the service and extension together.

## First setup and device revocation

Setup checks the request origin and configuration state. Sharing requires an explicit choice for the current scope. Older formats apply only to saved choices. Settings shows active sessions with this device first. An invalid device selection leaves other logins intact. Only an explicit choice to revoke other devices signs them all out.

Rust selects setup and login modes, session lifetimes, session actions, device order, revocation targets, sharing consent versions and tutorial progress. Python handles origin checks, credentials, signatures, certificates and file I/O. The single-user access model is unchanged. `test_native_auth` compares setup and session endpoints on isolated configurations and uses two browser contexts on the original pages to verify only the selected device loses access. Roll back the service and extension together and keep the local configuration and revocation records.

## Deep links and page assets

The old configuration link opens library settings and refresh keeps the same page. Signed-out users follow the original login redirect and the login page loads its public entry assets. Fixed names use version checks. Hashed app chunks are cached privately. Explicitly declining gzip takes precedence over the wildcard and the outer compression middleware.

Rust assembles the main page and entity context and selects redirect targets, editor access, bundle names, encodings and cache rules. Python retains authentication, route registration, entity reads, file delivery and the compression cache. The same service mounts vendor files. `test_native_pages` replays 161 entries against two temporary apps and checks redirects and reloads in the original browser UI. Restore the service and extension together with their matching assets to roll back.

## Starting the service and saving network settings

The original service uses one listening socket and releases the port after assembly failures, startup failures and normal shutdown. Readiness checks avoid the ledger during migration. First setup remains available in containers. Settings can save a separate connection choice for website search. Invalid choices leave the previous configuration in place.

Rust binds IPv4 endpoints and hands the socket to the existing server. It evaluates readiness, migration access, read-only dispatch, sidebar ordering and connection modes. Python keeps dual-stack and hostname support, ASGI, TLS, authentication, proxy addresses, credentials and transactions. `test_native_service` compares requests on temporary ledgers, checks port contention and startup failures, and verifies saved settings on the original page after restarting on the same loopback port. Roll back the service and extension together. Network settings and profile preferences remain usable.

## Resuming timers and discovering files

Timers resume from their saved deadlines. An overdue check runs once. Cancelled or finished tasks stay stopped. A notification received during a file check remains pending until the file settles and is registered once.

Rust chooses recovery actions, next deadlines, due items and probe outcomes. Python owns timers, queue locks, file watchers and task transactions. `test_native_scheduler` exercises shutdown, concurrent checks and restarts through the original timer, recovery and discovery callers. Existing settings and task records retain their formats. Roll back the service and extension together.

## Processing a library from the command line

The desktop executable recognizes help and maintenance commands from the existing registry. An explicit directory takes precedence when scanning. If the ledger is uninitialized, `process configured` returns 4 without creating an empty ledger. A second process targeting the same ledger reports a conflict. Cancellation returns 130 and records a cancelled task without queuing follow-up work.

Rust selects the entry point, scan scope, processing mode, progress display and exit status. Python parses arguments, holds the process lock and calls the existing transactions. `test_native_cli` compares command output and exit codes on two temporary ledgers and checks duplicate launches and cancellation. Roll back the command entry point and extension together. Existing settings and task records remain valid.

## Starting and quitting the Windows tray

After setup, the tray can retry a failed service start. Quitting stops only services started by the tray. Late health checks cannot restart them. Login and desktop shortcuts keep their own launch options. Disabling automatic checks persists when settings reopen. A check already in progress cannot start a download after shutdown begins.

Rust selects the action for each service, retry interval, shortcut options and update policy. Python owns the tray, child processes, login item and update files. `test_native_desktop` uses temporary settings with the original page and test doubles for process and update operations to verify retries, shutdown and external services. Roll back the desktop executable and extension together. Upgrades and removal of installed builds still require installation testing.
