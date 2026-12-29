<!-- translated-from: docs/zh-CN/adr/0202-native-catalog.md sha256:37e410c14b0e -->

# ADR-0202 Share one read snapshot for a catalog page and its totals

**English** · [简体中文](../zh-CN/adr/0202-native-catalog.md)

- Accepted on 2026-12-29

## Problem

A scan can publish between the list and aggregate reads. A single request returned 28 entries and a total of 29. Similar folder prefixes and multiple copies of a work also make it easy to miscount libraries and completions.

## Decision

Rust queries the original ledger connection. Sorting takes declared fields only. Search terms, paths and page limits use bindings. Each synchronous read keeps its transaction and matching revision, scoped to its ledger and thread. Nested reads reuse it. Closing the request releases the connection. Separate HTTP requests have independent snapshots. The progressive grid requests totals separately and reads one extra row for pagination.

Folder counts use ledger paths and the longest declared root for that source. Keep the existing Windows identity and spelling rules. Public library roots expose only their ID and source. Work suggestions group by canonical code, preview or file ID.

## Verification and rollback

[Catalog contracts](../dev/TESTING.md) compare two temporary ledgers and an isolated original page, including a concurrent commit and release after failure. Revert this batch for the old queries. No migration, media write or directory move is required.

## Parts, editions and related works

Rust groups versions using file names, duration and resolution, preserves evidenced part order and clusters duplicate copies. Details, recommendation candidates, upgrade goals and link totals use the same connection. Ranking accounts for shared identities and penalizes near duplicates. Rust checks saved source identifiers. Python retains the release vocabulary, title ownership, field validation, card projection, localization, SQLite connections and custom score callbacks. Reverting requires no migration.

## Names, members and galleries

Rust reads identities, redirects, rosters, releases, profiles, galleries and tags. Live IDs take priority, ambiguous aliases remain unresolved, and both agency views omit missing members. Shared photos count once. Invalid suggestion IDs leave valid results intact. Python retains connections, revision caches, classification and name dictionaries, redaction, subscriptions and localization. No schema change is required to revert.

## Playlists, favorites and resume

Rust reads playlists and members within the current profile snapshot and ranks faces by frequency and first appearance. If a bookmark points to a missing file or a different list, cards and details choose the first playable item without writing back. Cards without thumbnails keep the existing placeholder. Favorites coalesce by current identity and ignore invalid IDs. Python retains settings, online tag policy, image availability, card projection and writes. No schema change is required to revert.

## Statistics and taste windows

Inventory, coverage lists, watch totals and recent rows each use one consistent ledger snapshot per request. Disk probes run outside it. Rust counts visible files, deduplicates playback and volumes, and builds time windows, rankings and signal totals. Window validation precedes source discovery. The original task center alone manages refresh jobs and checkpoints. Python retains SQLite connections, browser parsing and identity resolution, local time, text, caches and presentation. Reverting requires no schema change.
