"""Local adapter transport, identity and bounded-request tests; no daemon calls."""
import base64
import io
import json
import unittest
import urllib.error
from unittest.mock import Mock, patch

from engine.v060.ollama_review import OllamaAdapter, _NoRedirect


MODEL = "qwen2.5vl:7b"
DIGEST = "a" * 64
PNG = b"\x89PNG\r\n\x1a\n"


def metadata():
    return [dict(version="0.12.1"),
            dict(models=[dict(name=MODEL, digest=DIGEST, details={"family": "qwen2.5vl"})]),
            dict(capabilities=["completion", "vision"], details={"family": "qwen2.5vl"},
                 model_info={"general.architecture": "qwen2.5vl"}, parameters="temperature 0")]


def completed(**changes):
    result = dict(model=MODEL, done=True, done_reason="stop", message={"role": "assistant", "content": "{}"},
                  prompt_eval_count=41, eval_count=7, total_duration=900, load_duration=10,
                  prompt_eval_duration=300, eval_duration=590)
    result.update(changes)
    return result


def inference(data):
    """One chat is bracketed by digest-only local metadata checks."""
    return [metadata()[1], data, metadata()[1]]


def images():
    return [dict(page=4, base64_png=base64.b64encode(PNG + b"first").decode()),
            dict(page=5, base64_png=base64.b64encode(PNG + b"second").decode())]


def http_response(data):
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.read.return_value = json.dumps(data).encode()
    return response


