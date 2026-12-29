<!-- translated-from: docs/zh-CN/adr/0204-native-collection.md sha256:4e833aca384a -->

# ADR-0204 Preserve source policy, field ownership and evidence during collection

**English** · [简体中文](../zh-CN/adr/0204-native-collection.md)

- Accepted on 2026-12-29

## Problem

A movie can move and its metadata can change while Peach reads a companion file or waits for a provider.

## Local movie metadata and artwork

`peach-sidecar` selects exact, single matching, shared multipart or single-movie descriptions and excludes numbered stills. Input is limited to 1 MiB. The reader rejects DTD and entity declarations, honors the original encoding, repairs only bare ampersands and retains the exact evidence bytes. `peach-picture` validates and converts artwork while preserving user covers. Code assignment checks the active movie, path, location and prior code. Cover publication checks the source identity before and after reading. The host retains directory and mount I/O, release aliases, scheduling, atomic file publication, SQLite connections and review. A title without a confirmed release code stays in review.

## Providers, verified covers and sample images

`peach-scrape` filters the configured provider chain, groups collection stages and preserves field-specific evidence priority, display order and stable ties. Rust handles request budgets, cooldowns, redirect header filtering, retry selection, cover comparisons and the 24-hour reuse decision. A single SQL statement fills an empty gallery as a group inside the caller’s transaction. Truncated images are rejected and deferred requests remain retryable. Only credential presence flags enter the public status projection. Python retains transport, provider parsers, credential storage, scheduling, studio recognition and cache management. The native image module verifies the downloaded bytes.

## Portrait selection and alias review

`peach-avatarpick` handles candidate grouping and order, name deduplication, face selection, crop geometry, model status, manual choice priority and alias decisions. It checks video ownership and inserts an alias batch on the existing connection. Withdrawn, reassigned and stale artwork is rejected. The original UI and ledger are unchanged. Python still handles providers, glyph normalization, model inference, cache management, file locking and transaction boundaries. An exception during publication restores files changed by that attempt. Power loss remains untested.
