"""只在隔离浏览器子进程中把资料请求送到本轮的回环替身。"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import threading
from unittest.mock import patch
from urllib.parse import urlsplit
import urllib.request


def install_held_probe(_port):
    """让第一个播放计划停在真实子进程已登记、尚未取回结果的时刻。"""
    import time
    from peach.streaming import StreamSessionRegistry

    marker = Path(os.environ['PEACH_DATA_ROOT']).parent / 'probe-registered'
    register = StreamSessionRegistry.register_process

    def held(self, session, process):
        accepted = register(self, session, process)
        if accepted and session and not marker.exists():
            marker.write_text(type(process).__name__, encoding='utf-8')
            deadline = time.monotonic() + 20
            while not self.is_cancelled(session) and time.monotonic() < deadline:
                time.sleep(0.01)
        return accepted

    StreamSessionRegistry.register_process = held


def install_dmm(port):
    import json
    import re
    from peach import web_feeds
    from peach.http import HttpResponse

    class Transport:
        def __call__(self, request, timeout, limit):
            if request.method != "POST" or request.url != "https://api.video.dmm.co.jp/graphql":
                raise AssertionError('unexpected catalog request')
            body = json.loads(request.body)
            query, values = body['query'], body['variables']
            if 'query PeachCatalog(' in query:
                if values['limit'] != 24 or values['filter']:
                    raise AssertionError('unexpected filter')
                path = '/catalog/' + str(values['offset'])
            elif 'query PeachCatalogDetails' in query:
                keys = re.findall(r'ppvContent\(id: "([A-Za-z0-9_]+)"\)', query)
                path = '/details/' + ','.join(keys)
            else:
                raise AssertionError('unexpected query')
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f'http://127.0.0.1:{port}' + path, timeout=min(timeout, 5)) as response:
                return HttpResponse(response.status, {}, response.read(limit), request.url)

        def close(self):
            pass

    import io
    import httpx
    from PIL import Image
    from peach import routes_media

    def picture(_client, method, target, **_kwargs):
        if not re.fullmatch(r'https://pics\.dmm\.co\.jp/digital/video/([a-z0-9_]+)/\1pl\.jpg', target.url):
            raise AssertionError('unexpected catalog picture')
        buffer = io.BytesIO()
        Image.new("RGB", (640, 360), (74, 122, 154)).save(buffer, format='JPEG')
        blob = buffer.getvalue()
        return httpx.Response(200, headers={'content-type':'image/jpeg', 'content-length':str(len(blob))},
                              stream=httpx.ByteStream(blob if method == 'GET' else b''),
                              request=httpx.Request(method, target.url))

    routes_media.open_upstream = picture
    web_feeds._transport = lambda _: Transport()


def install_discovery(port):
    import json
    from urllib.parse import urlencode
    from peach.javdb_public import PUBLIC_API
    from peach import jav_discovery_metadata as meta

    def read(path, query=None):
        address = f'http://127.0.0.1:{port}' + path
        if query:
            address += '?' + urlencode(query)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(address, timeout=5) as response:
            return json.loads(response.read(2 * 1024 * 1024))

    def unexpected(*_args, **_kwargs):
        raise AssertionError('source evidence missing')

    PUBLIC_API._json = read
    meta.official_movie = unexpected


def install_resources(port):
    import json
    from peach import magnet_chain
    install_detail(port)

    def read(source):
        def collect(_self, code):
            if code != '259LUXU-891':
                raise AssertionError('unexpected public code')
            address = f'http://127.0.0.1:{port}/public/{source.key}'
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(address, timeout=5) as response:
                data = json.loads(response.read(65536))
            values = []
            for row in data:
                item = magnet_chain._normalise(row, source, code)
                if item:
                    values.append(item)
            return values
        return collect

    for source in magnet_chain.CHAIN[:4]:
        setattr(magnet_chain.Fetcher, source.key, read(source))


def install_detail(port):
    from peach import jav_official_preview as preview
    install_discovery(port)
    preview.dmm_preview = lambda *_: ''
    preview.javdb_preview = lambda *_: ''
    preview.prestige_preview = lambda *_: ''


def trace_native(*names):
    """仅在临时服务内核对发布扩展，留存已返回的函数名，不记入参或返回值。"""
    from peach import native_stream

    module = native_stream.extension()
    release = Path(__file__).resolve().parents[2] / "target" / "release"
    if module is None or Path(module.__file__).resolve().parent != release:
        raise AssertionError("expected this worktree's release extension")
    path = Path(os.environ["PEACH_DATA_ROOT"]) / "native-calls"

    def traced(name, invoke):
        def call(*args, **kwargs):
            result = invoke(*args, **kwargs)
            with path.open("a", encoding="utf8") as log:
                log.write(name + "\n")
            return result
        return call

    for name in names:
        setattr(module, name, traced(name, getattr(module, name)))


def native_calls(data):
    return (data / "native-calls").read_text(encoding="utf8").splitlines()


def install_ai(_port):
    """替换模型目录、推理和余额上游，原始 HTTP、凭据存储和审核流程在临时服务中运行。"""
    from peach import ai_usage, web_ai_library as library
    from peach.ai_inference import InferenceResult

    trace_native("ai_access", "ai_provider", "ai_attachment", "ai_filters")

    def models(_client, protocol, key, **_options):
        if (protocol, key) != ("deepseek", "offline-fixture-key"):
            raise AssertionError("unexpected model list request")
        return [{"id": "deepseek-flash", "label": "Offline model"}]

    def verify(client, protocol, model, key, **options):
        if model != models(client, protocol, key, **options)[0]["id"]:
            raise AssertionError("unexpected model")
        return model

    def infer(client, protocol, model, key, *, text, schema, image, **options):
        verify(client, protocol, model, key)
        if image is not None or "attachment_text" in text:
            raise AssertionError("unexpected media")
        if "查找示例" in text:
            data = {"task": "search", "q": "fourthmovie", "items": [{"id": 99}]}
        elif "sample" in text and "answer" in schema["properties"]:
            data = {"answer": "离线摘要已生成"}
        else:
            raise AssertionError("unexpected inference")
        with (Path(os.environ["PEACH_DATA_ROOT"]) / "ai-requests").open("a", encoding="utf8") as log:
            log.write("inference\n")
        return InferenceResult(model, data)

    def balance(_state, record):
        if record is None:
            return {"kind": "unconfigured"}
        return {"kind": "balance", "balances": [{"currency": "CNY", "amount": "2.00"}]}
    ai_usage._deepseek_balance = balance
    library.list_models = models
    library.verify_model = verify
    library.infer = infer


def install_service(_port):
    trace_native("service_bind", "service_ready", "service_route", "service_order", "service_proxy")


def install_browser(port):
    from peach import jav_editions, routes_jav_browser

    install_test_downloads(port)
    jav_editions.EditionProbe = lambda *_: None
    routes_jav_browser.public_userscript_version = lambda _: None
    trace_native("browser_pair", "browser_source")


def install_account_controls(_port):
    from peach import api, web_downloads, downloads_pikpak as pik, downloads_clouddrive as cloud
    from peach import downloads_local_detection as detection

    build = web_downloads.build_download_service

    class Confirmation:
        state = "idle"

        def available(self):
            return True

        def status(self):
            return {"state": self.state, "message": ""}

        def start(self):
            self.state = "waiting"
            return self.status()

        def cancel(self):
            self.state = "cancelled"
            return self.status()

        def close(self):
            self.cancel()

    class Memory:
        current = False

        def revision(self, _name):
            return None

        def save(self, name, values):
            if values != {"example": True}:
                raise AssertionError("unexpected value")
            self.current = True

        def clear(self, name):
            self.current = False

        def describe(self, name):
            return {"fields": []}

        def load(self, name):
            return None

    memory = Memory()

    def create(**options):
        options["push_discovery"].declared_roots["pikpak"] = ["P:/Example"]
        service = build(**options)
        service.credentials = memory
        service.pikpak_browser = Confirmation()
        service.channel_catalog = lambda: {"providers": [], "problems": []}
        return service

    def confirm(_load, user, _value, *, remember, persist, **_kwargs):
        if user != "Lake Example" or remember:
            raise AssertionError("unexpected form")
        persist({"example": True})

    def summary(_values):
        return {"logged_in": memory.current, "username": "Lake Example" if memory.current else "",
                "remember": False, "method": "password"}

    api.build_download_service = web_downloads.build_download_service = create
    detection.detect = lambda _client: {"found": False, "address": "", "save_path": "", "username": ""}
    cloud.local_address = lambda **_options: ""
    pik.login = confirm
    pik.account = summary


def install_access(_port):
    trace_native("access_login", "access_lifetime", "access_session", "access_revoke", "access_sessions",
                 "access_tutorial")


def install_backups(_port):
    trace_native("backup_plan", "backup_retention", "backup_history", "backup_name")


def install_diagnostics(_port):
    from peach import diagnostic_exports, error_reporting, routes_feedback

    trace_native("diag_access", "diag_client", "diag_codes", "diag_edit_ignored", "diag_export", "diag_fits", "diag_group",
                 "diag_retain", "diag_severity", "write_feedback")
    routes_feedback.dsn = lambda: ""
    routes_feedback.feedback_r2.destination = lambda: None
    original = diagnostic_exports.DiagnosticExports._produce
    first = True

    def produce(self, identity, cancelled, write):
        nonlocal first
        if first:
            first = False
            if not cancelled.wait(30):
                raise AssertionError("no diagnostic cancellation")
        return original(self, identity, cancelled, write)

    diagnostic_exports.DiagnosticExports._produce = produce
    path = Path(os.environ["PEACH_DATA_ROOT"]) / "logs" / "tray.log"
    error_reporting.log_directories = lambda: [path.parent]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('status=503 ticket=private-fixture https://private.invalid/sample\n', encoding="utf8")


def install_pages(_port):
    trace_native("pages_shell", "pages_redirect", "pages_bundle", "pages_asset")


def install_landing(_port):
    from contextlib import nullcontext
    from peach import api, web_downloads, downloads as dl, downloads_qbittorrent as qb, download_postprocess as post

    build = web_downloads.build_download_service
    dl.POLL_DELAYS = (0.15, 0.25, 0.5)
    dl.LANDING_GRACE = 0.15

    def create(**options):
        service = build(**options)
        target = "E:/Queue"
        roots = service.landing.declared_roots["local"]
        root, = roots
        ready = set()

        class Local:
            def torrent(self, key):
                if key not in ready:
                    return None
                with service.store.database.read_connection() as conn:
                    size = conn.execute("SELECT size FROM asset WHERE id=1").fetchone()[0]
                return dict(hash=key, name="Original", progress=1.0, amount_left=0, size=size,
                            state="uploading", save_path=target, content_path="e:/queue/PCHX-702.mp4")

            def add(self, magnet, folder):
                if folder != target or magnet.info_hash not in {"3"*40, "4"*40}:
                    raise AssertionError('unexpected fixture')
                ready.add(magnet.info_hash)

        remote = qb.QbittorrentProvider("", "", "")
        client = Local()
        remote.client = lambda: nullcontext(client)
        service.providers = lambda _key: remote
        service.channel_catalog = lambda: {"providers": [
            {"key": "qbittorrent", "kind": "local", "label": "qBittorrent", "configured": True,
             "can_cancel": True, "root": root, "target": target, "local_root": target}], "problems": []}

        def no_ingest(*_args, **_kwargs):
            raise AssertionError("the fixture already has an asset")

        service.landing.ingest = no_ingest
        return service

    post._collect = lambda *_args, **_kwargs: {"candidates": 0}
    api.build_download_service = web_downloads.build_download_service = create


def install_desktop(_port):
    from peach import automatic_updates

    class Managed(automatic_updates.AutomaticUpdates):
        def __init__(self, root, *, available):
            super().__init__(root, available=True)

        def start(self):
            pass  # 只验收设置读写，不启动联网检查。

    trace_native("desktop_settings")
    automatic_updates.AutomaticUpdates = Managed


def install_test_downloads(_port):
    from peach import api, web_downloads, downloads_clouddrive as cloud
    from peach import downloads_local_detection as detection, downloads_qbittorrent as qb

    from peach import storage_external_cache

    # 测试下载器没有本机外部缓存盘。
    storage_external_cache.read = lambda _config: {"configured": False}
    build = web_downloads.build_download_service

    def refuse(_key):
        raise AssertionError("no transfers allowed")

    def create(**options):
        roots = options["push_discovery"].declared_roots
        roots["115"] = ["M:/Cloud"]
        service = build(**options)
        service.providers = refuse
        service.channel_catalog = lambda: {"providers": [], "problems": []}
        return service

    def read_qb(address, username, password):
        if address != "http://127.0.0.1:64011" or username or password:
            raise AssertionError("unexpected local client")
        return {"ok": True, "version": "Fixture 4.2", "save_path": "B:/Movies",
                "webapi_version": "2.8", "problems": []}

    def inspect(address, token, target, *, hints):
        if address != "http://127.0.0.1:64012":
            raise AssertionError("unexpected cloud client")
        report = cloud.empty_report(address)
        if not target:
            report["suggested_target"] = {"path": "/Library/Incoming", "exists": False}
        return report

    def create_folder(address, token, path, *, hints):
        if path != "/Library/Incoming":
            raise AssertionError("unexpected folder")
        report = inspect(address, token, path, hints=hints)
        report["folder"] = {"path": path, "exists": True, "can_offline": True}
        return report

    api.build_download_service = web_downloads.build_download_service = create
    web_downloads._browser_login = lambda _service: None
    cloud.local_address = lambda **kwargs: "http://127.0.0.1:64012"
    cloud.public_info = lambda _address: None
    cloud.check = inspect
    cloud.create_folder = create_folder
    qb.check = read_qb
    detection.detect = lambda key: {"found": key == "qbittorrent", "address": "http://127.0.0.1:64011",
                                    "username": "", "save_path": "B:/Movies", "rpc_enabled": None}


def install_download_channel(_port):
    from peach import api, downloads as dl, web_downloads
    original=web_downloads.build_download_service
    class Offline:
        def submit(self,magnet,target):
            if target!='/fixture/archive' or magnet.info_hash!='1'*40:
                raise AssertionError('unexpected simulated request')
            return dl.RemoteStatus(dl.RUNNING,'demo','SSIS-950C.mp4')
        def status(self,task):
            return dl.RemoteStatus(dl.RUNNING,'demo','SSIS-950C.mp4',0.5)
        def cancel(self,task):
            if task.info_hash!='1'*40:
                raise AssertionError('wrong simulated request')
    def create(**options):
        service=original(**options)
        service.clock=lambda:1800000000.0
        service.providers=lambda _key:Offline()
        service.channel_catalog=lambda:dict(providers=[dict(key='115',kind='cloud',label='Lake Archive',
                    target='/fixture/archive',configured=True,can_cancel=True)],problems=[])
        service.after_ingest=lambda task: service.store.postprocess(
            task.id,dl.POSTPROCESS_COMPLETE,finished=dl.iso(service.clock()))
        return service
    api.build_download_service=web_downloads.build_download_service=create


def install_indexer(_port):
    import httpx
    from peach import web_resource_search as resources, resource_search as api

    def local_results(*args,**kwargs):
        return dict(ok=True, complete=True, items=[], warnings=[], trace=[], next_sources=[],
                    reference_only=[], unfetched_sources=[], connection_checks=[])

    def answer(request):
        if request.url.host!='fixture.test' or request.url.path!='/api':
            raise AssertionError('unexpected index request')
        if request.url.params['t']=='caps':
            return httpx.Response(200,text='<caps><limits max="25"/><searching><search available="yes" supportedParams="q"/></searching></caps>')
        query=request.url.params['q']
        if query=='SSIS-950C':
            labels=['SSIS-950C Full 1080p','SSIS-950 4K','TEST-917 SSIS-950C']
        elif query=='1234567':
            labels=['FC2-PPV-1234567 Full 720p','FC2-PPV-1234568']
        else:
            raise AssertionError('unexpected query')
        parts=[]
        for index,title in enumerate(labels):
            parts.append(f'<item><title>{title}</title><size>2820864123</size>'
                         f'<torznab:attr name="magneturl" value="magnet:?xt=urn:btih:{index+1:040x}"/>'
                         '<torznab:attr name="seeders" value="12"/><torznab:attr name="peers" value="15"/></item>')
        return httpx.Response(200,text='<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'+''.join(parts)+'</channel></rss>')
    resources.direct_search=local_results
    resources._SEARCH=api.Search(transport=httpx.MockTransport(answer))


def install_new_titles(_port):
    from peach import web_wants, web_feeds
    web_wants.start_scrape=lambda *_a,**_kw:None
    web_wants.start_search=lambda *_a,**_kw:None
    def forbidden(*args,**kwargs):
        raise AssertionError('unexpected subscription request')
    web_feeds._transport=forbidden


def install_subscription_search(_port):
    from peach import web_feeds as feeds_view
    def search(_app,url,*,timeout=20):
        if not url.startswith('https://javdb.com/search?f=actor&q=Lake'):
            raise AssertionError('unexpected subscription search')
        def card(site_id,name):
            return (f'<div class="box actor-box"><a href="/actors/{site_id}" title="{name}">'
                    f'<strong>{name}</strong></a></div>')
        return card('Lake1','Lake Studio')+card('Lake1','Lake Studio')+card('Land8','Another Name')
    def catalogue(_app,terms,*,prefix=False,timeout=20):
        if 'Lake Studio' not in terms:
            raise AssertionError('unknown name')
        return {'71001':'Lake Studio'}
    def unexpected(*args,**kwargs):
        raise AssertionError('unexpected connection')
    feeds_view._search_javdb=search
    feeds_view._search_dmm_actresses=catalogue
    feeds_view.fetch_new_sources=lambda *_args,**_kw:None
    feeds_view._transport=unexpected


def install_news(_port):
    from peach import web_feeds, web_wants
    from peach.http import HttpResponse

    def row(identity, code):
        return (
            '<a href="/v/' + identity + '" class="box" title="catalogue">'
            '<div class="video-title"><strong>' + code + "</strong> TEST-999 reference</div>"
            '<div class="meta">2023-08-22</div></a>'
        )

    def fetch(_transport, url, *, etag=None, last_modified=None):
        if etag:
            return HttpResponse(304, {}, b"", url)
        if url.endswith("/actors/Lake1"):
            html = '<a href="/v/incomplete" class="box"><div>missing</div></a>'
            html += "".join(
                row(key, number)
                for key, number in [
                    ("Alpha", "SSIS-950C"),
                    ("Beta", "ABP-123A"),
                    ("Gamma", "MCSR-640-02"),
                    ("Single", "TEST-0700"),
                    ("Single", "TEST-0700"),
                    ("Mixed", "TEST-0100"),
                    ("Mixed", "TEST-0101"),
                ]
            )
        elif url.endswith("/actors/Hill2"):
            html = row("Dated", "092415_001") + row("Other", "092415-001") + row("Duplicate", "SSIS-950C")
        else:
            raise AssertionError("unrequested subscription")
        return HttpResponse(200, {"ETag": 'W/"client-fixture"'}, html.encode(), url)

    def request(req, timeout, limit):
        import json
        import re
        from peach.sources.dmm import ACTRESS_WORKS_QUERY

        if req.method != "POST" or req.url != "https://api.video.dmm.co.jp/graphql":
            raise AssertionError("unrequested provider")
        body = json.loads(req.body)
        query, values = body["query"], body["variables"]
        products = {
            "ssis00950c": "SSIS-950C",
            "ssis00950": "SSIS-950",
            "h_068mxdlp00343": "MXDLP-0343",
            "mide00001": None,
        }
        if query == ACTRESS_WORKS_QUERY:
            if values["filter"] != {"actressIds": {"ids": [{"id": "1061586"}]}} or values["offset"]:
                raise AssertionError("wrong page or performer")
            rows = [
                {
                    "id": cid,
                    "title": "TEST-999 reference",
                    "deliveryStartAt": "2023-07-12T00:00:00+09:00",
                    "actresses": [{"id": "1061586", "name": "Creek Editions"}],
                }
                for cid in products
            ]
            info = {"totalCount": len(rows), "hasNext": False}
            data = {"legacySearchPPV": {"result": {"pageInfo": info, "contents": rows}}}
        elif "query PeachMakerCodes" in query:
            ids = re.findall(r'ppvContent\(id: "([A-Za-z0-9_]+)"\)', query)
            if ids != list(products):
                raise AssertionError("unexpected content identifiers")
            data = {f"a{i}": {"id": cid, "makerContentId": products[cid]} for i, cid in enumerate(ids)}
        else:
            raise AssertionError("unexpected operation")
        return HttpResponse(200, {}, json.dumps({"data": data}).encode(), req.url)

    web_feeds._transport = lambda _app: request
    web_feeds.fetch = fetch
    web_feeds._plan_followups = lambda *args, **kwargs: ([], False)
    web_wants.start_scrape = lambda *args, **kwargs: None
    web_wants.start_search = lambda *args, **kwargs: None


def install_cycle(_port):
    from peach import web_follow
    from peach.follow_sources import SourceFetch
    class Fixture:
        def fetch(self,ref,**kwargs):
            if ref not in ('cycle0','cycle1') or kwargs.get('page')!=0:
                raise AssertionError('unexpected selection')
            return SourceFetch(provider='iwara',ref=ref,request_url='https://example.invalid/sample',
                              semantics='work',not_modified=True)
    web_follow.build_connector=lambda *args,**kwargs:Fixture()


def install_authors(_port):
    from peach import web_follow
    web_follow.tag_suggestions = lambda *_a, **_kw: ()


def install_post(port):
    import io
    import httpx
    from PIL import Image
    import subprocess
    from types import SimpleNamespace
    from peach import routes_media, follow_assets, follow_covers
    def forbidden(*_args, **_kwargs):
        raise OSError('remote ffmpeg input disabled')
    follow_covers.subprocess=SimpleNamespace(run=forbidden,TimeoutExpired=subprocess.TimeoutExpired,
                                            CREATE_NO_WINDOW=getattr(subprocess,'CREATE_NO_WINDOW',0))
    from peach.config import GENERATED_DIR
    source = follow_assets.cache_path(GENERATED_DIR / follow_assets.ROOT_NAME, 'icons', 'fanbox')
    source.parent.mkdir(parents=True,exist_ok=True)
    if not source.exists():
        Image.new('RGB',(48,48),(246,145,60)).save(source,format='PNG')

    def transport(_client, method, target, **kwargs):
        if method not in ('GET','HEAD'):
            raise AssertionError('unexpected method')
        if target.url == 'https://downloads.fanbox.cc/videos/post/9001/clip.mp4':
            clip = Path(os.environ['PEACH_DATA_ROOT']).resolve().parent / 'Fourth/fourthmovie.mp4'
            body = clip.read_bytes()
            content = 'video/mp4'
        else:
            choices={'lake':((480,320),(52,129,183)), 'hill':((720,405),(92,164,81))}
            name=next((key for key in choices if target.url==f'https://downloads.fanbox.cc/images/post/9001/{key}.jpg'),None)
            if not name:
                raise AssertionError('unexpected image')
            buffer=io.BytesIO()
            Image.new('RGB', *choices[name]).save(buffer,format='JPEG')
            body=buffer.getvalue()
            content='image/jpeg'
        return httpx.Response(200, headers={'content-length':str(len(body)), 'content-type':content,
                              'accept-ranges':'bytes'},stream=httpx.ByteStream(body if method=='GET' else b''),
                              request=httpx.Request(method,target.url))
    routes_media.open_upstream = transport


def install_clip(port):
    import io
    import httpx
    from PIL import Image
    from peach import jav_official_preview as preview, preview_transport
    from peach.http import HttpResponse
    from peach.javdb_public import PUBLIC_API

    install_detail(port)
    video_url = 'https://cdn.example/fixture.mp4'
    root = Path(os.environ['PEACH_DATA_ROOT']).resolve()
    clip = root.parent / 'Fourth/fourthmovie.mp4'

    def picture(url, *, limit, image=False, **_kwargs):
        if not image or url not in ('https://tp.spfcas.com/demo-1.jpg', 'https://tp.spfcas.com/demo-2.jpg'):
            raise AssertionError('unexpected picture')
        output = io.BytesIO()
        art = Image.new('RGB', (640, 360), (62, 110, 137) if url.endswith('1.jpg') else (94, 144, 102))
        art.save(output, format='JPEG')
        return HttpResponse(200, {}, output.getvalue(), url)

    def upstream(_client, method, target, *, incoming, secrets_root):
        if target.url != video_url or method not in {'GET', 'HEAD'}:
            raise AssertionError('unexpected preview')
        body = clip.read_bytes()
        headers = {'content-length': str(len(body)), 'content-type':'video/mp4', 'accept-ranges':'bytes'}
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(body if method == 'GET' else b''),
                              request=httpx.Request(method, video_url))

    PUBLIC_API._get = picture
    preview.dmm_preview = lambda *_: video_url
    preview_transport.open_preview_upstream = upstream


def install_catalog(port):
    from peach import library_processing
    from peach.http import HttpResponse

    class Transport:
        def __call__(self, request, timeout, limit):
            url = urlsplit(request.url)
            if request.method != 'GET' or url.hostname != 'www.avbase.net' or url.path != '/works':
                raise AssertionError('unexpected source')
            address = f'http://127.0.0.1:{port}/works?{url.query}'
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(address, timeout=min(timeout, 5)) as response:
                return HttpResponse(response.status, {}, response.read(limit), request.url)

        def close(self):
            pass

    original = library_processing.process_library

    def collect(*args, **kwargs):
        return original(*args, **{**kwargs, 'route_overrides': {'amateur': ('avbase',)}})

    library_processing.process_library = collect
    library_processing.SourceBudget.transport = lambda *_args, **_kwargs: Transport()


@contextmanager
def catalog_server(pages, *, installer=install_catalog):
    from tests import test_web_e2e

    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            data = pages.get(self.path)
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, _format, *_args):
            pass

    offline = test_web_e2e.offline_environment

    def isolated(root, proxy, **options):
        env = offline(root, proxy, **options)
        env['PYTHONPATH'] += os.pathsep + str(Path(__file__).resolve().parents[1])
        site = root / 'offline-site' / 'sitecustomize.py'
        with site.open('a', encoding='utf-8') as script:
            script.write(f'\nfrom support.native_release import {installer.__name__}\n{installer.__name__}({server.server_port})\n')
        return env

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(test_web_e2e, 'offline_environment', isolated):
                yield paths
        finally:
            server.shutdown()
            thread.join(timeout=5)
            if thread.is_alive():
                raise AssertionError('test catalog did not stop')
