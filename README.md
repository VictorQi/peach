<p align="center"><img src="resources/peach-logo-128.png" alt="Peach" width="88"></p>

# Peach

A local-first video metadata scraper and media manager.

[Upstream website](https://peach.video) · [Download](#download-and-use) · [Upstream demo](https://demo.peach.video) · [Documentation](#documentation) · [Upstream Telegram channel](https://t.me/peach_mitao) · [简体中文](README.zh-CN.md)

[![Release](https://img.shields.io/github/v/release/VictorQi/peach?include_prereleases&sort=semver&label=release&logo=github)](https://github.com/VictorQi/peach/releases)
[![CI pipelines](https://img.shields.io/github/actions/workflow/status/VictorQi/peach/test.yml?branch=master&label=CI&logo=githubactions&logoColor=white)](https://github.com/VictorQi/peach/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue?logo=gnu&logoColor=white)](LICENSE)
[![Translation status](https://hosted.weblate.org/widget/peach/svg-badge.svg)](https://hosted.weblate.org/engage/peach/)
[![Windows x64](https://img.shields.io/badge/Windows-x64-0078D4)](docs/deploy/INSTALL_WINDOWS.md)
[![macOS DMG](https://img.shields.io/badge/macOS-DMG-555555?logo=apple&logoColor=white)](docs/deploy/INSTALL_MACOS.md)
[![Age restrictions](https://img.shields.io/badge/age-18%2B-555555)](#license)

## Screenshots

[![Video library with search, filters and posters](https://peach.video/assets/screenshots/home-wide-20261118-2-en-1280.webp)](https://peach.video/assets/screenshots/home-wide-20261118-2-en.png)

Movie demo data; see [asset credits and licenses](https://peach.video/en/credits/).

<details>
<summary>More screenshots</summary>

**People and works**

[![Charlie Chaplin's profile and films](https://peach.video/assets/screenshots/profile-wide-20261118-2-en-1280.webp)](https://peach.video/assets/screenshots/profile-wide-20261118-2-en.png)

**Creator updates**

[![Creator follows and new works](https://peach.video/assets/screenshots/follow-wide-20261118-2-en-1280.webp)](https://peach.video/assets/screenshots/follow-wide-20261118-2-en.png)

**Library statistics**

[![Library, storage and viewing statistics](https://peach.video/assets/screenshots/stats-wide-20261118-2-en-1280.webp)](https://peach.video/assets/screenshots/stats-wide-20261118-2-en.png)

**Player**

[![Big Buck Bunny player](https://peach.video/assets/screenshots/play-wide-20261118-2-en-1280.webp)](https://peach.video/assets/screenshots/play-wide-20261118-2-en.png)

</details>

## Features

- **Metadata scraping**: recognize video codes, read NFO files and fill titles, performers, studios and covers from multiple sources while keeping your edits.
- **Local and cloud libraries**: browse local drives, SMB, mounted cloud storage and PikPak libraries together, or browse by folder to search, rename and move files.
- **Playback and history**: web and external players, subtitles, playback speed, rotation, resume, picture-in-picture and timeline previews.
- **Follows and discovery**: track performer and creator updates, discover titles and manage a want list.
- **Cloud and local download**: search by video code or submit a magnet link to 115, PikPak or qBittorrent, then organize completed downloads into your library.
- **Library management**: create performers, studios, series and tags and file videos under them in bulk; manage duplicates, versions and parts; permanently delete videos by performer while keeping profiles and photos. Metadata and watch history are stored locally.
- **AI Assistant**: connect your own AI service account (Claude, OpenAI, DeepSeek, OpenCode or a compatible endpoint) to search your library in natural language, translate titles and descriptions, get tag suggestions to confirm, and ask how to use Peach in the same chat.
- **Task center**: pause, resume or cancel local background tasks and view their CPU, GPU and download activity where available.
- **Guided tours**: open help when needed to learn the interface and settings; tutorial progress is shared across devices connected to the same instance.

Background collection does not open or control a browser. Restricted content is skipped when optional source credentials are missing, while your existing library remains available. Optional library updates after an upgrade start when you choose and can be stopped. Version information and update actions stay in settings.

When reading media information for a newly imported local video, Peach can optimize supported MP4 layouts in place without re-encoding or creating another video copy. It keeps a small recovery record and restores the original header if validation fails. Existing videos can use the same optimization during playback without changing the file. [Scope and recovery](docs/adr/0197-mp4-layout-normalization.md).

## Download and use

On the desktop, choose a video folder to start browsing. New libraries use local metadata by default; folders added to an existing library keep its settings.
Daily browsing opens the catalog without waiting for optional source checks. Cataloged items remain visible when a source is offline, with this device's concealment, sort and layout preferences preserved.

| Method | Get started |
| --- | --- |
| Windows x64 | [Installer][peach-windows-x64-setup.exe] · [Portable][peach-windows-x64.zip] |
| macOS | [Apple Silicon / ARM64][peach-macos-arm64.dmg] · [Intel / x86_64][peach-macos-x86_64.dmg] |
| Docker / NAS | [Deployment guide](docs/deploy/DOCKER.md) |
| Source | [Setup instructions](docs/OPERATIONS.md#从源码运行windowsmacos); requires Git, uv and Python 3.14+ |

[peach-windows-x64-setup.exe]: https://github.com/VictorQi/peach/releases
[peach-windows-x64.zip]: https://github.com/VictorQi/peach/releases
[peach-macos-arm64.dmg]: https://github.com/VictorQi/peach/releases
[peach-macos-x86_64.dmg]: https://github.com/VictorQi/peach/releases

Choose your media folders after installation, then scan to start browsing and playing. Desktop test builds are unsigned, and macOS builds are not notarized. See the [Windows](docs/TESTING_DESKTOP.md) and [macOS](docs/OPERATIONS.md#macos-独立测试包) guides.

## Documentation

- [Help guide](https://peach.video/en/help/) covers installation, network access, storage, cloud drives, and troubleshooting.
- The [documentation map](docs/README.md) lists every document in the repository by reader.
- [Everyday use and maintenance](docs/deploy/OPERATIONS.md) covers first-time setup, scanning, playback, backups, and upgrades. The [configuration reference](docs/deploy/CONFIGURATION.md) and [network access](docs/deploy/NETWORK_ACCESS.md) describe settings and ways to reach Peach.
- [Supported sources](docs/guide/SOURCES.md), [local downloads](docs/guide/LOCAL_DOWNLOAD.md), [AI Assistant](docs/guide/AI.md), and [external players](docs/guide/EXTERNAL_PLAYERS.md) cover individual features.
- [Troubleshooting](docs/guide/TROUBLESHOOTING.md) and [diagnostics and data sharing](docs/guide/DIAGNOSTICS.md) explain what to do when something goes wrong and what to collect for a report. See the [changelog](CHANGELOG.md) for version changes.

Development: [Contributing](CONTRIBUTING.md) · [Getting started with development](docs/dev/DEVELOPING.md) · [Testing](docs/dev/TESTING.md)

## Reporting problems

This Fork has no public issue tracker enabled. Report problems through the channel where you obtained it; code changes go through [pull requests](https://github.com/VictorQi/peach/pulls). Include your version, steps and error message. Use demo data in public screenshots and redact private information; do not upload videos or databases.

## Translation

Peach is translated on [Hosted Weblate](https://hosted.weblate.org/engage/peach/). The current English is an AI draft, so suggestions and votes are welcome. See [Contributing](CONTRIBUTING.md#translation) for the details.

## Related projects

Peach works directly with these projects:

- [amane](https://github.com/sqzw-x/amane): scrapes studio and mirror sites, running as a separate subprocess
- [Gfriends](https://github.com/gfriends/gfriends): performer avatar candidates
- [CloudDrive2](https://www.clouddrive2.com/): cloud drive mounts and cloud downloads

Peach also learned from similar projects such as [MDCx](https://github.com/sqzw-x/mdcx), [Javinizer-Go](https://github.com/javinizer/javinizer-go), [MetaTube](https://github.com/metatube-community/metatube-sdk-go) and [OpenAver](https://github.com/slive777/OpenAver). Thanks to their authors. See the [third-party notices](THIRD_PARTY_NOTICES.md) for every third-party component, referenced project and license.

## Upstream Star History

<a href="https://github.com/peach-mitao/peach/tree/star-history">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/peach-mitao/peach/star-history/star-history-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/peach-mitao/peach/star-history/star-history-light.svg">
    <img alt="Peach cumulative stars, linear scale" src="https://raw.githubusercontent.com/peach-mitao/peach/star-history/star-history-light.svg">
  </picture>
</a>

## License

[AGPL-3.0-or-later](LICENSE) · Copyright (C) 2026 The Peach contributors. Third-party components retain their own licenses. Use of the Peach name and logo follows the [name and logo policy](docs/TRADEMARKS.md).

Manage only media you own or are authorized to use, subject to laws, copyright and source-platform access, age and regional restrictions. Peach does not provide video resources or access to paid content.
