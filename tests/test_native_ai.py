"""用独立合成账本回放助手的模型选择、附加输入、停用和人工确认。"""
import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
from random import Random
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import httpx
from PIL import Image

from peach import native_stream, routes_api, web_ai_attachment, web_ai_custom_tasks, web_ai_help, web_ai_library, web_ai_search, web_ai_timeline
from peach.ai_inference import InferenceResult
from peach.user_messages import UserValueError
from support.conditions import desktop_playback
from support.native_release import catalog_server, install_ai, native_calls
from support.native_stream import playback_module, playback_sample
from tests import test_ai_library as api

BASE = "/api/ai-library"
LOCAL = "https://127.0.0.1"
HEADERS = {"origin": LOCAL, "sec-fetch-site": "same-origin"}
TASK = {"name": "Brief", "prompt": "Summarize the selected note.",
        "connection": {"provider": "deepseek", "model": "deepseek-flash", "effort": "none"}}
QUESTION = {"assistant": True, "query": "DEMO-001", "scope": "library"}
TRANSLATE = {"task": "translate", "language": "zh-TW", "provider": "deepseek"}
ANSWER = InferenceResult("fixture-model", {"answer": "Done"})
TRANSLATED = InferenceResult("fixture-model", {"title": "讀者", "summary": "閱讀"})


@contextmanager
def library(native):
    fixture = api.AILibraryTests()
    with patch.object(native_stream, "extension", return_value=native):
        try:
            fixture.setUp()
            app = FastAPI()
            app.state = fixture.state
            app.dependency_overrides[routes_api.require_auth] = lambda: {}
            app.include_router(routes_api.router)
            with TestClient(app, client=("127.0.0.1", 50000), base_url=LOCAL, headers=HEADERS) as client:
                yield fixture, client
        finally:
            fixture.doCleanups()


