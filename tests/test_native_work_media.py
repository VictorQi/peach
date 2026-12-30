"""库外预告与样张的本机对象、复用、重载和浏览器定位。"""
import asyncio
from contextlib import closing
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx
from peach import native_stream
from peach.api import create_app
from peach.config import PeachSettings
from peach.preview_cache import PreviewCache
from peach.remote_media_cache import cache_for
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_clip
from support.native_stream import playback_module, playback_sample
from tests.test_native_work_detail import detail_pages

def clip_pages():
    pages = detail_pages()
    key = '/v4/movies/Sample1'
    value = json.loads(pages[key])
    value['movie']['preview_images'] = ['https://tp.spfcas.com/demo-1.jpg', 'https://tp.spfcas.com/demo-2.jpg']
    pages[key] = json.dumps(value).encode()
    pages.pop('/v1/movies/Sample1/reviews?page=1')
    return pages


class WorkMedia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def compare(self, scenario):
        results = []
        for impl in (None, self.spy):
            with tempfile.TemporaryDirectory() as folder, patch.object(native_stream, 'extension', return_value=impl):
                root = Path(folder).resolve()
                app = create_app(PeachSettings(db_path=fresh_ledger(root), token='fixture', configured=True,
                    follow_state_root=root/'state', entry_links_root=root/'state', cover_root=root/'covers',
                    candidate_root=root/'generated'))
                with closing(app.state.http_transport):
                    app.state.web_contract.followups.stop()
                    try:
                        results.append(asyncio.run(scenario(app, PreviewCache(cache_for(app.state.web_contract)))))
                    finally:
                        app.state.web_contract.stop_background_jobs()
        self.assertEqual(*results)

    @staticmethod
    def client(app):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('127.0.0.1', 64000)),
                                 base_url='http://test')

    def test_image_validators_use_complete_values_and_get_head_return_the_same_metadata(self):
        async def run(app, _cache):
            url = '/jav-image?code=PCHX-701&image=0'
            blob = b'\xff\xd8\xffsample'
            tag = '"' + hashlib.sha256(blob).hexdigest()[:32] + '"'
            async with self.client(app) as client:
                self.assertEqual((await client.get(url)).status_code, 401)
                client.headers['X-Token'] = 'fixture'
                with patch('peach.web_jav_detail.jav_image', return_value=(blob, 60)):
                    first, head = await client.get(url), await client.head(url)
                    self.assertEqual(first.content, blob)
                    self.assertEqual(head.content, b'')
                    for response in (first, head):
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.headers['content-length'], str(len(blob)))
                        self.assertEqual(response.headers['content-type'], 'image/jpeg')
                        self.assertEqual(response.headers['etag'], tag)
                    for condition, expected in [(tag, 304), ('*', 304), ('"other", W/' + tag, 304),
                                                (tag + '-other', 200), ('"other"', 200)]:
                        result = await client.get(url, headers={'If-None-Match':condition})
                        self.assertEqual(result.status_code, expected, condition)
                        self.assertEqual(result.content, b'' if expected == 304 else blob)
                with patch('peach.web_jav_detail.jav_image', return_value=(b'<html>not available</html>', 60)):
                    missing = await client.get(url)
                    self.assertEqual((missing.status_code, missing.headers['cache-control']), (404, 'no-store'))
            return tag
        self.compare(run)
        self.assertTrue(self.spy.preview_image.called)

    def test_changing_the_origin_keeps_a_stable_ref_but_does_not_reuse_the_previous_video(self):
        async def run(app, cache):
            bodies = [b'\x00\x00\x00\x18ftypisom' + b'A' * 87, b'\x00\x00\x00\x18ftypisom' + b'B' * 87]
            opened = []
            def fetch(_client, method, target, **_kwargs):
                body = bodies[len(opened)]
                response = httpx.Response(200, headers={'content-type':'application/octet-stream',
                    'content-length':str(len(body))}, request=httpx.Request(method, target.url), stream=httpx.ByteStream(body))
                opened.append(response)
                return response
            async with self.client(app) as client:
                with patch('peach.preview_transport.open_preview_upstream', side_effect=fetch):
                    keys = []
                    for i, body in enumerate(bodies):
                        ref = cache.register('PCHX-701', f'https://cdn.example/video{i}.mp4', identity='video',
                                             playlist=False, media_type='video/mp4')
                        keys.append(ref)
                        url = '/jav-preview/PCHX-701/' + ref
                        if not i:
                            self.assertEqual((await client.get(url)).status_code, 401)
                            client.headers['X-Token'] = 'fixture'
                        answer = await client.get(url)
                        self.assertEqual((answer.status_code, answer.content), (200, body))
                        head = await client.head(url)
                        self.assertEqual((head.status_code, head.content), (200, b''))
                        part = await client.get(url, headers={'Range': 'bytes=15-30'})
                        self.assertEqual((part.status_code, part.content), (206, body[15:31]))
                        self.assertEqual(part.headers['content-range'], f'bytes 15-30/{len(body)}')
                    self.assertEqual(keys[0], keys[1])
                    self.assertEqual(len(opened), 2)
                    self.assertTrue(all(response.is_closed for response in opened))
                    return keys
        self.compare(run)
        self.assertTrue(self.spy.preview_mp4.called)

    def test_body_keys_bind_every_changed_url_to_its_code_and_exact_version(self):
        from peach.preview_cache import media_key
        async def run(_app, cache):
            events = []
            for i in range(512):
                code = f'PCHX-{i:03d}'
                first = f'https://cdn.example/sample/{i}.mp4?generation=1'
                second = f'https://cdn.example/sample/{i}.mp4?generation=2'
                key = hashlib.sha256(first.encode()).hexdigest()
                self.assertEqual(media_key(code,key,first),f'preview:{code}:{key}')
                self.assertNotEqual(media_key(code,key,first),media_key(code,key,second))
                self.assertNotEqual(media_key(code,key,first),media_key('OTHER-001',key,first))
                primary, legacy = cache._source_paths(code,key)
                self.assertEqual(cache._source_paths(code,key+'.m3u8'),(primary,legacy))
                events.append((primary.relative_to(cache.cache.root),media_key(code,key,second)))
            url='https://cdn.example/one.mp4'
            key = cache.register('PCHX-012',url,playlist=False)
            with self.assertRaises((ValueError,OSError)):
                cache.source('PCHX-013', key)
            return events
        self.compare(run)
        self.assertTrue(self.spy.preview_ref.called)

    def test_bad_metadata_is_unavailable_without_using_a_different_legacy_record(self):
        async def run(app, cache):
            ref = cache.register('PCHX-701', 'https://cdn.example/video.mp4', playlist=False)
            compact, legacy = cache._source_paths('PCHX-701', ref)
            legacy.parent.mkdir(parents=True)
            legacy.write_text(json.dumps({'url': 'https://cdn.example/old.mp4', 'playlist': False}))
            async with self.client(app) as client:
                client.headers['X-Token'] = 'fixture'
                with patch('peach.preview_transport.open_preview_upstream') as source:
                    for content in ['[]', '{}', '{', '{"playlist":"yes","url":"https://cdn.example/file"}']:
                        compact.write_text(content)
                        got = await client.get('/jav-preview/PCHX-701/' + ref)
                        self.assertEqual((got.status_code, got.headers['cache-control']), (404, 'no-store'))
                    source.assert_not_called()
            return ref
        self.compare(run)
        self.assertTrue(self.spy.preview_source.called)

    def test_cached_full_and_partial_files_use_the_reader_and_keep_the_original_byte_offsets(self):
        from peach import streaming
        async def run(app, cache):
            output = []
            async with self.client(app) as client:
                client.headers['X-Token'] = 'fixture'
                for subset in (True, False):
                    address = 'https://cdn.example/part.mp4' if subset else 'https://cdn.example/whole.mp4'
                    ref = cache.register('PCHX-701', address, playlist=False, media_type='video/mp4')
                    url = '/jav-preview/PCHX-701/' + ref
                    headers = {'Range':'bytes=2-5'}
                    body = b"2345" if subset else b"0123456789"
                    info = {'content-type':'video/mp4', 'content-length':str(len(body))}
                    if subset:
                        info['content-range'] = 'bytes 2-5/10'
                    source = httpx.Response(206 if subset else 200, headers=info,stream=httpx.ByteStream(body))
                    with patch('peach.preview_transport.open_preview_upstream',return_value=source) as remote:
                        first = await client.get(url, headers=headers if subset else {})
                        self.assertEqual(first.content,body)
                        self.assertTrue(source.is_closed)
                        if native_stream.extension() is self.spy:
                            self.spy.Reader.reset_mock()
                            with patch.object(streaming._FileBody,'_open_file',side_effect=AssertionError('legacy body')):
                                again = await client.get(url, headers=headers)
                            self.assertTrue(self.spy.Reader.called)
                        else:
                            again = await client.get(url,headers=headers)
                        self.assertEqual((again.status_code,again.content),(206,b'2345'))
                        self.assertEqual(again.headers['content-range'],'bytes 2-5/10')
                        self.assertEqual(int(again.headers['content-length']),4)
                        head=await client.head(url,headers=headers)
                        self.assertEqual((head.status_code,head.content),(206,b''))
                        self.assertEqual(head.headers['content-range'],'bytes 2-5/10')
                        remote.assert_called_once()
                        output.append(again.content)
            return output
        self.compare(run)

    def test_playlist_body_and_child_references_stay_local_across_restarts(self):
        async def run(_app, cache):
            code = 'PCHX-701'
            parent = cache.register(code, 'https://cdn.example/master.m3u8')
            child = b'#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:9,\nmedia.ts\n#EXT-X-ENDLIST\n'
            download = Mock(return_value=child)
            rendered = cache.playlist(code, parent, download)
            self.assertEqual(PreviewCache(cache.cache).playlist(code, parent, download), rendered)
            download.assert_called_once()
            self.assertNotIn(b'cdn.example', rendered)
            self.assertIn(b'/jav-preview/PCHX-701/', rendered)
            for i, body in enumerate([b'#EXTM3UX\n', b'\xff', b'#EXTM3U\n' + b' ' * 1024 * 1024]):
                bad = cache.register(code, f'https://cdn.example/bad{i}.m3u8')
                with self.assertRaises(ValueError):
                    cache.playlist(code, bad, lambda _, sample=body: sample)
            return rendered
        self.compare(run)
        self.assertTrue(self.spy.preview_playlist_valid.called)


class OriginalClip(unittest.TestCase):
    @desktop_playback
    def test_sample_image_and_twelve_second_preview_seek_then_close(self):
        from tests.test_web_e2e import offline_attempts
        server, movie = playback_sample(self, subtitles=False)
        pages = clip_pages()
        with catalog_server(pages, installer=install_clip) as paths:
            server.visit('work-clip', released=movie)
        self.assertEqual(paths, list(pages))
        self.assertEqual(offline_attempts((server.root/'serve.log').read_text('utf-8'), server.proxy), [])
