"""OpenAI-compatible chat transport for text and visual review."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import email.utils
import http.client
import io
import json
import math
import os
import queue
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
import urllib.request
from urllib.response import addinfourl


DEFAULT_MODEL = "openai/gpt-6.2-sol"
NOUS_BASE_URL = "https://inference-api.nousresearch.com/v1"
ADAPTER = "engine.v060.cloud_client.CloudReviewAdapter"
_INHERIT = object()
RETRY_DELAY_SECONDS = 3
RATE_LIMIT_EXTRA_RETRIES = 2
RATE_LIMIT_BASE_DELAY = 6.0
RATE_LIMIT_MAX_DELAY = 60.0


def _parse_retry_after(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            seconds = float(text)
        except ValueError:
            try:
                parsed = email.utils.parsedate_to_datetime(text)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                seconds = (parsed - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return None
    else:
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return min(RATE_LIMIT_MAX_DELAY, max(1.0, seconds))


def _retry_delay(exc, attempt):
    if exc.kind == "http_error" and exc.status == 429:
        parsed = _parse_retry_after(exc.retry_after)
        if parsed is not None:
            return parsed
        return min(RATE_LIMIT_MAX_DELAY, RATE_LIMIT_BASE_DELAY * (2 ** attempt))
    return RETRY_DELAY_SECONDS * (2 ** attempt)


class CloudTransportError(RuntimeError):
    """Sanitized transport failure; provider bodies may echo credentials."""

    def __init__(self, kind, *, status=None, retry_after=None):
        self.kind, self.status, self.retry_after = kind, status, retry_after
        super().__init__(f"Cloud transport failed: {kind}" + (f" (HTTP {status})" if status is not None else ""))

    @property
    def transient(self):
        return self.kind in {"TimeoutError", "timeout", "URLError", "connection_error"} or (
            self.kind == "http_error" and self.status in {429, 502, 503, 504})


class _DirectHTTP(urllib.request.HTTPRedirectHandler):
    """urllib request/response interface backed by an exclusive HTTP/1.1 pool."""

    handler_order = 490  # Handle both schemes before the standard HTTP handlers.

    def __init__(self, base_url, max_workers):
        self.url = urlsplit(base_url)
        self._slots = queue.LifoQueue(maxsize=max_workers)
        for _ in range(max_workers):
            self._slots.put_nowait(None)
        self._ready = threading.Condition()
        self._closed = False

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

    @contextmanager
    def _connection(self, timeout):
        with self._ready:
            self._ready.wait_for(lambda: self._closed or not self._slots.empty())
            if self._closed:
                raise CloudTransportError("client_closed")
            conn = self._slots.get_nowait()
        healthy = False
        try:
            if conn is None:
                factory = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
                host = self.url.hostname
                assert host is not None  # Validated by the caller before building the opener.
                conn = factory(host, self.url.port, timeout=timeout)
            yield conn
            healthy = True
        finally:
            with self._ready:
                if conn is not None and (self._closed or not healthy):
                    conn.close()
                if not self._closed:
                    self._slots.put_nowait(conn if healthy else None)
                    self._ready.notify()

    def http_open(self, request):
        # The opener belongs to one origin and must never forward credentials.
        if urlsplit(request.full_url).netloc != self.url.netloc or request.type != self.url.scheme:
            raise ValueError("unexpected inference destination")
        with self._connection(request.timeout) as conn:
            conn.request(request.get_method(), request.selector, body=request.data,
                         headers=dict(request.header_items()))
            with conn.getresponse() as response:
                status, headers = response.status, response.headers
                if not 200 <= status < 300:
                    # Discard error bodies; a broken error body must not turn
                    # an authorization failure or redirect into a retry.
                    conn.close()
                    raise HTTPError(request.full_url, status, 'inference HTTP error', headers, None)
                body = response.read()
        result = addinfourl(io.BytesIO(body), headers, request.full_url, status)
        result.msg = 'OK'
        return result

    https_open = http_open

    def close(self):
        with self._ready:
            self._closed = True
            while not self._slots.empty():
                conn = self._slots.get_nowait()
                if conn is not None:
                    conn.close()
            self._ready.notify_all()


def _base_url(value):
    if not isinstance(value, str) or not value or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("base_url must be an HTTPS URL or a loopback HTTP URL")
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise ValueError("invalid base_url") from None
    if (not url.hostname or port == 0 or url.username is not None or "?" in value or "#" in value
            or "\\" in value or not (url.scheme == "https" or url.scheme == "http"
                                      and url.hostname in {"localhost", "127.0.0.1", "::1"})):
        raise ValueError("base_url must be HTTPS (or loopback HTTP), without credentials, query or fragment")
    return value.rstrip("/")


def _reasoning_effort(value):
    if value not in (None, "none", "low", "medium", "high"):
        raise ValueError("reasoning_effort must be none, low, medium, high, or null")
    return value


def _model(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("model must be a nonempty string")
    return value.strip()


def _api_key_is_valid(value):
    return isinstance(value, str) and bool(value) and all(33 <= ord(c) <= 126 for c in value)


def _http_json(opener, url, body, timeout, *, key=None):
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(url, method="POST", headers=headers,
                                     data=json.dumps(body, ensure_ascii=False).encode("utf-8"))
    try:
        with opener.open(request, timeout=timeout) as response:
            return _strict_json(response.read())
    except HTTPError as exc:
        with exc:
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            raise CloudTransportError("http_error", status=exc.code, retry_after=retry_after) from None
    except (http.client.InvalidURL, http.client.LineTooLong, ValueError, RecursionError):
        raise CloudTransportError("invalid_response_json") from None
    except (URLError, OSError, http.client.HTTPException) as exc:
        cause = exc.reason if isinstance(exc, URLError) else exc
        kind = "timeout" if isinstance(cause, TimeoutError) else "connection_error"
        raise CloudTransportError(kind) from None


def _usage(response):
    original = response.get("usage") if isinstance(response, dict) else None
    original = original if isinstance(original, dict) else None

    def count(*keys):
        for key in keys:
            value = (original or {}).get(key)
            if type(value) is int and value >= 0:
                return value
        return None

    incoming = count("input_tokens", "prompt_tokens")
    outgoing = count("output_tokens", "completion_tokens")
    total = count("total_tokens")
    if total is None and incoming is not None and outgoing is not None:
        total = incoming + outgoing
    return dict(input_tokens=incoming, output_tokens=outgoing, total_tokens=total, raw_usage=original)


def _strict_json(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON field")
        return result

    def invalid_constant(_):
        raise ValueError("invalid JSON constant")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)


def _receipt(exc, request, response, started, retries=(), *, usage=None):
    # v050.run_review consumes these attributes even for a rejected completion.
    exc.review_request = request
    exc.review_response = response
    exc.review_usage = _usage(response) if usage is None else usage
    exc.review_elapsed_seconds = time.monotonic() - started
    exc.review_inference_started = True
    exc.review_transport_retries = list(retries)
    exc.review_backend_unavailable = isinstance(exc, CloudTransportError) and exc.kind != "invalid_response_json"


class OpenAICompatClient:
    """Bounded, concurrent chat with reusable connections and transient retries."""

    def __init__(self, provider="nous", *, base_url=None, api_key=None, api_key_env=None,
                 model=DEFAULT_MODEL, text_model=None, reasoning_effort="low", timeout=180,
                 hermes_root=None, hermes_python=None, max_workers=3, max_retries=2,
                 persistent_bridge=True):
        if provider not in ("nous", "openai_compat"):
            raise ValueError("cloud provider must be nous or openai_compat")
        if type(timeout) not in (int, float) or not 0 < timeout < math.inf:
            raise ValueError("timeout must be positive and finite")
        if type(max_retries) is not int or not 0 <= max_retries <= 3:
            raise ValueError("max_retries must be an integer in 0..3")
        if type(max_workers) is not int or not 1 <= max_workers <= 8:
            raise ValueError("max_workers must be an integer in 1..8")
        if type(persistent_bridge) is not bool:
            raise ValueError("persistent_bridge must be a boolean")
        self.provider = provider
        self.model = _model(model)
        self.text_model = self.model if text_model is None else _model(text_model)
        self.reasoning_effort = _reasoning_effort(reasoning_effort)
        self.timeout = timeout
        self.max_retries, self.max_workers = max_retries, max_workers
        self.persistent_bridge = provider == "nous" and persistent_bridge
        self._closed = False
        self._cooldown_lock = threading.Lock()
        self._cooldown_until = 0.0
        if provider == "nous":
            from engine.nous_vision import NousVisionClient

            if base_url is not None or api_key is not None or api_key_env is not None:
                raise ValueError("Nous uses only its fixed endpoint and Hermes authentication")
            self.base_url = NOUS_BASE_URL
            # Preserve the established constructor call at default settings.
            worker_options: dict[str, Any] = {} if max_workers == 3 and persistent_bridge else dict(
                max_workers=max_workers, persistent=persistent_bridge)
            self._nous = NousVisionClient(hermes_root=hermes_root, python=hermes_python,
                                          model=self.model, timeout=timeout, **worker_options)
        else:
            self.base_url = _base_url(base_url)
            if api_key is None and api_key_env is not None:
                if not isinstance(api_key_env, str) or not api_key_env.strip():
                    raise ValueError("api_key_env must be an environment variable name")
                api_key = os.environ.get(api_key_env)
            if not _api_key_is_valid(api_key):
                raise ValueError("configure a valid api_key or a populated api_key_env")
            self._api_key = api_key
            self._http = _DirectHTTP(self.base_url, max_workers)
            self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), self._http)

    def close(self):
        self._closed = True
        if self.provider == "nous":
            self._nous.close()
        else:
            self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _send(self, body):
        if self._closed:
            raise CloudTransportError("client_closed")
        if self.provider == "nous":
            from engine.nous_vision import MAX_REQUEST_BYTES, NETWORK_ERRORS, NousTransportError

            if len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > MAX_REQUEST_BYTES:
                raise ValueError("request exceeds Nous body size limit")
            try:
                return self._nous._send_once("chat", body)
            except NousTransportError as exc:
                # The subprocess serializes exception class names; direct
                # OpenAI-compatible HTTP already classifies these by type.
                kind = exc.kind
                if kind == "worker_timeout":
                    kind = "timeout"
                elif kind in NETWORK_ERRORS - {"TimeoutError", "URLError"}:
                    kind = "connection_error"
                raise CloudTransportError(kind, status=exc.status, retry_after=exc.retry_after) from None
        return _http_json(self._opener, self.base_url + "/chat/completions", body, self.timeout, key=self._api_key)

    def _chat(self, content, *, model, reasoning_effort, max_output_tokens,
              json_mode, require_output_usage=False, before_retry=None):
        if type(max_output_tokens) is not int or max_output_tokens < 1:
            raise ValueError("max_output_tokens must be a positive integer")
        effort = self.reasoning_effort if reasoning_effort is _INHERIT else _reasoning_effort(reasoning_effort)
        body: dict[str, Any] = dict(model=model, messages=[dict(role="user", content=content)],
                                   max_completion_tokens=max_output_tokens, stream=False)
        if effort is not None and (effort != "none" or self.provider == "nous"):
            # Nous honors the explicit standard field, not reasoning.enabled.
            body["reasoning_effort"] = effort
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        started = time.monotonic()
        response = None
        retries = []
        last_waited_until = 0.0
        try:
            attempt = 0
            while True:
                wait = 0.0
                if self._cooldown_until > 0.0:
                    with self._cooldown_lock:
                        if self._cooldown_until > 0.0:
                            now = time.perf_counter()
                            if now >= self._cooldown_until:
                                self._cooldown_until = 0.0
                            else:
                                anchor = max(now, last_waited_until)
                                if self._cooldown_until > anchor:
                                    wait = self._cooldown_until - anchor
                                    last_waited_until = self._cooldown_until
                if wait > 0:
                    time.sleep(wait)
                try:
                    response = self._send(body)
                    break
                except CloudTransportError as exc:
                    is_rate_limit = exc.kind == "http_error" and exc.status == 429
                    limit = (self.max_retries + RATE_LIMIT_EXTRA_RETRIES
                             if is_rate_limit and self.max_retries > 0 else self.max_retries)
                    if attempt >= limit or not exc.transient:
                        raise
                    retry = dict(kind=exc.kind, status=exc.status)
                    if before_retry is not None and not before_retry(retry):
                        raise
                    retries.append(retry)
                    delay = _retry_delay(exc, attempt)
                    if is_rate_limit:
                        target = time.perf_counter() + delay
                        with self._cooldown_lock:
                            self._cooldown_until = max(self._cooldown_until, target)
                        last_waited_until = max(last_waited_until, target)
                    attempt += 1
                    time.sleep(delay)
            choices = response.get("choices") if isinstance(response, dict) else None
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ValueError("cloud response has no valid choices")
            choice = choices[0]
            if choice.get("finish_reason") != "stop":
                raise ValueError("cloud response did not finish normally")
            message = choice.get("message")
            raw = message.get("content") if isinstance(message, dict) else None
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("cloud response has empty or non-text content")
            usage = _usage(response)
            reported = usage["raw_usage"]
            reported = reported if isinstance(reported, dict) else {}
            counts = [reported[key] for key in ("completion_tokens", "output_tokens") if key in reported]
            if ((require_output_usage and not counts)
                    or any(type(n) is not int or not 0 < n <= max_output_tokens for n in counts)
                    or len(set(counts)) > 1):
                raise ValueError("cloud response has missing, inconsistent or out-of-budget output token usage")
        except Exception as exc:
            if isinstance(exc, CloudTransportError):
                response = dict(transport_error=exc.kind, status=exc.status, retry_after=exc.retry_after)
            _receipt(exc, body, response, started, retries)
            raise
        return dict(raw=raw, usage=usage, elapsed_seconds=time.monotonic() - started,
                    model=(response or {}).get("model") or model, request=body, response=response,
                    transport_retries=retries)

    def chat_text(self, prompt, *, max_output_tokens=4096, json_mode=True, model=None,
                  reasoning_effort=_INHERIT):
        """Use the configured text model. None omits effort; Nous supports explicit 'none'."""
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("chat prompt must be nonempty text")
        result = self._chat(prompt, model=self.text_model if model is None else _model(model),
                            reasoning_effort=reasoning_effort, max_output_tokens=max_output_tokens,
                            json_mode=json_mode)
        return _parse_text(result, json_mode)


def _parse_text(result, json_mode):
    result["parsed"] = None
    if json_mode:
        try:
            result["parsed"] = _strict_json(result["raw"])
        except (ValueError, RecursionError):
            pass  # Keep the raw completion and cost; invalid JSON is never retried.
    return result


class OllamaTextClient:
    """Local text-only chat using the same completion envelope as cloud text."""

    def __init__(self, endpoint="http://127.0.0.1:11434", model="qwen3:8b", *,
                 num_ctx=8192, timeout=180, keep_alive="5m"):
        from .ollama_review import _endpoint, _model as local_model

        if not isinstance(endpoint, str) or any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in endpoint):
            raise ValueError("invalid loopback Ollama endpoint")
        self.endpoint, self.model = _endpoint(endpoint), local_model(model)
        if urlsplit(self.endpoint).port == 0:
            raise ValueError("invalid Ollama port")
        if type(num_ctx) is not int or num_ctx < 1:
            raise ValueError("num_ctx must be a positive integer")
        if type(timeout) not in (int, float) or not 0 < timeout < math.inf:
            raise ValueError("timeout must be positive and finite")
        self.num_ctx, self.timeout, self.keep_alive = num_ctx, timeout, keep_alive
        self._http = _DirectHTTP(self.endpoint, 1)
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), self._http)

    def close(self):
        self._http.close()

    def chat_text(self, prompt, *, max_output_tokens=4096, json_mode=True, model=None,
                  reasoning_effort=_INHERIT):
        from .ollama_review import _canonical_model, _model as local_model

        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("chat prompt must be nonempty text")
        if type(max_output_tokens) is not int or max_output_tokens < 1:
            raise ValueError("max_output_tokens must be a positive integer")
        if reasoning_effort is not _INHERIT:
            _reasoning_effort(reasoning_effort)  # Ollama always disables thinking for this lane.
        model = self.model if model is None else local_model(model)
        body = dict(model=model, messages=[dict(role="user", content=prompt)], stream=False,
                    think=False, keep_alive=self.keep_alive,
                    options=dict(temperature=0, num_ctx=self.num_ctx, num_predict=max_output_tokens))
        if json_mode:
            body["format"] = "json"
        started = time.monotonic()
        response, usage = None, _usage(None)
        try:
            response = _http_json(self._opener, self.endpoint + "/api/chat", body, self.timeout)
            if not isinstance(response, dict):
                raise ValueError("invalid Ollama response")
            counters = {key: response[key] for key in ("prompt_eval_count", "eval_count") if key in response}
            usage = _usage(dict(usage=dict(input_tokens=counters.get("prompt_eval_count"),
                                           output_tokens=counters.get("eval_count"))))
            usage["raw_usage"] = counters or None
            if response.get("done") is not True or response.get("done_reason") != "stop" or response.get("error"):
                raise ValueError("Ollama response did not finish normally")
            returned = response.get("model")
            if not isinstance(returned, str) or _canonical_model(returned) != _canonical_model(model):
                raise ValueError("Ollama returned another model")
            message = response.get("message")
            raw = message.get("content") if isinstance(message, dict) else None
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("Ollama returned empty/non-text content")
            count = counters.get("eval_count")
            if "eval_count" in counters and (type(count) is not int or not 0 < count <= max_output_tokens):
                raise ValueError("Ollama returned invalid output token usage")
        except Exception as exc:
            _receipt(exc, body, response, started, usage=usage)
            raise
        return _parse_text(dict(raw=raw, usage=usage, elapsed_seconds=time.monotonic() - started,
                                model=returned, request=body, response=response, transport_retries=[]), json_mode)


def _image_payload(image, max_edge):
    from PIL import Image

    encoded = image.get("base64_png") if isinstance(image, dict) else None
    if not isinstance(encoded, str):
        raise ValueError("every review image must provide base64_png")
    with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True)), formats=["PNG"]) as original:
        if max(original.size) <= max_edge:
            original.verify()
            return encoded
        original.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        original.save(output, format="PNG")
        return base64.b64encode(output.getvalue()).decode("ascii")


class CloudReviewAdapter:
    """Adapt OpenAI-compatible multimodal chat to the v050 review callback."""

    def __init__(self, client, *, use_compact_protocol=True, image_max_edge=1600):
        if type(use_compact_protocol) is not bool:
            raise ValueError("use_compact_protocol must be a boolean")
        if type(image_max_edge) is not int or image_max_edge < 512:
            raise ValueError("image_max_edge must be an integer >= 512")
        self.client, self.model = client, client.model
        self.use_compact_protocol, self.image_max_edge = use_compact_protocol, image_max_edge

    def transport_identity(self):
        from .local_protocol import POLICY

        return dict(provider=self.client.provider, locality="external", base_url=self.client.base_url,
                    adapter=ADAPTER, model=self.model, text_model=self.client.text_model,
                    reasoning_effort=self.client.reasoning_effort, timeout=self.client.timeout,
                    max_retries=self.client.max_retries,
                    max_workers=self.client.max_workers, persistent_bridge=self.client.persistent_bridge,
                    image_max_edge=self.image_max_edge, supports_full_queue=True,
                    use_compact_protocol=self.use_compact_protocol,
                    protocol=POLICY if self.use_compact_protocol else None)

    def __call__(self, prompt, images, *, max_output_tokens):
        return self.review_with_retry_budget(prompt, images, max_output_tokens=max_output_tokens)

    def review_with_retry_budget(self, prompt, images, *, max_output_tokens, before_retry=None):
        from . import local_protocol
        from .focused_review import FocusedMap
        from engine.v050.review import SCHEMA as BASE_REVIEW_SCHEMA

        started = time.monotonic()
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("review prompt must be nonempty text")
        if not isinstance(images, (list, tuple)) or not images:
            raise ValueError("visual review requires an ordered collection of images")
        inverse = None
        base_review = prompt.startswith(BASE_REVIEW_SCHEMA + "\n")
        if self.use_compact_protocol:
            if base_review:
                # The shared compact codec uses the extended envelope; the v050
                # validator accepts only decisions/systemic.
                prompt = prompt.replace("keys decisions and systemic.",
                    "keys decisions, systemic, source_layouts and source_additions. "
                    "For this task both source_layouts and source_additions must be empty arrays.", 1)
            prompt, schema, inverse = local_protocol.encode(prompt)
            if isinstance(inverse, FocusedMap):
                prompt += "\nReturn one JSON object matching this schema:\n" + json.dumps(schema, separators=(",", ":"))
        content: list[dict[str, Any]] = [dict(type="text", text=prompt)]
        for image in images:
            encoded = _image_payload(image, self.image_max_edge)
            content.append(dict(type="image_url", image_url=dict(url="data:image/png;base64," + encoded)))
        try:
            result = self.client._chat(content, model=self.model, reasoning_effort=_INHERIT,
                                       max_output_tokens=max_output_tokens, json_mode=True,
                                       require_output_usage=True, before_retry=before_retry)
        except Exception as exc:
            if hasattr(exc, "review_elapsed_seconds"):
                setattr(exc, "review_elapsed_seconds", time.monotonic() - started)
            raise
        if self.use_compact_protocol:
            try:
                raw = local_protocol.decode(result["raw"], inverse)
                if base_review and inverse is not None:
                    base = json.loads(raw)
                    if base.pop("source_layouts", []) or base.pop("source_additions", []):
                        raise ValueError("base review does not allow layout or source additions")
                    raw = json.dumps(base, ensure_ascii=False, separators=(",", ":"))
                result["raw"] = raw
            except Exception as exc:
                _receipt(exc, result["request"], result["response"], started, result["transport_retries"])
                raise
        result["elapsed_seconds"] = time.monotonic() - started
        return result