class AssistantContract(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def test_all_routes_require_private_same_origin_access_even_for_an_authenticated_session(self):
        manifest = Path(__file__).resolve().parents[1] / "docs/dev/NATIVE_ROUTES.tsv"
        expected = [row.split("\t")[1:3] for row in manifest.read_text("utf8").splitlines() if row.startswith("ai\t")]
        routes = [[method, route.path] for route in routes_api.router.routes if route.path.startswith(BASE + "/")
                  for method in route.methods]
        self.assertEqual(sorted(routes), sorted(expected))
        self.assertEqual(len(routes), 23)
        with library(self.module) as (app, client), patch.object(web_ai_library, "infer") as send:
            for method, path in routes:
                for headers in ({"sec-fetch-site": "cross-site"}, {"x-forwarded-host": "public.example"}):
                    with self.subTest(path=path, method=method, headers=headers):
                        reply = client.request(method, path.replace("{asset_id}", "1"), headers=headers,
                                               params={"q": "sample", "provider": "deepseek"}, json={})
                        self.assertEqual(reply.status_code, 403, reply.text)
                        self.assertNotIn("fixture-key", reply.text)
            send.assert_not_called()
            self.assertEqual(web_ai_library.detail(app.contract, 1)["translations"], [])

    def test_original_search_custom_task_and_review_agree_on_two_libraries(self):
        spy = Mock(wraps=self.module)
        snapshots = []
        for engine in (None, spy):
            filters = {"q": "DEMO-001", "year": "2024,2024,x", "state": "later,unknown,later",
                       "releaseFrom": "2024-02-29", "releaseTo": "2023-02-29", "outside": "not public",
                       "sort": "rating", "items": [{"id": 2}]}
            with library(engine) as (app, client), patch.object(
                web_ai_library, "infer", side_effect=[InferenceResult("demo", filters), ANSWER, TRANSLATED],
            ) as send:
                task = client.post(BASE + "/custom-tasks", json=TASK).json()
                plan = client.post(BASE + "/search-plan", json={**QUESTION, "previous_filters": filters})
                result = client.post(BASE + "/custom-tasks/run", json={"id": task["id"], "attachment_text": "note"})
                for response in (plan, result):
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    self.assertNotIn("fixture-key", response.text)
                self.assertEqual(plan.json()["filters"], {"q": "DEMO-001", "year": "2024", "state": "later",
                                                         "releaseFrom": "2024-02-29", "sort": "rating"})
                self.assertEqual(result.json()["answer"], "Done")
                self.assertEqual(json.loads(send.call_args.kwargs["text"]), {"text": "", "attachment_text": "note"})
                review = client.post(BASE + "/assets/1", json=TRANSLATE).json()
                self.assertEqual(web_ai_library.detail(app.contract, 1)["translations"], [])
                saved = client.post(BASE + "/assets/1/approve", json={"token": review["token"]})
                self.assertEqual(saved.json(), {"ok": True})
                with app.contract.read_connection() as db:
                    rows = db.execute("SELECT asset_id,language,title,summary,quality FROM asset_content_translation").fetchall()
                    self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                self.assertEqual([tuple(row) for row in rows], [(1, "zh-TW", "讀者", "閱讀", "machine")])
                self.assertEqual(send.call_count, 3)
                snapshots.append((plan.json(), result.json(), [tuple(row) for row in rows]))
        self.assertEqual(*snapshots)
        for method in ("ai_access", "ai_filters", "ai_attachment", "ai_provider", "ai_translation"):
            self.assertTrue(getattr(spy, method).called, method)

    def test_a_matching_asset_in_another_library_cannot_confirm_a_suggestion(self):
        with library(self.module) as (first, _), library(self.module) as (second, _), patch.object(
            web_ai_library, "infer", return_value=TRANSLATED,
        ):
            review = web_ai_library.suggest(first.state, 1, TRANSLATE)
            with self.assertRaises(UserValueError):
                web_ai_library.approve(second.contract, 1, {"token": review["token"]})
            self.assertEqual(web_ai_library.detail(second.contract, 1)["translations"], [])
            self.assertEqual(web_ai_library.approve(first.contract, 1, {"token": review["token"]}), {"ok": True})

    def test_original_settings_balances_catalogs_help_and_host_actions_match_on_both_engines(self):
        self.assertEqual(self._settings_snapshot(None), self._settings_snapshot(self.module))

    def _settings_snapshot(self, engine):
        model = TASK["connection"]["model"]
        models = [{"id": model, "label": "Offline fixture"}]
        balances = {"balance_infos": [{"currency": "CNY", "total_balance": "2.00"}]}
        with (
            library(engine) as (app, client),
            httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=balances))) as transport,
            patch.object(web_ai_library, "list_models", return_value=models),
            patch.object(web_ai_library, "verify_model", return_value=model),
            patch.object(routes_api.ai_openai_oauth, "models", return_value={"models": models}),
            patch.object(web_ai_search.javdb_public.PUBLIC_API, "search_movies", return_value=[]),
            patch.object(web_ai_help.help_repository, "sources", return_value=[]),
            patch.object(web_ai_help, "_website_sources", return_value=[]),
            patch.object(routes_api.chatgpt_transfer, "desktop_available", return_value=True),
            patch.object(routes_api.chatgpt_transfer, "desktop_action", return_value={"status": "idle"}),
            patch.object(routes_api.distribution, "docker", return_value=False),
        ):
            app.state.http_transport.client = transport
            results = {}

            def call(path, data=None):
                url = BASE + "/" + path
                response = client.get(url) if data is None else client.post(url, json=data)
                self.assertEqual(response.status_code, 200, (path, response.text))
                self.assertNotIn("fixture-key", response.text)
                result = response.json()
                results[response.request.method, path] = (response.headers.get("cache-control"),
                                                          {key: type(value) for key, value in result.items()})
                return result

            connection = {"provider": "deepseek", "model": model, "api_key": "fixture-key"}
            self.assertEqual(call("connections/verify", connection), {"model": model})
            catalog = call("connections/models", connection)
            self.assertEqual(catalog["models"][0]["id"], model)
            self.assertTrue(call("connections", connection)["settings_editable"])
            self.assertTrue(call("connections")["settings_editable"])
            self.assertEqual(call("search-models?provider=deepseek"), catalog)
            self.assertEqual(call("account-usage?provider=deepseek")["balances"], [{"currency": "CNY", "amount": "2.00"}])
            call("usage")
            call("custom-tasks")
            profile = call("task-profile", {"task": "search", **TASK["connection"]})
            self.assertEqual(profile["task_profiles"]["search"]["model"], model)
            call("prompts", {"scope": "translate", "text": "Preserve names."})
            self.assertIn("Preserve names.", json.dumps(call("prompts")))
            self.assertEqual(call("assets/1")["translations"], [])
            self.assertEqual(call("external-search?q=sample")["items"], [])
            self.assertIsInstance(call("help-search", {"query": "Peach", "summarize": False})["sources"], list)
            self.assertEqual(call("openai/oauth/models", {})["models"][0]["id"], model)
            self.assertEqual(call("openai/oauth/nas", {"action": "status"}), {"status": "idle"})
            self.assertFalse(call("openai/oauth", {"disconnect": True})["configured"])
            with patch.object(routes_api.distribution, "docker", return_value=True), patch.object(
                routes_api.chatgpt_transfer, "browser_challenge", return_value="offline",
            ):
                self.assertEqual(call("openai/oauth/browser", {}), {"challenge": "offline"})
            self.assertEqual(len(results), 18)
            return results

    def test_a_disabled_model_or_invalid_attachment_has_no_outbound_request(self):
        with library(self.module) as (app, client), patch.object(web_ai_library, "infer", return_value=ANSWER) as send:
            for fields in ({"use_model": False, "attachment_text": "private"},
                           {"attachment_text": "读" * (web_ai_attachment.MAX_TEXT_BYTES // 3 + 1)},
                           {"image": "", "attachment_text": "note"}, {"image": "!"}, {"video": {"data": ""}}):
                response = client.post(BASE + "/search-plan", json={**QUESTION, **fields})
                self.assertEqual(response.status_code, 400, response.text)
            local = client.post(BASE + "/search-plan", json={**QUESTION, "use_model": False})
            self.assertEqual(local.json()["filters"], {"q": "DEMO-001"})
            web_ai_library.configure(app.state, {"provider": "deepseek", "remove": True})
            self.assertEqual(client.post(BASE + "/search-plan", json=QUESTION).status_code, 400)
            send.assert_not_called()

    def test_revoke_before_dispatch_or_during_inference_discards_old_results(self):
        for early in (True, False):
            with library(self.module) as (app, _):
                _, request = web_ai_library.task_request(app.state, "search")
                revoke = {"provider": "deepseek", "remove": True}
                if early:
                    web_ai_library.configure(app.state, revoke)

                def complete(*args, state=app.state, body=revoke, **kwargs):
                    web_ai_library.configure(state, body)
                    return ANSWER

                with patch.object(web_ai_library, "infer", side_effect=complete) as send, self.assertRaises(UserValueError):
                    request("request", None, {}, instructions="Read the question.")
                self.assertEqual(send.call_count, int(not early))

    def test_reconnecting_the_same_subscription_never_resumes_an_old_request(self):
        from peach import ai_credentials, ai_openai_oauth as oauth
        from tests.test_ai_openai_oauth import session

        for early in (True, False):
            with self.subTest(early=early), library(self.module) as (app, _):
                store = ai_credentials.store_for(app.state)
                oauth._protected_store(store, session())
                public = oauth.status(app.state)
                _, request = web_ai_library.task_request(app.state, "search", provider="openai-oauth")

                def reconnect(state=app.state, target=store, expected=public):
                    with patch.object(oauth, "_revoke", return_value=True):
                        oauth.disconnect(state)
                    oauth._protected_store(target, session())
                    self.assertEqual(oauth.status(state), expected)

                def reply(*args, change=reconnect, **kwargs):
                    change()
                    return ANSWER

                if early:
                    reconnect()
                with patch.object(oauth, "infer_oauth", side_effect=reply) as send:
                    with self.assertRaises(web_ai_library.RequestChanged):
                        request("question", None, {}, instructions="Read the question.")
                    self.assertEqual(send.call_count, int(not early))
                _, current = web_ai_library.task_request(app.state, "search", provider="openai-oauth")
                with patch.object(oauth, "infer_oauth", return_value=ANSWER):
                    self.assertEqual(current("question", None, {}, instructions="Read the question."), ANSWER)

    def test_editing_a_saved_task_discards_a_late_answer_and_timeouts_remain_errors(self):
        with library(self.module) as (app, client):
            task = web_ai_custom_tasks.configure(app.state, TASK, allow_oauth=False)
            body = {"id": task["id"], "text": "one note"}

            def edit(*args, **kwargs):
                web_ai_custom_tasks.configure(app.state, {**TASK, "id": task["id"], "name": "New"}, allow_oauth=False)
                return ANSWER

            with patch.object(web_ai_library, "infer", side_effect=edit):
                result = client.post(BASE + "/custom-tasks/run", json=body)
                self.assertEqual(result.status_code, 409, result.text)
                self.assertNotIn("Done", result.text)
            def timed_out(request):
                raise httpx.ReadTimeout("offline fixture", request=request)

            with httpx.Client(transport=httpx.MockTransport(timed_out)) as transport:
                app.state.http_transport.client = transport
                result = client.post(BASE + "/custom-tasks/run", json=body)
                self.assertEqual(result.status_code, 502)
                self.assertIn("api.aiLibrary.network", result.text)
                self.assertEqual(result.headers["cache-control"], "no-store")

    def test_tag_evidence_is_only_written_for_an_explicit_valid_selection(self):
        spy = Mock(wraps=self.module)
        with library(spy) as (app, _):
            result, _ = app.suggest("tags", {"tags": [
                {"tag": "眼镜", "evidence": "invented"}, {"tag": "眼镜", "evidence": "眼鏡"},
                {"tag": "眼镜", "evidence": "人"}, {"tag": "unknown", "evidence": "人"},
            ]})
            self.assertEqual(result["tags"], [{"tag": "眼镜", "evidence": "眼鏡"}])
            for choice in ([], ["眼镜", "unknown"], [{}]):
                with self.assertRaises(UserValueError):
                    web_ai_library.approve(app.contract, 1, {"token": result["token"], "tags": choice})
            with app.contract.read_connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM asset_tag").fetchone()[0], 0)
            body = {"token": result["token"], "tags": ["眼镜", "眼镜"]}
            self.assertEqual(web_ai_library.approve(app.contract, 1, body), {"ok": True})
            with self.assertRaises(UserValueError):
                web_ai_library.approve(app.contract, 1, body)
            with app.contract.read_connection() as db:
                self.assertEqual([row[0] for row in db.execute("SELECT tag FROM asset_tag")], ["眼镜"])
            self.assertTrue(spy.ai_evidence.called and spy.ai_select_tags.called)

    def test_a_removed_genre_quote_cannot_be_approved_after_an_external_metadata_refresh(self):
        with library(self.module) as (app, _):
            metadata = app.root / "sources" / "library-metadata" / "DEMO-001-dmm.json"
            original = metadata.read_text("utf8")
            quote = "offline-unique-eyewear"
            metadata.write_text(json.dumps({**json.loads(original), "genres": [quote]}), encoding="utf8")
            rows = [{"tag": "眼镜", "evidence": quote}]
            review, _ = app.suggest("tags", {"tags": rows})
            self.assertEqual(review["tags"], rows)
            metadata.write_text(original, encoding="utf8")
            with self.assertRaises(UserValueError) as changed:
                web_ai_library.approve(app.contract, 1, {"token": review["token"], "tags": ["眼镜"]})
            self.assertEqual(changed.exception.status_code, 409)
            with app.contract.read_connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM asset_tag").fetchone()[0], 0)

    def test_a_mutation_in_flight_does_not_issue_a_review_token(self):
        with library(self.module) as (app, _):
            def edit(*args, **kwargs):
                with app.contract.write_transaction() as db:
                    db.execute("UPDATE asset SET original_title='Revised' WHERE id=1")
                return TRANSLATED

            with patch.object(web_ai_library, "infer", side_effect=edit), self.assertRaises(UserValueError) as changed:
                web_ai_library.suggest(app.state, 1, TRANSLATE)
            self.assertEqual(changed.exception.status_code, 409)
            self.assertEqual(web_ai_library.detail(app.contract, 1)["translations"], [])

    def test_scope_projection_is_idempotent_and_matches_the_original_filter_contract(self):
        random = Random(0xA115)
        values = ["", "  眼镜,眼镜 ", "2000, 2024", "2000-02-29", "1900-02-29", "new", "en,zh-CN",
                  "fresh,flagged", "before\nnext", None, ["x"], "x" * 251, 1]
        samples = [{field: random.choice(values) for field in web_ai_search._FIELDS} for _ in range(120)]
        for scope in ("library", "external", "both"):
            with patch.object(native_stream, "extension", return_value=None):
                reference = [web_ai_search.clean(data, scope) for data in samples]
            with patch.object(native_stream, "extension", return_value=self.module):
                for sample, expected in zip(samples, reference, strict=True):
                    actual = web_ai_search.clean(sample, scope)
                    self.assertEqual(list(actual.items()), list(expected.items()))
                    self.assertEqual(web_ai_search.clean(actual, scope), expected)

    def test_bad_unicode_and_mixed_digit_years_do_not_escape_into_a_query_or_evidence(self):
        malformed = {"q": "a\ud800", "year": "2１２３,2024", "outside": "DEMO-001"}
        result = InferenceResult("fixture", {"tags": [{"tag": "眼镜", "evidence": "\udfff"}]})
        for native in (None, self.module):
            with self.subTest(native=bool(native)), patch.object(native_stream, "extension", return_value=native):
                self.assertEqual(web_ai_search.clean(malformed, "both"), {"year": "2024", "outside": "DEMO-001"})
                self.assertEqual(web_ai_library._tag_suggestions(result, "vision", {}, {"眼镜"}), {"tags": []})

    def _disconnect_during_inference(self, route, body, result):
        with library(self.module) as (app, _):
            entered, released = Event(), Event()
            payload = json.dumps(body).encode() if body is not None else b""

            async def receive():
                nonlocal payload
                if payload:
                    data, payload = payload, b""
                    return {"type": "http.request", "body": data}
                if not await asyncio.to_thread(entered.wait, 5):
                    raise AssertionError("no model request")
                asyncio.get_running_loop().call_soon(released.set)
                return {"type": "http.disconnect"}

            def reply(*args, **kwargs):
                entered.set()
                self.assertTrue(released.wait(5), "the request did not observe the disconnect")
                return InferenceResult("fixture", result)

            request = Request({"type": "http", "method": "POST", "scheme": "https", "path": "/",
                               "query_string": b"", "headers": [(b"host", b"127.0.0.1"), (b"sec-fetch-site", b"same-origin")],
                               "client": ("127.0.0.1", 50000), "app": SimpleNamespace(state=app.state)}, receive)
            with patch.object(web_ai_library, "infer", side_effect=reply) as send:
                response = asyncio.run(route(request))
            self.assertEqual(response.status_code, 409)
            self.assertEqual(send.call_count, 1)

    def test_disconnect_while_waiting_suppresses_the_reply_and_stops_follow_up(self):
        with patch.object(web_ai_search, "_help") as help_call:
            self._disconnect_during_inference(routes_api.ai_search_plan, QUESTION, {"task": "help", "help_topic": "proxy"})
            help_call.assert_not_called()

    def test_disconnect_while_reviewing_frames_cannot_send_a_second_batch_or_issue_a_token(self):
        frames = []
        for index in range(7):
            image = Image.new("RGB", (96, 64), "#1b2534")
            image.paste("#ffbf41", (10 * index, 10, 10 * index + 20, 36))
            frames.append(web_ai_timeline._frame(index, None, image))
        self.assertNotIn(None, frames)
        timeline = web_ai_timeline.Timeline("snapshot", 7, frames)
        with (patch.object(web_ai_timeline, "read", return_value=timeline),
              patch.object(web_ai_timeline, "select", return_value=frames),
              patch.object(web_ai_library, "_candidate") as issue):
            self._disconnect_during_inference(
                lambda request: routes_api.ai_asset_suggest(request, 1, {"task": "vision", "image": "timeline"}),
                None, {"tags": [], "poses": [], "needs_context": []},
            )
            issue.assert_not_called()


class AssistantPage(TestCase):
    @desktop_playback
    def test_original_settings_search_and_saved_task_with_a_local_provider_fixture(self):
        from tests.test_native_follow_cycle import local_source_images
        from tests.test_web_e2e import offline_attempts

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_ai) as requests:
            server.visit("ai-assistant")
        self.assertFalse(requests)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        self.assertEqual((server.data / "ai-requests").read_text("utf8").splitlines(), ["inference"] * 2)
        self.assertGreaterEqual(set(native_calls(server.data)), {"ai_access", "ai_provider", "ai_attachment", "ai_filters"})
