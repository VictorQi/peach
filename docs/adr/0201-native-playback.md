<!-- translated-from: docs/zh-CN/adr/0201-native-playback.md sha256:88ef94e299b4 -->

# ADR-0201 Keep conversion choices and cancellation in the player session

**English** · [简体中文](../zh-CN/adr/0201-native-playback.md)

- Accepted on 2026-12-29
- Related to [direct streaming](0199-native-direct-playback.md) and [media probes](0198-native-media-worker.md)

## Problem

A browser may decode video but reject its audio track, or discover a container mismatch during playback. Seeking must retain absolute time. Prefetch, reconnects and multiple viewers can request the same slice. Closing one player must preserve work for the others. A replacement file may retain the length and modification time of its predecessor.

## Decision

The existing React player requests `/api/stream-plan` and uses the supplied original, video reuse and full conversion URLs in order. Rust evaluates browser capabilities, container, pixel format, tracks and timestamp order, then builds finite keyframe or fixed-duration playlists. A plan has at most 131072 slices and a playlist at most 32 MiB. Range and whole-file MP4 remain available when segmentation fails.

The HTTP service owns authorization, sessions and publication. A session, asset and processing variant share one pending plan. Cancellation revokes that plan. Size, nanosecond modification time, device and file ID bind slices to the original. Eviction only considers published numeric slices. Directory links cannot redirect access or cleanup into another library. Publication compares the source again after the child exits and replaces the destination atomically.

Each Rust job distinguishes pending, running, cancelled before start, stopping and finished states. A stopping job rejects a second consumer. Tools receive a verified open handle and only the fd input protocol. Rust generates fixed encoder and decoder options for devices the existing probes found. It retains the software fallback, short-side quality cap and Matroska keyframe alignment. Probe, slice and whole-file deadlines are 20, 120 and 3600 seconds. Probe reports are limited to 2 MiB and diagnostics to 512 KiB. When the last viewer leaves, the owner reaps the process before releasing slots and temporary files.

## Subtitle compatibility

The same Rust matcher serves scans and the player. It prioritizes an exact stem and then at most three known suffixes. Unresolved matches use the existing catalog-code rule. Language tokens and stable identities still come from the catalog. The local directory and each file are opened relative to the approved root. The file limit of 4 MiB also applies to growth after opening. A stalled mount must leave ledger entries visible and must not cache a timeout.

Decode a byte-order mark first, then strict UTF-8, GBK, Big5 and Shift_JIS. Keep SubRip timing, ASS field order, embedded commas and basic WebVTT markup. A bitmap or unknown encoding retains its original reason. The player uses existing browser text tracks and the first optional audio stream during conversion. It has no separate audio selector. Imported text and offsets use the existing per-video manifest and its single writer.

## Preview frames

Check the current media root before cache lookup. Limit each index to 4 MiB and 20,000 frames. Resolve images relative to the movie directory and read only the BIF index and requested frame. Concurrent cold requests share work. Clearing the cache prevents late publication. A complete staging directory replaces the previous sheets, which survive cancellation. Rollback restores the earlier parser and builder using the same cache format.

## Player memory and heartbeats

Keep the separate keys for library items and individual follow media. Compare millisecond timestamps under the original file lock. Ignore equal or stale positions while merging other settings. A newer zero resets progress. Starts count once and heartbeats update only the progress columns of migration 0054. Recent playback retains the limits of 16 library videos and 12 followed posts.

Idle analysis owns one slot. Playback interrupts background measurements. Recheck identity and cancellation before publishing. Compensate only a single mono or stereo track. Rollback restores the previous handlers with the same ledger, subtitle and position formats.

## External players

Loopback clients can use installed players. The desktop host takes its selection from the fixed list or system picker and passes the file as a separate argument. Network playback retains a six-hour grant tied to the instance, asset and origin. Restarting invalidates earlier links.

mpv and VLC accumulate continuous steps up to four seconds. A different movie cannot replace the previous position. Acknowledgment follows commit. The first progress report and start count share a transaction, so retry after rollback counts once. Rollback restores the previous handlers without schema changes.

## Verification and rollback

Independent caches compare software encoding, stream reuse, audio conversion, missing hardware and Matroska boundaries. The original UI exercises seeking, fullscreen, subtitles, close and resume with generated media. On Windows, existing source builds are refreshed before the test interpreter loads the extension. Device-specific picture quality and speaker output need separate hardware checks.

Python still owns HTTP assembly, device probes, media location, index reads, session and capacity scheduling, remote inputs and source installations without an extension. This introduces no tables or background service. Roll back the application and extension together. The previous version can regenerate derived caches.
