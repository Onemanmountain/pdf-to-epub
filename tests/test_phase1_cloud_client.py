"""Offline wire, validation, visual protocol, and cloud configuration tests."""
import base64
from email.message import Message
import io
import json
import os
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from PIL import Image

from engine.nous_vision import NousTransportError
from engine.v050.review import _stats, _unpack, run_review
from engine.v060.cloud_client import ADAPTER, CloudReviewAdapter, CloudTransportError, OpenAICompatClient
from engine.v060.review_config import resolve_review


def completion(raw='{"ok":true}', *, usage=None, finish="stop"):
    return dict(choices=[dict(message=dict(content=raw), finish_reason=finish)], model="returned-model",
                usage=usage if usage is not None else dict(prompt_tokens=19, completion_tokens=7, total_tokens=26))


def png(size=(4, 8), color="white"):
    with io.BytesIO() as data:
        Image.new("RGB", size, color).save(data, format="PNG")
        # Deliberately omit width/height: resizing uses actual pixels.
        return dict(base64_png=base64.b64encode(data.getvalue()).decode("ascii"))


def review_prompt(kind, *, visual=None):
    box = [.2, .3, .7, .4]
    targets = [dict(source_id="source-one", role="heading", text="‘这是什么？’", page=0, bbox=box)]
    task: dict[str, Any] = dict(kinds=[kind], page=0, source_ids=["source-one"], image_regions=[])
    if visual:
        targets[0].update(role="body", text="前一行\n下一行")
        item: dict[str, Any] = dict(source_id="source-one", bbox=box, before="前一行", after="下一行")
        if visual == "missing":
            item.update(before=None, after="source-one")
        task["visual_candidates"] = dict(kind=visual, items=[item])
    return "Visual review instructions\nREQUEST=" + json.dumps(dict(task=task, targets=targets), ensure_ascii=False)


