<!-- translated-from: docs/zh-CN/adr/0196-fork-release-publisher.md sha256:3bac27de9a53 -->

# ADR-0196: Fork release and update publisher

**English** · [简体中文](../zh-CN/adr/0196-fork-release-publisher.md)

- Status: Accepted
- Date: 2026-11-05

## Decision

`VictorQi/peach` publishes the fork. Use that repository for in-app checks, downloads, and installer tools. Build trusted URLs from the repository, version, and expected filename and verify size and digest. A GitHub failure does not switch the source to an upstream mirror.

Bind cached checks and staged transactions to the publisher. Preserve existing records and user files, and offer a new check in Settings when a cache is unidentified or belongs to another publisher. To move from upstream, install the fork's full package.

The fork lacks the upstream Sparkle signing key. `PUBLIC_ED_KEY` remains unset and macOS uses the fork DMG until the fork has its own signed and verified feed. This modifies ADR-0130's rule about clearing the public key.

Windows upgrades preserve the data folder and saved diagnostic, collection sharing, and credential choices. Sharing requires a configured recipient. Basic use and installer builds remain available without telemetry.

## Verification

Use temporary transactions to verify publisher binding, fork downloads and integrity checks, rollback, and task saving. Confirm repository, artifacts, hashes, and update URLs before publishing. Separately verify the installed upgrade.
