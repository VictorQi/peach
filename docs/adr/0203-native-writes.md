<!-- translated-from: docs/zh-CN/adr/0203-native-writes.md sha256:21fde2b458ad -->

# ADR-0203 Keep configuration publication and job writes with the existing owners

**English** · [简体中文](../zh-CN/adr/0203-native-writes.md)

- Accepted on 2026-12-29

## Problem

A scan, manual edit or file move can change ownership or job state between preview and commit.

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
