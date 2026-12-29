<!-- translated-from: docs/zh-CN/adr/0200-native-picture-cache.md sha256:7ed4c195261f -->

# ADR-0200 Generate and publish derived images within the existing media request

**English** · [简体中文](../zh-CN/adr/0200-native-picture-cache.md)

- Accepted on 2026-12-29
- Related to [direct streaming](0199-native-direct-playback.md), [media probes](0198-native-media-worker.md) and [sample images](0068-code-sample-images-group-the-photo-tab.md)

## Problem

A photo wall opens many pictures at once. While a user saves a cover crop, another user can change the framing or a job can replace the original. The sample wall and the lightbox may ask for two sizes of the same uncached image. Repeated downloads consume the source budget. Checking only that a thumbnail exists can return a stale 304 after the original changes.

## Decision

The HTTP layer authorizes each request and selects the current media root and original. Snapshot cells keep the FFmpeg positions, filters and JPEG settings. The short-lived media process reads the sheet through an authorized directory handle. For photos, covers, samples and entity images an in-process extension creates thumbnails without passing decoded pixels between processes. Photos and samples retain their JPEG dimensions and limits. Covers keep their 800 and 1600 WebP variants. Index images retain the 640 variant.

- Thumbnails apply EXIF orientation first. Manual cuts use original pixel coordinates with exclusive right and bottom edges. Half pixels round to even before clipping. PNG cuts keep alpha. Other bitmaps use white behind transparent pixels before JPEG conversion. Manual cover framing writes only the existing sidecar. A concurrent change to the cover or sidecar during a save returns 409 and preserves that change. Only explicit null restores automatic framing.
- The local read budget is 32 MiB. Each edge is limited to 32,768 pixels. JPEG thumbnail inputs are capped at 40 megapixels. WebP thumbnail inputs, measurements and crops are capped at 80 megapixels. At most two full thumbnail or crop operations run concurrently per process. These memory budgets need calibration on smaller machines. The extension releases the Python interpreter lock. Recognized malformed inputs fail directly. Network files, larger files, other formats and installations without the extension use the previous decoder.
- The host checks the source generation before and after conversion, replaces a same-directory temporary file atomically and records the rule and source. It refuses to associate stale output with a new source. Samples recheck the original and failure marker under the same lock. Records live under `.rules` in the cache root. Older wall images remain available offline after removal of the original. An available original can rebuild the thumbnail even after its URL disappears.
- Reads retain request authorization, conditional headers and cancellation. The host owns library switches, credential revocation and disk budgets. The original files and ledger schema remain unchanged.

## Entity images, brands and representatives

The page keeps its existing preference order for manual selections, brand marks, entity images, representative artwork, site marks and initials as applicable. Profiles use originals and indexes use thumbnails. Rust reads file versions from both image directories. Entity keys retain kind and ID. For each variant, an approved local file takes precedence over bundled artwork. Large marks prefer vectors and rank bitmaps by area, with the wordmark winning ties. Rings use a square icon of at least 128 pixels when available. Unlabeled old files keep their original route defaults. Invalid sidecars cannot supply response headers. Recognizable image signatures take precedence over corrupt metadata.

JPEG and PNG avatar candidates require a full decode. Keep the content digest and provenance of the original. Representative avatars read zero-based cells 4, 0, 7, 2, 6 and 8 from the authorized sheet. Measure gray levels after encoding a 160-pixel JPEG. Stop at the first level of at least 60, otherwise take the brightest and report the existing dark-image error below 12. Discard temporary output if the source generation changes.

Site marks can only share the two cache folders in the active library. Gone links never trigger outbound requests. A directory link outside the library cannot supply or refresh a mark. The host still owns external fetches, refresh, identity redirects, provenance writes and authorization. Check cache paths before reverting to a version without the new isolation checks.

## Rollback and validation

Revert the extension, media worker and Python wiring together. Older versions can use originals and sidecars and ignore sample records. Rolling back removes the new concurrency protections. Keep originals and manual crops.

[UI and contract checks](../dev/TESTING.md) cover replacement, invalid input, confinement, concurrency, offline regeneration and reopening the same page. A Windows GNU build leaves address and thread sanitizer checks for libwebp outstanding on a supported platform.