class OllamaReviewTests(unittest.TestCase):
    def test_empty_native_response_signals_backend_unavailability(self):
        callback=OllamaAdapter()
        with patch.object(callback,'_json_request',side_effect=metadata()+inference(dict(model='',done=False))):
            callback.preflight()
            with self.assertRaises(ValueError) as caught:callback('prompt',images(),max_output_tokens=20)
        self.assertTrue(caught.exception.review_backend_unavailable)
        self.assertIsNone(caught.exception.review_usage['input_tokens'])

    def test_constructor_is_offline_and_rejects_external_endpoints_and_cloud_models(self):
        with patch("urllib.request.build_opener") as build:
            callback = OllamaAdapter()
            build.return_value.open.assert_not_called()
            self.assertIsNone(callback.transport_identity)
        for endpoint in ("https://ollama.com", "http://192.168.1.2:11434", "http://127.0.0.1.evil.test",
                         "http://localhost@evil.test", "http://user:secret@localhost:11434",
                         "http://localhost:11434/api", "http://localhost?remote=yes", "http://localhost#part"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                OllamaAdapter(endpoint=endpoint)
        for model in ("qwen3-vl:cloud", "qwen3-vl:235b-cloud", "https://ollama.com/model", " model"):
            with self.subTest(model=model), self.assertRaises(ValueError):
                OllamaAdapter(model=model)
        for endpoint in ("http://localhost:11434", "http://127.0.0.1:11434/", "http://[::1]:11434"):
            self.assertIsNone(OllamaAdapter(endpoint=endpoint).transport_identity)

    def test_invalid_generation_settings_fail_without_io(self):
        for kwargs in ({"num_ctx": True}, {"num_ctx": 0}, {"timeout": float("nan")},
                       {"timeout": 0}, {"keep_alive": True}, {"keep_alive": "forever"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                OllamaAdapter(**kwargs)

    def test_preflight_is_metadata_only_and_identity_binds_model_digest_and_settings(self):
        callback = OllamaAdapter(num_ctx=8192, timeout=120, keep_alive="0s")
        callback._opener = Mock()
        callback._opener.open.side_effect = [http_response(item) for item in metadata()]
        identity = callback.preflight()
        requests = [call.args[0] for call in callback._opener.open.call_args_list]
        self.assertEqual([request.full_url.rsplit("/api/", 1)[1] for request in requests], ["version", "tags", "show"])
        self.assertEqual([request.get_method() for request in requests], ["GET", "GET", "POST"])
        self.assertEqual(json.loads(requests[-1].data), {"model": MODEL})
        self.assertEqual(identity["model_digest"], DIGEST)
        self.assertEqual((identity["provider"], identity["locality"]), ("ollama", "local"))
        self.assertEqual((identity["num_ctx"], identity["timeout"], identity["keep_alive"]), (8192, 120, "0s"))
        self.assertIn("vision", identity["capabilities"])
        self.assertEqual(len(identity["model_metadata_sha256"]), 64)
        identity["capabilities"].clear()
        self.assertIn("vision", callback.transport_identity["capabilities"])

    def test_metadata_digest_changes_identity_even_when_tag_does_not(self):
        callback = OllamaAdapter()
        first, second = metadata(), metadata()
        second[1]["models"][0]["digest"] = "b" * 64
        with patch.object(callback, "_json_request", side_effect=first + second):
            original = callback.preflight()
            replacement = callback.preflight()
        self.assertEqual(original["model"], replacement["model"])
        self.assertNotEqual(original, replacement)

    def test_missing_or_remote_or_nonvision_model_fails_preflight(self):
        cases = []
        for mutate in (lambda values: values[1].update(models=[]),
                       lambda values: values[1]["models"][0].pop("digest"),
                       lambda values: values[1]["models"][0].update(remote_host="https://ollama.com"),
                       lambda values: values[2].update(remote_model="qwen3:cloud"),
                       lambda values: values[2].update(capabilities=["completion"])):
            values = metadata()
            mutate(values)
            cases.append(values)
        for values in cases:
            callback = OllamaAdapter()
            with self.subTest(metadata=values), patch.object(callback, "_json_request", side_effect=values) as request:
                with self.assertRaises(ValueError):
                    callback.preflight()
                self.assertIsNone(callback.transport_identity)
                self.assertNotIn("/api/chat", [call.args[0] for call in request.call_args_list])

    def test_legacy_missing_capabilities_are_recorded_as_unknown(self):
        values = metadata()
        values[2].pop("capabilities")
        callback = OllamaAdapter()
        with patch.object(callback, "_json_request", side_effect=values):
            self.assertIsNone(callback.preflight()["capabilities"])

    def test_single_bounded_chat_preserves_all_images_in_order_and_original_usage(self):
        callback = OllamaAdapter()
        values = metadata() + inference(completed())
        with patch.object(callback, "_json_request", side_effect=values) as request:
            callback.preflight()
            result = callback("inspect these images", images(), max_output_tokens=32)
        body = result["request"]
        self.assertEqual(body["messages"][0]["images"], [image["base64_png"] for image in images()])
        self.assertEqual(body["options"], dict(temperature=0, num_ctx=16384, num_predict=32))
        self.assertFalse(body["stream"])
        self.assertEqual(body["format"], "json")
        self.assertEqual([call.args[0] for call in request.call_args_list].count("/api/chat"), 1)
        self.assertEqual(result["response"], completed())
        self.assertEqual(result["raw"], "{}")
        self.assertEqual(result["usage"]["prompt_eval_count"], 41)
        self.assertEqual(result["usage"]["input_tokens"], 41)
        self.assertEqual(result["usage"]["output_tokens"], 7)
        self.assertEqual(result["usage"]["total_duration"], 900)

    def test_unknown_usage_is_never_reported_as_zero(self):
        data = completed()
        data.pop("eval_count")
        data.pop("prompt_eval_count")
        callback = OllamaAdapter()
        with patch.object(callback, "_json_request", side_effect=metadata() + inference(data)):
            callback.preflight()
            result = callback("prompt", images(), max_output_tokens=20)
        self.assertIsNone(result["usage"]["input_tokens"])
        self.assertIsNone(result["usage"]["output_tokens"])

    def test_truncated_wrong_model_or_empty_responses_keep_receipts_without_retry(self):
        cases = [completed(done=False), completed(done_reason="length"), completed(done_reason=None),
                 completed(model="other:7b"), completed(message={"content": ""}), completed(eval_count=50)]
        for data in cases:
            callback = OllamaAdapter()
            with self.subTest(response=data), patch.object(callback, "_json_request", side_effect=metadata() + inference(data)) as request:
                callback.preflight()
                with self.assertRaises(ValueError) as caught:
                    callback("prompt", images(), max_output_tokens=20)
                self.assertEqual(caught.exception.review_response, data)
                self.assertEqual(caught.exception.review_usage["input_tokens"], data["prompt_eval_count"])
                self.assertEqual(caught.exception.review_usage["output_tokens"], data["eval_count"])
                self.assertEqual(caught.exception.review_request["options"]["num_predict"], 20)
                self.assertEqual(request.call_count, 6)

    def test_connection_failure_keeps_request_with_unknown_response_without_retry(self):
        callback = OllamaAdapter()
        callback._opener = Mock()
        callback._opener.open.side_effect = [http_response(item) for item in metadata() + [metadata()[1]]] + [TimeoutError("offline")]
        callback.preflight()
        with self.assertRaises(TimeoutError) as caught:
            callback("prompt", images(), max_output_tokens=20)
        self.assertIsNone(caught.exception.review_response)
        self.assertEqual(caught.exception.review_request["model"], MODEL)
        self.assertEqual(callback._opener.open.call_count, 5)

    def test_http_failure_preserves_provider_error_body_and_request(self):
        callback = OllamaAdapter()
        data = {"error": "model runner failed"}
        error = urllib.error.HTTPError(callback.endpoint + "/api/chat", 500, "error", {}, io.BytesIO(json.dumps(data).encode()))
        callback._opener = Mock()
        callback._opener.open.side_effect = [http_response(item) for item in metadata() + [metadata()[1]]] + [error]
        callback.preflight()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            callback("prompt", images(), max_output_tokens=20)
        self.assertEqual(caught.exception.review_response, data)
        self.assertEqual(caught.exception.review_request["model"], MODEL)
        self.assertEqual(callback._opener.open.call_count, 5)

    def test_tag_drift_before_chat_prevents_inference_without_changing_identity(self):
        callback = OllamaAdapter()
        changed = metadata()[1]
        changed["models"][0]["digest"] = "b" * 64
        with patch.object(callback, "_json_request", side_effect=metadata() + [changed]) as request:
            identity = callback.preflight()
            with self.assertRaisesRegex(ValueError, "digest changed") as caught:
                callback("prompt", images(), max_output_tokens=20)
        self.assertFalse(caught.exception.review_inference_started)
        self.assertIsNone(caught.exception.review_response)
        self.assertEqual(callback.transport_identity, identity)
        self.assertNotIn("/api/chat", [call.args[0] for call in request.call_args_list])

    def test_tag_drift_after_chat_preserves_actual_inference_response_and_usage(self):
        callback = OllamaAdapter()
        changed = metadata()[1]
        changed["models"][0]["digest"] = "b" * 64
        data = completed()
        with patch.object(callback, "_json_request", side_effect=metadata() + [metadata()[1], data, changed]):
            identity = callback.preflight()
            with self.assertRaisesRegex(ValueError, "digest changed") as caught:
                callback("prompt", images(), max_output_tokens=20)
        self.assertTrue(caught.exception.review_inference_started)
        self.assertEqual(caught.exception.review_response, data)
        self.assertEqual(caught.exception.review_usage["input_tokens"], 41)
        self.assertEqual(callback.transport_identity, identity)

    def test_post_chat_metadata_error_keeps_inference_and_metadata_receipts_separate(self):
        callback = OllamaAdapter()
        data = completed()
        error = TimeoutError("metadata unavailable")
        error.review_response = {"error": "metadata unavailable"}
        with patch.object(callback, "_json_request", side_effect=metadata() + [metadata()[1], data, error]):
            callback.preflight()
            with self.assertRaises(TimeoutError) as caught:
                callback("prompt", images(), max_output_tokens=20)
        self.assertEqual(caught.exception.review_response, data)
        self.assertEqual(caught.exception.review_usage["output_tokens"], 7)
        self.assertEqual(caught.exception.review_transport_response, {"error": "metadata unavailable"})

    def test_invalid_input_cannot_issue_chat(self):
        callback = OllamaAdapter()
        with patch.object(callback, "_json_request", side_effect=metadata()) as request:
            with self.assertRaisesRegex(ValueError, "preflight"):
                callback("prompt", images(), max_output_tokens=20)
            request.assert_not_called()
            callback.preflight()
            for prompt, payload, budget in (("", images(), 20), ("prompt", [], 20),
                    ("prompt", "image", 20), ("prompt", [{"base64_png": "aW1hZ2U="}], 20),
                    ("prompt", images(), True), ("prompt", images(), 0)):
                with self.subTest(prompt=prompt, payload=payload, budget=budget), self.assertRaises(ValueError):
                    callback(prompt, payload, max_output_tokens=budget)
            self.assertEqual(request.call_count, 3)

    def test_transport_bypasses_proxies_and_rejects_redirects(self):
        with patch("urllib.request.build_opener") as build:
            OllamaAdapter()
        self.assertEqual(build.call_args.args[0].proxies, {})
        self.assertIsInstance(build.call_args.args[1], _NoRedirect)
        request = Mock(full_url="http://127.0.0.1:11434/api/chat")
        with self.assertRaises(urllib.error.HTTPError):
            _NoRedirect().redirect_request(request, io.BytesIO(), 302, "redirect", {}, "https://external.test")


if __name__ == "__main__":
    unittest.main()
