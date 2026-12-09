<!-- translated-from: docs/zh-CN/adr/0197-mp4-layout-normalization.md sha256:6aaa1872e89b -->

# ADR-0197: Normalize MP4 at import and use virtual headers for existing media

**English** · [简体中文](../zh-CN/adr/0197-mp4-layout-normalization.md)

- Status: Accepted
- Date: 2026-11-10

## Problem

An ordinary MP4 with its index at the front may still have thousands of top-level `mdat` boxes. Some HTTP players make a Range request for each box they skip. Request latency can dominate startup regardless of decoder speed. A file extension or missing first frame does not establish a codec problem.

## Decision

Reuse MP4 parsing, spliced HTTP responses, and media probing. Only process complete files with one leading `moov`, no `mvex` or `moof`, and only media and padding boxes after media starts. Bound the number of boxes and the header size. Unknown, fragmented, trailing-index, and incomplete layouts stay unchanged.

Set the first `mdat` four-byte size to zero, extending it to the end of the file. Later box headers become padding outside the sample table. Sample offsets, timestamps, compressed data, and file size remain unchanged.

Normalize newly imported local files during media probing. Before writing, persist the original size field, header digest, identity, and times. Restore on failure and recover interrupted transactions before the next probe. Keep the recovery record when file identity changes. Update modification time after success and restore it on rollback. Symlinks, multi-link files, and remote sources are excluded. Recovery records remain small.

For existing files with browser-compatible codecs, replace the field only in the response. Read later bytes from the original file. Cache by path, size, and modification time with up to four headers in memory. Store prepared headers in the existing `.mp4hdr` sidecar and reuse standard cleanup. Starting playback neither rewrites the source nor remuxes the full file. Missing `ctts` repair and conversion are separate paths.

A future FFmpeg remux must bound scratch space and verify before replacing the file. Require separate verification for whole-file processing and avoid unbounded copying during playback.

## Verification

Check synthetic multi-box media sample offsets and data, malformed and appended boxes, bounds, four-byte edits, rollback, interrupted recovery, changed identity, cross-boundary Range and HEAD, and remote-file exclusion. Private tests can compare real compressed streams, request counts, isolated-browser first frame, and seeking. Keep paths and media identifiers out of public records. Verify actual package upgrades separately.