class CloudClientTests(unittest.TestCase):
    def setUp(self):
        opener = patch("engine.v060.cloud_client.urllib.request.build_opener")
        self.addCleanup(opener.stop)
        factory = opener.start()
        with patch.dict(os.environ, {"PHASE1_TEST_KEY": "dummy-offline-key"}):
            self.client = OpenAICompatClient("openai_compat", base_url="https://example.invalid/v1/",
                                             api_key_env="PHASE1_TEST_KEY", model="vision-model", text_model="text-model",
                                             timeout=9)
        self.open = factory.return_value.open
        proxy, redirect = factory.call_args.args
        self.assertEqual(proxy.proxies, {})
        for status in (301, 302, 303, 307, 308):
            self.assertIsNone(redirect.redirect_request(None, None, status, None, None, "https://other.invalid"))

    def wire_response(self, response):
        self.open.return_value = io.BytesIO(json.dumps(response, ensure_ascii=False).encode("utf-8"))

    def test_text_wire_usage_and_safe_receipt(self):
        data = completion()
        self.wire_response(data)
        result = self.client.chat_text("规划目录 JSON", max_output_tokens=30)
        self.open.assert_called_once()
        request = self.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.invalid/v1/chat/completions")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer dummy-offline-key")
        self.assertEqual(self.open.call_args.kwargs, {"timeout": 9})
        self.assertEqual(json.loads(request.data), dict(model="text-model", reasoning_effort="low",
            max_completion_tokens=30, stream=False, response_format={"type": "json_object"},
            messages=[dict(role="user", content="规划目录 JSON")]))
        self.assertEqual(result["request"], json.loads(request.data))
        self.assertEqual(result["response"], data)
        self.assertEqual(result["parsed"], {"ok": True})
        self.assertEqual(result["usage"], dict(input_tokens=19, output_tokens=7, total_tokens=26, raw_usage=data["usage"]))
        self.assertEqual(result["model"], "returned-model")
        self.assertGreaterEqual(result["elapsed_seconds"], 0)
        self.assertNotIn("dummy-offline-key", json.dumps(result))

    def test_overrides_json_modes_and_unknown_usage(self):
        for effort in (None, "none", "high"):
            with self.subTest(effort=effort):
                self.wire_response(completion("plain text", usage={}))
                value = self.client.chat_text("prompt", json_mode=False, model="other-model", reasoning_effort=effort)
                self.assertEqual(value["request"]["model"], "other-model")
                self.assertNotIn("response_format", value["request"])
                self.assertEqual(value["request"].get("reasoning_effort"), effort if effort == "high" else None)
                self.assertIsNone(value["parsed"])
                self.assertIsNone(value["usage"]["total_tokens"])
        for raw in ('{', '{"a":NaN}', '{"a":1,"a":2}'):
            self.wire_response(completion(raw))
            value = self.client.chat_text("return JSON")
            self.assertEqual(value["raw"], raw)
            self.assertIsNone(value["parsed"])
            self.assertEqual(value["usage"]["output_tokens"], 7)

    def test_rejects_unsafe_destination_and_missing_key_before_io(self):
        for url in ("http://example.invalid/v1", "https://name:secret@example.invalid/v1",
                    "https://example.invalid/v1?key=secret", "https://example.invalid/#secret",
                    "https://example.invalid\\attacker.invalid/v1", "https://example.invalid:bad/v1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                OpenAICompatClient("openai_compat", base_url=url, api_key="dummy")
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "api_key"):
            OpenAICompatClient("openai_compat", base_url="http://127.0.0.1:9999/v1", api_key_env="MISSING")
        self.open.assert_not_called()

    def test_http_redirect_rate_limit_timeout_connection_and_invalid_json(self):
        self.client.max_retries = 0  # Isolate the one-attempt wire error mapping.
        for status in (302, 429):
            headers = Message()
            headers["Location"] = "https://other.invalid"
            headers["Retry-After"] = "8"
            self.open.side_effect = HTTPError("https://example.invalid/v1", status, "detail", headers, io.BytesIO(b"dummy-offline-key"))
            with self.subTest(status=status), self.assertRaises(CloudTransportError) as caught:
                self.client.chat_text("prompt")
            self.assertEqual((caught.exception.kind, caught.exception.status, caught.exception.retry_after), ("http_error", status, "8"))
            self.assertNotIn("dummy-offline-key", str(caught.exception))
            self.assertEqual(vars(caught.exception)["review_response"]["status"], status)
        for exc, kind in [(URLError(TimeoutError()), "timeout"), (URLError("detail"), "connection_error"),
                          (None, "invalid_response_json")]:
            with self.subTest(kind=kind):
                self.open.side_effect = exc
                self.open.return_value = io.BytesIO(b"not JSON")
                with self.assertRaises(CloudTransportError) as caught:
                    self.client.chat_text("prompt")
                self.assertEqual(caught.exception.kind, kind)
        self.assertEqual(self.open.call_count, 5)

    def test_transient_retry_recovers_with_one_backoff_and_same_payload(self):
        for failure in (URLError(TimeoutError()), URLError('connection reset'),
                        *(HTTPError('https://example.invalid/v1', n, 'error', Message(), io.BytesIO())
                          for n in (429, 502, 503, 504))):
            with self.subTest(failure=type(failure)), patch('engine.v060.cloud_client.time.sleep') as sleep, \
                    patch('engine.v060.cloud_client.time.monotonic', side_effect=[10, 14]):
                self.open.reset_mock()
                self.client._cooldown_until = 0.0
                self.open.side_effect = [failure, io.BytesIO(json.dumps(completion()).encode())]
                result = self.client.chat_text('test retry')
                self.assertEqual(self.open.call_count, 2)
                first, second = [c.args[0] for c in self.open.call_args_list]
                self.assertEqual((first.full_url, first.data), (second.full_url, second.data))
                self.assertEqual(result['elapsed_seconds'], 4)
                self.assertEqual(len(result['transport_retries']), 1)
                sleep.assert_called_once_with(6.0 if getattr(failure, 'code', None) == 429 else 3)

    def test_retry_exhaustion_and_nontransient_failures(self):
        for failure, sends, error in [
            (URLError('reset'), 3, CloudTransportError),
            (HTTPError('https://example.invalid', 401, 'error', Message(), io.BytesIO()), 1, CloudTransportError),
            (HTTPError('https://example.invalid', 302, 'redirect', Message(), io.BytesIO()), 1, CloudTransportError),
            (io.BytesIO(b'{bad json'), 1, CloudTransportError),
            (io.BytesIO(json.dumps(completion(finish='length')).encode()), 1, ValueError),
        ]:
            with self.subTest(failure=type(failure)), patch('engine.v060.cloud_client.time.sleep') as sleep:
                self.open.reset_mock()
                self.open.side_effect = [failure] * sends
                with self.assertRaises(error) as caught:
                    self.client.chat_text('test failure')
                self.assertEqual(self.open.call_count, sends)
                self.assertEqual(sleep.call_count, sends-1)
                self.assertEqual(len(vars(caught.exception)['review_transport_retries']), sends-1)

    @patch("engine.nous_vision.NousVisionClient", autospec=True)
    def test_nous_bridge_network_exception_names_use_the_same_retry_policy(self, constructor):
        client = OpenAICompatClient("nous")
        send = constructor.return_value._send_once
        for name, kind in [('RemoteDisconnected', 'connection_error'), ('ConnectionResetError', 'connection_error'),
                           ('ConnectionAbortedError', 'connection_error'), ('worker_timeout', 'timeout')]:
            with self.subTest(name=name), patch('engine.v060.cloud_client.time.sleep') as sleep:
                send.reset_mock()
                send.side_effect = [NousTransportError(name), completion()]
                result = client.chat_text('bridge retry test')
                self.assertEqual(send.call_count, 2)
                self.assertEqual(result['transport_retries'], [dict(kind=kind, status=None)])
                sleep.assert_called_once_with(3)

    @patch("engine.nous_vision.NousVisionClient", autospec=True)
    def test_nous_uses_existing_bridge_once_and_defaults_to_selected_model(self, constructor):
        constructor.return_value._send_once.return_value = completion()
        client = OpenAICompatClient("nous", hermes_root="fake-root", hermes_python="fake-python")
        constructor.assert_called_once_with(hermes_root="fake-root", python="fake-python", model="openai/gpt-6.2-sol", timeout=180)
        result = client.chat_text("prompt")
        constructor.return_value._send_once.assert_called_once_with("chat", result["request"])
        constructor.return_value._send.assert_not_called()
        self.assertEqual(result["request"]["model"], "openai/gpt-6.2-sol")
        self.assertEqual(result["request"]["reasoning_effort"], "low")
        constructor.return_value._send_once.side_effect = NousTransportError("http_error", 429, "3")
        with patch('engine.v060.cloud_client.time.sleep') as sleep, self.assertRaises(CloudTransportError) as caught:
            client.chat_text("prompt", model="custom", reasoning_effort="none")
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(vars(caught.exception)["review_request"]["model"], "custom")
        self.assertEqual(vars(caught.exception)["review_request"]["reasoning_effort"], "none")
        self.assertEqual(constructor.return_value._send_once.call_count, 6)
        self.assertEqual([c.args for c in sleep.call_args_list], [(3.0,), (3.0,), (3.0,), (3.0,)])
        self.open.assert_not_called()

    def test_rate_limit_backoff_retry_after_and_shared_cooldown(self):
        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime
        from engine.nous_bridge import _sanitize_retry_after

        self.assertEqual(_sanitize_retry_after("12"), "12")
        self.assertEqual(_sanitize_retry_after("90"), "60")
        self.assertIsNone(_sanitize_retry_after("bad-header-token"))
        future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10), usegmt=True)
        parsed = float(_sanitize_retry_after(future))
        self.assertTrue(7.0 <= parsed <= 11.0)

        self.open.side_effect = [HTTPError("https://example.invalid", 429, "rate limit", Message(), io.BytesIO())
                                 for _ in range(5)]
        with patch("engine.v060.cloud_client.time.sleep") as sleep, self.assertRaises(CloudTransportError):
            self.client.chat_text("rate limit backoff")
        self.assertEqual([c.args for c in sleep.call_args_list], [(6.0,), (12.0,), (24.0,), (48.0,)])

        headers = Message()
        headers["Retry-After"] = future
        self.open.reset_mock()
        self.open.side_effect = [
            HTTPError("https://example.invalid", 429, "rate limit", headers, io.BytesIO()),
            io.BytesIO(json.dumps(completion()).encode()),
        ]
        self.client._cooldown_until = 0.0
        with patch("engine.v060.cloud_client.time.sleep") as sleep:
            self.client.chat_text("http date retry-after")
        self.assertEqual(sleep.call_count, 1)
        self.assertTrue(7.0 <= sleep.call_args.args[0] <= 11.0)

        self.open.reset_mock()
        self.open.side_effect = [io.BytesIO(json.dumps(completion()).encode())]
        with patch("engine.v060.cloud_client.time.sleep") as sleep:
            self.client.chat_text("shared cooldown wait")
        self.assertEqual(sleep.call_count, 1)
        self.assertGreater(sleep.call_args.args[0], 0.0)

        with patch.dict(os.environ, {"PHASE1_TEST_KEY": "dummy-offline-key"}):
            zero = OpenAICompatClient("openai_compat", base_url="https://example.invalid/v1/",
                                      api_key_env="PHASE1_TEST_KEY", max_retries=0)
        self.open.reset_mock()
        self.open.side_effect = [HTTPError("https://example.invalid", 429, "rate limit", Message(), io.BytesIO())]
        with patch("engine.v060.cloud_client.time.sleep") as sleep, self.assertRaises(CloudTransportError):
            zero.chat_text("no retry when max_retries=0")
        sleep.assert_not_called()

    def test_visual_noncompact_resize_order_and_stats(self):
        self.wire_response(completion(usage=dict(input_tokens=17, output_tokens=5)))
        images = [png((750, 375)), png(color="black")]
        adapter = CloudReviewAdapter(self.client, use_compact_protocol=False, image_max_edge=512)
        value = adapter("full prompt", images, max_output_tokens=12)
        message = value["request"]["messages"][0]["content"]
        self.assertEqual(message[0], {"type": "text", "text": "full prompt"})
        self.assertEqual(value["request"]["model"], "vision-model")
        self.assertEqual(value["request"]["max_completion_tokens"], 12)
        with Image.open(io.BytesIO(base64.b64decode(message[1]["image_url"]["url"].split(",", 1)[1]))) as resized:
            self.assertEqual(resized.size, (512, 256))
        self.assertEqual(message[2]["image_url"]["url"], "data:image/png;base64," + images[1]["base64_png"])
        raw, usage, response = _unpack(value)
        assert isinstance(usage, dict) and isinstance(response, dict)
        self.assertEqual(raw, '{"ok":true}')
        self.assertEqual(usage["total_tokens"], 22)
        self.assertEqual(response["usage"], {"input_tokens": 17, "output_tokens": 5})
        stats = _stats([dict(usage=usage, status="completed", duration_seconds=value["elapsed_seconds"],
                             max_output_tokens=12, estimated_input_tokens=20)], 0)
        self.assertEqual((stats["input_tokens"], stats["output_tokens"], stats["unknown_usage_calls"]), (17, 5, 0))
        identity = adapter.transport_identity()
        self.assertEqual(identity["adapter"], ADAPTER)
        self.assertIs(identity["supports_full_queue"], True)
        self.assertNotIn("dummy-offline-key", json.dumps(identity))
        self.assertGreaterEqual(value["elapsed_seconds"], 0)

    def test_visual_rejects_truncation_empty_text_and_unverifiable_output_usage(self):
        adapter = CloudReviewAdapter(self.client)
        image = png()
        responses = [completion(finish="length"), completion(raw=" ")]
        responses.extend(completion(usage=usage) for usage in ({}, {"completion_tokens": True},
            {"completion_tokens": 0}, {"completion_tokens": -1}, {"output_tokens": 11},
            {"output_tokens": 2, "completion_tokens": 3}, {"output_tokens": "3"}))
        for response in responses:
            with self.subTest(response=response):
                self.wire_response(response)
                with self.assertRaises(ValueError) as caught:
                    adapter("review prompt", [image], max_output_tokens=10)
                receipt = vars(caught.exception)
                self.assertEqual(receipt["review_response"], response)
                self.assertEqual(receipt["review_request"]["max_completion_tokens"], 10)
                self.assertGreaterEqual(receipt["review_elapsed_seconds"], 0)
        self.wire_response(completion(usage={"completion_tokens": 10}))
        self.assertEqual(adapter("review prompt", [image], max_output_tokens=10)["usage"]["output_tokens"], 10)

    def test_compact_generic_remaps_exact_ids_and_reports_decode_failures(self):
        wire = dict(checked=[0], decisions=[], systemic=None, source_layouts=[], source_additions=[])
        self.wire_response(completion(json.dumps(wire)))
        adapter = CloudReviewAdapter(self.client)
        prompt = review_prompt("sample_review")
        image = png()
        value = adapter(prompt, [image], max_output_tokens=24)
        submitted = value["request"]["messages"][0]["content"][0]["text"]
        self.assertNotIn("source-one", submitted)
        self.assertIn('"source_id":0', submitted)
        self.assertEqual(json.loads(value["raw"])["decisions"][0]["source_id"], "source-one")
        self.wire_response(completion(json.dumps(dict(wire, checked=[]))))
        with self.assertRaisesRegex(ValueError, "explicitly review") as caught:
            adapter(prompt, [image], max_output_tokens=24)
        self.assertEqual(vars(caught.exception)["review_usage"]["output_tokens"], 7)

    def test_focused_protocols_and_relation_use_existing_decoders(self):
        adapter = CloudReviewAdapter(self.client)
        image = png()
        cases = (
            ("facsimile", {"classification": "handwritten_facsimile"}, "classification", "handwritten_facsimile"),
            ("furniture", {"answer": "header"}, "decisions", "running_header"),
            ("paragraph", {"results": [{"candidate": 0, "answer": "split", "reason": "indent"}]}, "source_layouts", "source-one"),
            ("missing", {"literal": "遗漏的一行", "continues_previous": False, "uncertain": False}, "source_additions", "遗漏的一行"),
            (None, {"answer": "inset"}, "decisions", "body"),
        )
        for visual, answer, field, expected in cases:
            with self.subTest(visual=visual):
                self.wire_response(completion(json.dumps(answer, ensure_ascii=False)))
                value = adapter(review_prompt("dialogue_heading", visual=visual), [image], max_output_tokens=24)
                self.assertNotIn("REQUEST=", value["request"]["messages"][0]["content"][0]["text"])
                self.assertIn(expected, json.dumps(json.loads(value["raw"])[field], ensure_ascii=False))

    def test_run_review_accepts_adapter_and_records_provider_usage(self):
        adapter = CloudReviewAdapter(self.client)
        answer = dict(checked=[0], decisions=[], systemic=None, source_layouts=[], source_additions=[])
        self.wire_response(completion(json.dumps(answer)))
        with tempfile.TemporaryDirectory() as tmp:
            document = dict(pdf=str(Path(tmp) / "unused.pdf"), input_digest="synthetic", page_count=1)
            prepared = dict(blocks=[dict(source_id="source-one", page=0, order=0, kind="text", role="body",
                                         text="校验原文。", bbox=[.1, .1, .9, .8], omitted=False)],
                            issues=[dict(issue_id="i0", kind="suspicious_glyph", page=0, source_ids=["source-one"],
                                         severity="high", reason="fixture")])
            out = Path(tmp) / "review"
            result = run_review(document, prepared, out, callback=adapter, model=adapter.model, sample_pages=0,
                                max_calls=1, max_output_tokens=24, per_call_output_tokens=24,
                                image_loader=lambda document, task: [dict(png(), page=0, width=4, height=8)])
            receipt = json.loads((out / "attempts" / "000001.json").read_text(encoding="utf-8"))
        self.open.assert_called_once()
        self.assertFalse(result["pending"])
        self.assertEqual(result["stats"]["confirmed_units"], 1)
        self.assertEqual((result["stats"]["input_tokens"], result["stats"]["output_tokens"]), (19, 7))
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["provider_request"]["model"], adapter.model)

    def test_paid_visual_retry_is_reserved_and_counted_without_bypassing_budget(self):
        adapter = CloudReviewAdapter(self.client)
        for budget in (1, 2):
            with self.subTest(budget=budget), tempfile.TemporaryDirectory() as tmp, \
                    patch('engine.v060.cloud_client.time.sleep') as sleep:
                out = Path(tmp) / 'review'
                path = out / 'attempts/000001.json'
                document = dict(pdf='unused.pdf', input_digest='test', page_count=1)
                prepared = dict(blocks=[dict(source_id='s', page=0, order=0, kind='text', role='body', text='甲', bbox=[.1,.1,.9,.9])],
                                issues=[dict(issue_id='i', kind='suspicious_glyph', page=0, source_ids=['s'], severity='high', reason='test')])
                answer = dict(checked=[0], decisions=[], systemic=None, source_layouts=[], source_additions=[])
                self.open.reset_mock()
                self.open.side_effect = [URLError('reset'), io.BytesIO(json.dumps(completion(json.dumps(answer))).encode())]
                sleep.side_effect = lambda _: self.assertEqual(len(json.loads(path.read_bytes())['transport_retries']), 1)
                args: dict[str, Any] = dict(callback=adapter, model=adapter.model, sample_pages=0, max_calls=budget,
                    max_output_tokens=48, per_call_output_tokens=24,
                    image_loader=lambda document, task: [dict(png(), page=0, width=4, height=8)])
                result = run_review(document, prepared, out, **args)
                self.assertEqual(self.open.call_count, budget)
                self.assertEqual(result['stats']['calls'], budget)
                self.assertEqual(result['stats']['reserved_output_tokens'], budget*24)
                self.assertEqual(result['stats']['failed_calls'], 1)
                self.assertEqual(result['stats']['unknown_usage_calls'], 1)
                self.assertEqual(result['stats']['confirmed_units'], budget-1)
                replay = run_review(document, prepared, out, **args)
                self.assertEqual(replay['stats']['new_calls'], 0)
                self.assertEqual(self.open.call_count, budget)


class CloudConfigTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "review.json"
        self.budget = dict(model="vision-model", max_calls=2, output_token_budget=4096,
                           per_call_output_tokens=2048, input_token_estimate_budget=1024)

    def write_config(self, provider, **values):
        self.path.write_text(json.dumps(dict(provider=provider, **values)), encoding="utf-8")

    def test_openai_file_fields_and_offline_override(self):
        options = dict(self.budget, base_url="https://example.invalid/v1/", api_key_env="TEST_KEY",
                       text_model="other-model", reasoning_effort=None, timeout=21, image_max_edge=768,
                       use_compact_protocol=False)
        self.write_config("openai_compat", openai_compat=options, global_toc=False)
        got = resolve_review(self.path, model="override")
        self.assertEqual(got, dict(options, model="override", provider="openai_compat", global_toc=False,
                                   base_url="https://example.invalid/v1", max_workers=3,
                                   text_screen=dict(enabled=False, provider="openai_compat", model="override",
                                       reasoning_effort="none", max_candidates=200, min_confidence="high",
                                       chunk_chars=3000, max_workers=3)))
        self.assertFalse(resolve_review(self.path, review="offline")["global_toc"])
        self.write_config("offline", global_toc=True)
        self.assertTrue(resolve_review(self.path)["global_toc"])
        self.assertFalse(resolve_review(self.path, review="offline")["global_toc"])

    def test_nous_defaults_and_cloud_budgets_cannot_expand(self):
        self.write_config("nous", external=dict(self.budget, enabled=True))
        for provider, section in (("nous", "external"), ("openai_compat", "openai_compat")):
            options = dict(self.budget, enabled=True)
            if provider == "openai_compat":
                options.update(base_url="https://example.invalid/v1", api_key="fixture")
            self.write_config(provider, **{section: options})
            with self.subTest(provider=provider):
                got = resolve_review(self.path, input_token_estimate_budget=1000, model="override")
                self.assertEqual((got["text_model"], got["reasoning_effort"], got["timeout"], got["image_max_edge"]),
                                 ("override", "low", 180, 1600))
                self.assertTrue(got["global_toc"])
                self.assertTrue(got["use_compact_protocol"])
                self.assertEqual(got["input_token_estimate_budget"], 1000)
                for override in (dict(input_token_estimate_budget=1025), dict(max_calls=3),
                                 dict(per_call_output_tokens=2049), dict(output_token_budget=4097)):
                    with self.assertRaisesRegex(ValueError, "exceeds the external budget"):
                        resolve_review(self.path, **override)

    def test_requires_explicit_file_provider_and_valid_options(self):
        options = dict(self.budget, base_url="https://example.invalid/v1", api_key_env="TEST_KEY")
        self.write_config("offline", openai_compat=options)
        with self.assertRaises(ValueError):
            resolve_review(self.path, review="openai_compat")
        for key, bad in (("api_key_env", None), ("base_url", "https://example.invalid?token=hidden"),
                         ("use_compact_protocol", 1), ("enabled", False), ("reasoning_effort", "extreme"),
                         ("timeout", True), ("image_max_edge", 10), ("input_token_estimate_budget", True)):
            with self.subTest(key=key):
                self.write_config("openai_compat", openai_compat=dict(options, **{key: bad}))
                with self.assertRaises(ValueError):
                    resolve_review(self.path)
        self.write_config("offline", global_toc="false")
        with self.assertRaisesRegex(ValueError, "global_toc"):
            resolve_review(self.path)
