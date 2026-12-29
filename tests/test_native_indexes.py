"""同一套隔离图片索引对照当前播放器的时间点、区域与拒绝结果。"""
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from peach import native_stream, timeline_sources as sources
from support.native_stream import link_directory, playback_module


def hls(layout, interval, duration):
    return (f'#EXTM3U\n#EXT-X-IMAGES-ONLY\n#EXTINF:{duration},\n'
            f'#EXT-X-TILES:RESOLUTION=32x24,LAYOUT={layout},DURATION={interval}\n'
            'sprite%20one.png\n#EXT-X-ENDLIST\n')


def dash(segments, layout='2x1', duration='20', extra=''):
    return (f'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" mediaPresentationDuration="PT{duration}S">'
            f'<Period><AdaptationSet contentType="image"><SegmentTemplate media="frames/$RepresentationID$-'
            f'$Number%03d$.jpg" {extra}>{segments}</SegmentTemplate><Representation id="tile" bandwidth="5">'
            f'<EssentialProperty schemeIdUri="http://dashif.org/guidelines/thumbnail_tile" value="{layout}"/>'
            '</Representation></AdaptationSet></Period></MPD>')


class NativeIndexes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.legacy, self.native_root = root / 'old', root / 'new'
        for parent in (self.legacy, self.native_root):
            parent.mkdir()

    def picture(self, path, size=(64, 24)):
        for root in (self.legacy, self.native_root):
            file = root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            Image.new('RGB', size, 'blue').save(file)

    def write(self, filename, text):
        for root in (self.legacy, self.native_root):
            (root / filename).write_text(text, encoding='utf-8')

    def compare(self, duration=20):
        def observe(root):
            value = sources.discover(root / 'sample.mp4', duration)
            if value is None:
                return None
            return value.metadata(), [(str(frame.path.relative_to(root)), frame.box) for frame in value.frames]

        with patch.object(native_stream, 'extension', return_value=None):
            before = observe(self.legacy)
        with patch.object(native_stream, 'extension', return_value=self.native), \
                patch.object(sources.m3u8, 'loads', side_effect=AssertionError('legacy HLS')), \
                patch.object(sources.ET, 'fromstring', side_effect=AssertionError('legacy DASH')), \
                patch.object(sources, 'json') as legacy_json:
            legacy_json.loads.side_effect = AssertionError('legacy Jellyfin')
            after = observe(self.native_root)
        self.assertEqual(after, before)
        return after

    def test_seeded_hls_grids_and_durations_and_only_image_renditions(self):
        rng = random.Random(0x715)
        self.picture('sprite one.png', (128, 96))
        for _ in range(64):
            x, y = rng.randint(1, 4), rng.randint(1, 4)
            duration = rng.randrange(1, 24)
            self.write('sample.m3u8', hls(f'{x}x{y}', rng.choice([1, 2.5, 5, 10]), duration))
            self.compare()
        self.write('sample.m3u8', '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=30\nvideo.m3u8\n'
                   '#EXT-X-IMAGE-STREAM-INF:BANDWIDTH=1,CODECS="jpeg",URI="images,one.m3u8"\n')
        self.write('images,one.m3u8', hls('2x2', 5, 19))
        self.assertEqual(self.compare()[0]['cues'][-1], [15, 19])
        for option in ('#EXT-X-KEY:METHOD=AES-128,URI="key"', '#EXT-X-BYTERANGE:30', '#EXT-X-GAP'):
            self.write('sample.m3u8', hls('2x1', 10, 16).replace('#EXTINF:', option + '\n#EXTINF:'))
            self.assertIsNone(self.compare())

    def test_dash_repeats_offsets_padded_numbers_and_bounded_periods(self):
        for i in range(1, 7):
            self.picture(f'frames/tile-{i:03d}.jpg')
        for length in (1, 7, 10, 24, 30, 56):
            for layout in ('1x1', '2x1', '4x2', '0x1', '1x3'):
                self.write('sample.mpd', dash('', layout, length, 'duration="10"'))
                self.compare()
        segments = '<SegmentTimeline><S t="100" d="100" r="-1"/></SegmentTimeline>'
        self.write('sample.mpd', dash(segments, '2x1', '26', 'timescale="10" presentationTimeOffset="100"'))
        self.assertEqual(self.compare()[0]['cues'][-1], [25, 26])
        for prefix in ('<!DOCTYPE MPD>', '<!ENTITY bad "a">'):
            self.write('sample.mpd', prefix + dash('', extra='duration="10"'))
            self.assertIsNone(self.compare())

    def test_jellyfin_actual_and_estimated_intervals_and_incomplete_pages(self):
        directory = Path('sample.trickplay/32 - 2x2')
        self.picture(directory / '0.jpg', (64, 48))
        self.assertTrue(self.compare(35)[0]['estimated'])
        self.picture(directory / '1.jpg', (64, 48))
        for n in [0, 1, 4, 5, 6, 7, 8, 9, 20001]:
            self.write(directory / 'trickplay.json', json.dumps(dict(
                Width=32, TileWidth=2, TileHeight=2, ThumbnailCount=n, Interval=5000)))
            self.compare(37)

    def test_unsafe_template_expansion_and_nested_links_never_produce_an_index(self):
        folder = self.legacy / 'frames'
        folder.mkdir()
        Image.new('RGB', (64, 24), 'blue').save(folder / 'tile-001.jpg')
        link_directory(self.native_root / 'frames', folder)
        valid = dash('', duration=10, extra='duration="10"')
        for text in [valid, valid.replace('frames/', '../old/frames/'), valid.replace('$Number%03d$', '$Bad$')]:
            (self.native_root / 'sample.mpd').write_text(text, encoding='utf-8')
            with patch.object(native_stream, 'extension', return_value=self.native):
                self.assertIsNone(sources.discover(self.native_root / 'sample.mp4', 10))

    def test_seeded_unsupported_dimensions_and_timestamps_never_select_a_different_image(self):
        rng = random.Random(0xDA54)
        self.picture('frames/tile-001.jpg')
        self.picture('sprite one.png', (128, 96))
        for layout in ('+1x1', '1x+1', '1x0', '0x1', '1x1x1', '111111111111111111x1'):
            self.write('sample.mpd', dash('', layout, 10, 'duration="10"'))
            with self.subTest(layout=layout):
                self.assertIsNone(self.compare())
        for _ in range(64):
            step = rng.choice(['0', '-1', str(2 ** rng.randint(65, 128))])
            repeat = rng.choice(['-2', '20000', str(2 ** rng.randint(65, 128))])
            body = f'<SegmentTimeline><S t="0" d="{step}" r="{repeat}"/></SegmentTimeline>'
            self.write('sample.mpd', dash(body))
            self.write('sample.m3u8', hls('2x2', rng.choice(['NaN', 'inf', 0, -1]), 16))
            with patch.object(native_stream, 'extension', return_value=self.native):
                self.assertIsNone(sources.discover(self.native_root / 'sample.mp4', 20))
