<!-- translated-from: docs/zh-CN/adr/0204-native-collection.md sha256:8857358d9666 -->

# ADR-0204 Preserve source policy, field ownership and evidence during collection

**English** · [简体中文](../zh-CN/adr/0204-native-collection.md)

- Accepted on 2026-12-29

## Problem

A movie can move and its metadata can change while Peach reads a companion file or waits for a provider.

## Local movie metadata and artwork

`peach-sidecar` selects exact, single matching, shared multipart or single-movie descriptions and excludes numbered stills. Input is limited to 1 MiB. The reader rejects DTD and entity declarations, honors the original encoding, repairs only bare ampersands and retains the exact evidence bytes. `peach-picture` validates and converts artwork while preserving user covers. Code assignment checks the active movie, path, location and prior code. Cover publication checks the source identity before and after reading. The host retains directory and mount I/O, release aliases, scheduling, atomic file publication, SQLite connections and review. A title without a confirmed release code stays in review.
