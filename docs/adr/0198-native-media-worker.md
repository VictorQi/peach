<!-- translated-from: docs/zh-CN/adr/0198-native-media-worker.md sha256:31d15a22ce91 -->

# ADR-0198 Run local scan operations in a short-lived Rust worker

**English** · [简体中文](../zh-CN/adr/0198-native-media-worker.md)

- Accepted on 2026-12-29
- Related decisions cover [MP4 layout](0197-mp4-layout-normalization.md) and [folder imports](0194-inline-folder-import.md).

## Problem

Peach already coordinates folder scope, ownership of edits, cancellation and SQLite commits. Running two scanners on the same file would duplicate reads and let stale results overwrite manual changes.

## Decision

Select an executor at the start of each job and propagate it through the existing context to bounded worker threads. Each Rust request performs one operation on one local movie. Standard input conveys the selected tool and file. Line-delimited output reports reads, milestones and results. The worker has no listener, database or settings directory. Tools read from an open media descriptor. The caller owns a private temporary directory for nine frames and the sheet. Task control reaps the process tree. Rust waits for tools to exit and bounds their time and output.

Display width uses a positive sample aspect ratio first, falling back to display aspect ratio. Successful probes report whether an audio stream exists. The old video-only selection left the audio field null. Sampling keeps the nine midpoints of the middle 94 percent and preserves color retries, hardware fallback and earlier seeks.

The original writer owns MP4 journaling and recovery, classification, atomic publication after validation and identity checks at commit. Moved, discarded or already measured assets reject stale probes. A broken deployment interrupts the operation and leaves the row eligible for retry. Unreadable media retains its existing failure behavior.

## Cost and rollback

Process startup and temporary JPEGs have a cost. No performance improvement is assumed. Existing scope rules still apply to remote and metered media, pointers and disc images. A source checkout without the worker can still use the previous entry. To roll back, stop current jobs, reap their children, then restore the previous entry and package. No schema migration is required.
