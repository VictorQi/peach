"""macOS 媒体分发的清单、架构及源码校验。"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import media_tool_bundle

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class MacMediaBundleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def fixture(self, tool, architecture="arm64"):
        root = self.root / tool
        root.mkdir()
        required, sources, license_name = media_tool_bundle.POLICIES[tool]
        for name in required:
            path = root / name.removesuffix(".exe")
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"fixture")
        archive = self.root / f"{tool}-macos-{architecture}-corresponding-source.zip"
        archive.write_bytes(b"source")
        manifest = {"version": "fixed", "platform": "darwin", "architecture": architecture,
                    "license": license_name,
                    "files": {path.relative_to(root).as_posix(): media_tool_bundle.digest(path)
                              for path in root.rglob("*") if path.is_file()},
                    "sources": [{"name": name, "revision": "fixed", "url": "https://example.org/source",
                                 "sha256": "1" * 64} for name in sources],
                    "source_archive": {"name": archive.name, "sha256": media_tool_bundle.digest(archive)}}
        (root / "manifest.json").write_text(json.dumps(manifest))
        return root, archive

    def test_native_bundle_requires_both_binaries_and_their_own_notices(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            from scripts.smoke_macos import native_files
        app = self.root / "Peach.app"
        tools = app / "Contents/Frameworks/tools/native"
        tools.mkdir(parents=True)
        worker, library = tools / "peach-media", tools / "lib_peach_native.dylib"
        notices = app / "Contents/Resources/tools/native/THIRD_PARTY_NATIVE.txt"
        notices.parent.mkdir(parents=True)
        for path in (worker, library, notices):
            with self.assertRaises(FileNotFoundError):
                native_files(app)
            path.write_text("fixture", encoding="utf-8")
            path.chmod(0o755)
        with self.assertRaises(ValueError):
            native_files(app)
        notices.write_text("tokio 1\npyo3 1\nlibwebp-sys 1\nAdditional IP Rights Grant (Patents)", encoding="utf-8")
        with self.assertRaises(ValueError):
            native_files(app)
        notices.write_text(notices.read_text(encoding="utf-8") + "\nhtml5gum 1", encoding="utf-8")
        self.assertEqual(native_files(app), (worker, library))
        if sys.platform != "win32":
            outside = worker.rename(self.root / worker.name)
            worker.symlink_to(outside)
            with self.assertRaises(ValueError):
                native_files(app)

    def test_reader_check_requires_the_loaded_path_to_match_the_relocated_library(self):
        from scripts.smoke_desktop import assert_macos_reader
        library = Path("/fixture/copy/lib_peach_native.dylib")
        with patch("subprocess.check_output", return_value=f"p300\nn/old/{library.name}\n") as opened:
            with self.assertRaises(AssertionError):
                assert_macos_reader(300, library)
            opened.return_value = f"p300\nn{library.as_posix()}\n"
            assert_macos_reader(300, library)

    def test_both_tools_require_matching_architecture_and_complete_sources(self):
        for tool in ("ffmpeg", "untrunc"):
            with self.subTest(tool=tool):
                root, archive = self.fixture(tool)
                manifest, source = media_tool_bundle.validate(root, tool, architecture="arm64")
                self.assertEqual(source, archive)
                self.assertEqual(manifest["architecture"], "arm64")
                with self.assertRaisesRegex(ValueError, "架构"):
                    media_tool_bundle.validate(root, tool, architecture="x86_64")
                with self.assertRaises(ValueError):
                    media_tool_bundle.validate(root, tool)
                archive.write_bytes(b"modified")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    media_tool_bundle.validate(root, tool, architecture="arm64")

    def test_downloaded_sources_are_checked_against_the_installed_tool_manifest(self):
        root, archive = self.fixture("ffmpeg")
        downloads = self.root / "downloads"
        downloads.mkdir()
        downloaded = archive.rename(downloads / archive.name)
        with self.assertRaisesRegex(ValueError, "文件"):
            media_tool_bundle.validate(root, architecture="arm64")
        _, source = media_tool_bundle.validate(root, architecture="arm64", archive_root=downloads)
        self.assertEqual(source, downloaded)
        downloaded.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            media_tool_bundle.validate(root, architecture="arm64", archive_root=downloads)

    def test_binary_audit_rejects_non_system_libraries(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            from scripts import build_macos_media
        for dependency, valid in (("/usr/lib/libSystem.B.dylib", True),
                                   ("/System/Library/Frameworks/CoreMedia.framework/Versions/A/CoreMedia", True),
                                   ("/opt/homebrew/opt/x264/lib/libx264.dylib", False),
                                   ("@rpath/libavcodec.dylib", False)):
            with self.subTest(dependency=dependency), patch.object(build_macos_media.subprocess, "run"), \
                    patch.object(build_macos_media.subprocess, "check_output",
                                 return_value=f"binary:\n\t{dependency} (compatibility version 1.0.0)\n"):
                if valid:
                    build_macos_media.audit_binary(self.root / "binary", "arm64")
                else:
                    with self.assertRaisesRegex(ValueError, "非系统"):
                        build_macos_media.audit_binary(self.root / "binary", "arm64")

    def test_library_install_name_is_not_an_external_dependency(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            from scripts import build_macos_media
        lib = self.root / "lib_peach_native.dylib"
        identity = f"@rpath/{lib.name}"
        for dependency, valid in (("/usr/lib/libSystem.B.dylib", True),
                                  ("@rpath/libunknown.dylib", False), (identity, False)):
            listing = f"lib:\n\t{identity} (compatibility version 0)\n\t{dependency} (compatibility version 1)\n"
            with self.subTest(dependency=dependency), patch.object(build_macos_media.subprocess, "run"), \
                    patch.object(build_macos_media.subprocess, "check_output", side_effect=[listing, f"lib:\n{identity}\n"]):
                if valid:
                    build_macos_media.audit_binary(lib, "arm64")
                else:
                    with self.assertRaisesRegex(ValueError, "非系统"):
                        build_macos_media.audit_binary(lib, "arm64")

    def test_cloudflared_validation_checks_archive_and_binary_hashes(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            from scripts import fetch_cloudflared_macos
        source = {"url": "https://example.org/cloudflared.tgz", "sha256": ""}
        files = ("cloudflared", "LICENSE-cloudflared.txt", "NOTICE-cloudflared.md")
        for name in (*files, "cloudflared.tgz"):
            (self.root / name).write_bytes(b"fixture")
        source["sha256"] = media_tool_bundle.digest(self.root / "cloudflared.tgz")
        manifest = {"version": "fixed", "architecture": "arm64", "source": source,
                    "files": {name: media_tool_bundle.digest(self.root / name) for name in files}}
        (self.root / "manifest.json").write_text(json.dumps(manifest))
        lock = {"version": "fixed", "assets": {"arm64": source}}
        load = fetch_cloudflared_macos.json.loads
        def loads(text):
            return lock if '"assets"' in text else load(text)
        with patch.object(fetch_cloudflared_macos.json, "loads", side_effect=loads), \
                patch.object(fetch_cloudflared_macos, "audit_binary"):
            self.assertEqual(fetch_cloudflared_macos.validate(self.root, "arm64"), manifest)
            (self.root / "cloudflared").write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                fetch_cloudflared_macos.validate(self.root, "arm64")

    @unittest.skipIf(sys.platform == "win32", "macOS 工具使用 POSIX 文件名")
    def test_macos_resolvers_find_the_executable_siblings_without_path_tools(self):
        from peach.ffmpeg import FFmpegResolver
        from peach.mp4recover import untrunc_path
        from peach.tunnel import resolve_binary
        executable = self.root / "Peach.app/Contents/MacOS/Peach"
        for name in ("tools/ffmpeg/bin/ffmpeg", "tools/ffmpeg/bin/ffprobe", "tools/untrunc/untrunc", "cloudflared"):
            path = (executable.parent.parent / "Resources" / name if name.startswith("tools/")
                    else executable.parent / name)
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"fixture")
        # 应用包布局只在 macOS 生效，Linux runner 上按 macOS 解析同一套 POSIX 文件名。
        with patch.object(sys, "executable", str(executable)), patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "platform", "darwin"), patch.dict("os.environ", {"PATH": ""}, clear=True):
            resolver = FFmpegResolver(self.root / "missing")
            self.assertEqual(resolver.ffmpeg().source, "peach-bundled")
            self.assertEqual(resolver.ffprobe().path, executable.parent.parent / "Resources/tools/ffmpeg/bin/ffprobe")
            self.assertEqual(untrunc_path(self.root / "missing"), executable.parent.parent / "Resources/tools/untrunc/untrunc")
            self.assertEqual(resolve_binary(), executable.parent / "cloudflared")
