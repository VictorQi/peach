<!-- translated-from: docs/zh-CN/adr/0193-consumer-control-and-privacy.md sha256:5b3a5cb14d7c -->

# ADR-0193: Consumer control, usability, and privacy

**English** · [简体中文](../zh-CN/adr/0193-consumer-control-and-privacy.md)

- Status: Accepted
- Date: 2026-11-04

## Context

Peach serves consumers with a range of technical backgrounds. A self-hosted application still needs predictable controls for collection, credentials, and background work. The fork maintainer sets these product rules. They govern browser transport in ADR-0065, tutorials, update prompts, and background enrichment.

## Decisions

### Basic use

Use defaults and in-place actions that work without external accounts or tutorials. Optional sources can use credentials configured later. Users open tutorials and help explicitly. Closing or completing a tutorial persists across navigation and upgrades. Show version and update actions in Settings.

An empty library offers folder selection or a server path at the point of use, with progress where the user started. Defaults cover naming, appearance, and sources. A populated library restores position and begins loading browsable content without waiting for optional aggregates, source probes, or help. Keep cover slots stable and actionable while images arrive. Respect permission and invalidation boundaries and avoid persisting a separate sensitive library cache in the browser by default.

Verify empty libraries, populated libraries, scans in progress, unavailable configured folders, empty filter results, and failures. Measure time to usable content, navigation needed for the first action, focus, and layout shifts.

### Consent and background work

An active configuration choice authorizes the stated purpose, data, destination, and duration. Preserve that scope when reusing saved credentials. Show missing or expired optional credentials at the source or task and continue with public or previously obtained material where possible. Expanded purposes or recipients require a new choice.

Background collection, repairs, and retries leave interactive applications and focus alone. Keep verification failures, rate limits, and source errors at the source. An explicit connection, folder-selection, or playback action may open the relevant application. Non-interactive processing inherits the enabled task's scope.

Show task scope, trigger, progress, results, and pause or cancel controls. Apply the choice to follow-up tasks, retries, and resume after restart. Keep necessary local migrations separate from optional online enrichment. Apply limits to the total round of work and resource budget.

Use inline status for failures and reversible choices. Reserve modal confirmation for a user-initiated action with a material consequence requiring an immediate decision. Settings hold update information and optional capabilities. Network failures and missing optional credentials stay in their own context.

### Privacy

Process and transmit only the data needed for the enabled purpose. Treat activity, library contents, searches, paths, and credentials as sensitive. Explain what diagnostics, telemetry, and account connections send, and provide a clear off switch. Closing a capability stops future processing and recovery while retaining user data.

Version statistics and error reports default to off. Preserve saved selections and omit delivery clients when sharing is off. The Windows installer leaves these choices to Settings and preserves saved values during upgrades. Configure a recipient before sending. Public material and logs omit credentials, personal paths, library details, and raw diagnostics.

## Verification

Check unconfigured, disabled, expired, offline, canceled, resumed, and upgraded states. Use automated tests for unwanted browser launches, automatic tutorials, and out-of-scope recovery. Verify usability on actual pages. The Chinese source includes references for data minimization and withdrawal of consent.
