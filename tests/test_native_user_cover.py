"""用户换封面、恢复与裁切必须保留整组同一代图片和来源。"""
from io import BytesIO
import os
from pathlib import Path
import random
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from peach import cover_artwork, item_cover, native_stream
from peach.user_messages import UserValueError
from support.native_stream import playback_module
from tests import test_metadata_item_edit as original


class CoverPublication(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        fixture = original.ItemCoverTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.sample = fixture
        fixture.scraped_cover()
        self.target = fixture.target
        front = self.target.parent / "front" / self.target.name
        front.parent.mkdir(exist_ok=True)
        front.write_bytes(fixture.image(300, 500))

    def snapshot(self):
        root = self.target.parent
        return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*")
                if path.is_file() and not path.name.endswith(".lock")}

    def fail_on(self, predicate):
        real = os.replace

        def replace(source, target):
            if predicate(Path(source), Path(target)):
                raise PermissionError("busy member")
            return real(source, target)
        return patch.object(os, "replace", side_effect=replace)

    def test_transfer_failure_before_the_last_backup_restores_every_member(self):
        before = self.snapshot()
        with self.fail_on(lambda path, dest: path == self.target.with_suffix(".scraping.json")):
            with self.assertRaisesRegex(PermissionError, "busy member"):
                item_cover.set_user_cover(self.sample.contract, 1, self.sample.image())
        self.assertEqual(self.snapshot(), before)

    def test_restoration_failure_keeps_user_image_and_original_recoverable(self):
        previous = self.snapshot()
        item_cover.set_user_cover(self.sample.contract, 1, self.sample.image())
        installed = self.snapshot()
        self.assertTrue(cover_artwork.is_user_cover(self.target))
        with self.fail_on(lambda path, dest: ".user-cover-originals" in path.parts and dest.suffix == ".json"):
            with self.assertRaisesRegex(PermissionError, "busy member"):
                item_cover.restore_user_cover(self.sample.contract, 1)
        self.assertEqual(self.snapshot(), installed)
        self.assertTrue(item_cover.restore_user_cover(self.sample.contract, 1)["restored"])
        self.assertEqual(self.snapshot(), previous)

    def test_automatic_group_failure_does_not_remove_members_it_never_moved(self):
        previous = self.snapshot()
        with self.fail_on(lambda path, dest: path == self.target.with_suffix(".scraping.json")):
            with self.assertRaisesRegex(PermissionError, "busy member"):
                cover_artwork.install_cover(self.target, "ABC-123", self.sample.image(), (800, 538),
                                            evidence={"source": "makers"})
        self.assertEqual(self.snapshot(), previous)

    def test_bounded_jpeg_normalization_preserves_dimensions_and_visible_colors(self):
        rng = random.Random(471112)
        inputs = [self.sample.image(width, height, color) for width, height in [(200, 200), (805, 542), (256, 423)]
                  for color in [(10, 110, 220), (25, 200, 70)]]
        inputs += [self.sample.image(199, 223), b"", b"GIF89a", b"RIFF"]
        inputs.extend(rng.randbytes(rng.randrange(1, 113)) for _ in range(48))

        def normalize(data):
            try:
                payload, dims = item_cover._encode(data)
            except UserValueError as e:
                return e.code
            with Image.open(BytesIO(payload)) as decoded:
                self.assertEqual(decoded.format, "JPEG")
                self.assertEqual(decoded.size, dims)
                return dims, decoded.getpixel((10, 10))

        native = Mock(wraps=self.module)
        for data in inputs:
            with patch.object(native_stream, "extension", return_value=None):
                old = normalize(data)
            with patch.object(native_stream, "extension", return_value=native):
                new = normalize(data)
            if isinstance(old, str):
                self.assertEqual(new, old)
            else:
                self.assertEqual(new[0], old[0])
                self.assertLessEqual(max(abs(a - b) for a, b in zip(old[1], new[1])), 3)
        self.assertTrue(native.user_cover.called)

    def test_original_backup_cannot_be_redirected_outside_the_cover_directory(self):
        from support.native_stream import link_directory
        other = self.target.parent.parent / "detached"
        other.mkdir()
        before = self.snapshot()
        link_directory(self.target.parent / ".user-cover-originals", other)
        with self.assertRaises((OSError, UserValueError)):
            item_cover.set_user_cover(self.sample.contract, 1, self.sample.image())
        self.assertFalse(list(other.iterdir()))
        self.assertEqual(before, self.snapshot())
