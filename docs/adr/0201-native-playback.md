<!-- translated-from: docs/zh-CN/adr/0201-native-playback.md sha256:d418a6d08306 -->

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

## Verification and rollback

Independent caches compare software encoding, stream reuse, audio conversion, missing hardware and Matroska boundaries. The original UI exercises seeking, fullscreen, subtitles, close and resume with generated media. On Windows, existing source builds are refreshed before the test interpreter loads the extension. Device-specific picture quality and speaker output need separate hardware checks.

Python still owns HTTP assembly, device probes, media location, index reads, session and capacity scheduling, remote inputs and source installations without an extension. This introduces no tables or background service. Roll back the application and extension together. The previous version can regenerate derived caches.
