<!-- translated-from: docs/zh-CN/adr/0194-inline-folder-import.md sha256:651b184c6c41 -->

# ADR-0194: Inline folder import and live media roots

**English** · [简体中文](../zh-CN/adr/0194-inline-folder-import.md)

- Status: Accepted
- Date: 2026-11-05

## Decision

An empty library offers immediate folder import. Desktop users can choose a system folder and cancel without changing settings. Headless servers accept a server path. Show failures and retry at the import location, keep existing content browsable, and allow users to clear empty filters.

New libraries default to local metadata and previews. Import into an existing library preserves its identity and processing settings. Reuse validation, stable identities, backups, and atomic configuration writes. Refresh allowed media roots, source probes, and local monitoring while the service and existing tasks continue.

Scope each scan to the chosen storage root. Use `FollowupRunner`, task center, checkpoints, and the shared processing lock. Queueing and actual progress have distinct states. Keep partial failures and successfully read content visible. Removing a configured root never expands the task to another source.

The incremental scheduler waits while the shared lock is busy. The current scan settles its own batch. Canceling a root scan or scoped parent task withdraws its pending revisions and keeps completed content and cancellation records. Later file revisions may still run. Restart resumes unexpired checkpoints.

A new install starts with folder choice, local material, and local-device access. Users can defer adding media, open advanced settings, or reconnect existing data. The normal distribution handoff opens the library in the same window once ready. An existing instance applies a new folder in place.

## Scope and verification

Use existing authentication, same-origin write controls, and local administration for writable instances. Remote viewers cannot manage local paths and headless hosts cannot show a desktop chooser. Import leaves access settings, credentials, replication, and user history in their respective controls.

Use a temporary ledger to verify stable identities, source scope, repeated clicks, cancellation, and restart. Test desktop and mobile import, playback, and dialogs. Verify installer handoff and real upgrades separately from synthetic fixtures.
