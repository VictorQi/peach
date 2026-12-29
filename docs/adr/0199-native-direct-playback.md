<!-- translated-from: docs/zh-CN/adr/0199-native-direct-playback.md sha256:3c8c32f748ab -->

# ADR-0199 Open and read local files inside the existing streaming request

**English** · [简体中文](../zh-CN/adr/0199-native-direct-playback.md)

- Accepted on 2026-12-29
- Related decisions cover the [scan worker](0198-native-media-worker.md) and [MP4 layout](0197-mp4-layout-normalization.md).

## Problem

Seeking may start a second request before the first transfer ends. Opening by path again can serve a replacement file. Launching a worker per request adds copies and complicates cancellation. Ordinary files, virtual MP4 files and SMB also have distinct rules for invalid ranges.

## Decision

The host checks the user and library scope or external playback ticket. The library locator supplies a root, path and file identity. On Windows it checks the resolved local path before looking up virtual headers. Rust opens a relative path under the authorized directory and checks the device, file ID, length and modification time on that handle. A mismatch fails before headers are sent. The host does not retry through another reader.

`peach-read` owns one read-only handle and a logical offset. It reads direct files or joins a virtual header, a source range and a suffix. It interprets ranges separately for each source. SMB keeps its existing connection. STRM parsing consumes bounded text after a controlled read. The host still enforces address and redirect policy.

`peach-python` is a temporary CPython 3.14 extension. File operations release the interpreter lock and run on the existing stream threads. Each application limits submitted opens to the pool width. Waiting requests can be cancelled before submission. Completed opens are closed on completion or interruption. The session registry handles cancellation and stale requests. Prefetch stays one chunk ahead of the consumer. The HTTP layer retains validators, multipart boundaries and status codes.

## Cost and rollback

The transitional package includes the extension and Python runtime. Source installations without a build and sources without stable file identities keep the original read path. The final host can use the Rust reader directly. To roll back, stop accepting requests, release active readers and restore the previous build. No ledger or media changes are required.
