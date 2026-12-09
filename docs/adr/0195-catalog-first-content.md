<!-- translated-from: docs/zh-CN/adr/0195-catalog-first-content.md sha256:d82cc9666a77 -->

# ADR-0195: Show library content first

**English** · [简体中文](../zh-CN/adr/0195-catalog-first-content.md)

- Status: Accepted
- Date: 2026-11-05

## Decision

Load the main list from the URL and restored local settings without waiting for source probes, cross-device preferences, or performer shapes. Restore masking, theme, sorting, and layout before opening the page. Optional failures leave content and details usable. List failures support inline retry.

Include indexed items from offline sources in the default browsing scope. Availability explains playback problems without changing filters after a late response. Honor an explicit source or empty scope and avoid a new persistent copy of sensitive library data.

Load the first media image eagerly at high priority. Use browser lazy loading for the rest. Keep image dimensions and cropping stable through layout changes.

Leave historical task outcomes in the task center on page load, even if they are recent. Show a receipt when an observed task reaches a terminal state and keep explicitly opened task status available.

Reserve new-release space according to locally saved state. Use the existing placeholder when the state is unknown. Late results update the next visit when the section was known empty, so they do not shift current cards. Refresh performer shapes without reordering the visible home page.

## Verification

Test desktop and mobile with optional requests held back. Verify available content, inline retry, opening details, local masking and sort order, first-image priority and decoding, stable card position, new-release cropping, and navigation. Measure real cards and images and record stalled requests or retries. Compare equivalent before and after runs before claiming a speedup. Verify installed first load separately from source and demo data.
