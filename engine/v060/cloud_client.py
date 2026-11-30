"""OpenAI-compatible chat transport for text and visual review."""
from __future__ import annotations

import base64
from http.client import HTTPException
import io
import json
import math
import os
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
import urllib.request


DEFAULT_MODEL = "openai/gpt-6.2-sol"
NOUS_BASE_URL = "https://inference-api.nousresearch.com/v1"
ADAPTER = "engine.v060.cloud_client.CloudReviewAdapter"
_INHERIT = object()
RETRY_DELAY_SECONDS = 3


class CloudTransportError(RuntimeError):
    """Sanitized transport failure; provider bodies may echo credentials."""

    def __init__(self, kind, *, status=None, retry_after=None):
        self.kind, self.status, self.retry_after = kind, status, retry_after
        super().__init__(f"Cloud transport failed: {kind}" + (f" (HTTP {status})" if status is not None else ""))

    @property
    def transient(self):
        return self.kind in {"TimeoutError", "timeout", "URLError", "connection_error"} or (
            self.kind == "http_error" and self.status in {429, 502, 503, 504})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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


def _receipt(exc, request, response, started, retries=()):
    # v050.run_review consumes these attributes even for a rejected completion.
    exc.review_request = request
    exc.review_response = response
    exc.review_usage = _usage(response)
    exc.review_elapsed_seconds = time.monotonic() - started
    exc.review_inference_started = True
    exc.review_transport_retries = list(retries)
    exc.review_backend_unavailable = isinstance(exc, CloudTransportError) and exc.kind != "invalid_response_json"


class OpenAICompatClient:
    """Retry an explicitly transient failure at most once, never a redirect."""

    def __init__(self, provider="nous", *, base_url=None, api_key=None, api_key_env=None,
                 model=DEFAULT_MODEL, text_model=None, reasoning_effort="low", timeout=180,
                 hermes_root=None, hermes_python=None, max_retries=1):
        if provider not in ("nous", "openai_compat"):
            raise ValueError("cloud provider must be nous or openai_compat")
        if type(timeout) not in (int, float) or not 0 < timeout < math.inf:
            raise ValueError("timeout must be positive and finite")
        if type(max_retries) is not int or max_retries not in (0, 1):
            raise ValueError("max_retries must be 0 or 1")
        self.provider = provider
        self.model = _model(model)
        self.text_model = self.model if text_model is None else _model(text_model)
        self.reasoning_effort = _reasoning_effort(reasoning_effort)
        self.timeout = timeout
        self.max_retries = max_retries
        if provider == "nous":
            from engine.nous_vision import NousVisionClient

            if base_url is not None or api_key is not None or api_key_env is not None:
                raise ValueError("Nous uses only its fixed endpoint and Hermes authentication")
            self.base_url = NOUS_BASE_URL
            self._nous = NousVisionClient(hermes_root=hermes_root, python=hermes_python,
                                          model=self.model, timeout=timeout)
        else:
            self.base_url = _base_url(base_url)
            if api_key is None and api_key_env is not None:
                if not isinstance(api_key_env, str) or not api_key_env.strip():
                    raise ValueError("api_key_env must be an environment variable name")
                api_key = os.environ.get(api_key_env)
            if not isinstance(api_key, str) or not api_key or any(not 33 <= ord(c) <= 126 for c in api_key):
                raise ValueError("configure a valid api_key or a populated api_key_env")
            self._api_key = api_key
            self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _send(self, body):
        if self.provider == "nous":
            from engine.nous_vision import MAX_REQUEST_BYTES, NousTransportError

            if len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > MAX_REQUEST_BYTES:
                raise ValueError("request exceeds Nous body size limit")
            try:
                return self._nous._send_once("chat", body)
            except NousTransportError as exc:
                # The subprocess serializes exception class names; direct
                # OpenAI-compatible HTTP already classifies these by type.
                kind = {"RemoteDisconnected": "connection_error", "ConnectionResetError": "connection_error",
                        "ConnectionAbortedError": "connection_error", "worker_timeout": "timeout"}.get(exc.kind, exc.kind)
                raise CloudTransportError(kind, status=exc.status, retry_after=exc.retry_after) from None
        request = urllib.request.Request(
            self.base_url + "/chat/completions", method="POST",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": "Bearer " + self._api_key, "Content-Type": "application/json"},
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return _strict_json(response.read())
        except HTTPError as exc:
            with exc:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                raise CloudTransportError("http_error", status=exc.code, retry_after=retry_after) from None
        except (URLError, OSError, HTTPException) as exc:
            cause = exc.reason if isinstance(exc, URLError) else exc
            kind = "timeout" if isinstance(cause, TimeoutError) else "connection_error"
            raise CloudTransportError(kind) from None
        except (UnicodeError, ValueError, RecursionError):
            raise CloudTransportError("invalid_response_json") from None

    def _chat(self, content, *, model, reasoning_effort, max_output_tokens,
              json_mode, require_output_usage=False, before_retry=None):
        if type(max_output_tokens) is not int or max_output_tokens < 1:
            raise ValueError("max_output_tokens must be a positive integer")
        effort = self.reasoning_effort if reasoning_effort is _INHERIT else _reasoning_effort(reasoning_effort)
        body: dict[str, Any] = dict(model=model, messages=[dict(role="user", content=content)],
                                   max_completion_tokens=max_output_tokens, stream=False)
        if effort not in (None, "none"):
            body["reasoning_effort"] = effort
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        started = time.monotonic()
        response = None
        retries = []
        try:
            try:
                response = self._send(body)
            except CloudTransportError as exc:
                if not self.max_retries or not exc.transient:
                    raise
                retry = dict(kind=exc.kind, status=exc.status)
                if before_retry is not None and not before_retry(retry):
                    raise
                retries.append(retry)
                time.sleep(RETRY_DELAY_SECONDS)
                response = self._send(body)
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
                    model=response.get("model") or model, request=body, response=response,
                    transport_retries=retries)

    def chat_text(self, prompt, *, max_output_tokens=4096, json_mode=True, model=None,
                  reasoning_effort=_INHERIT):
        """Use the configured text model; explicit None or 'none' omits effort."""
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("chat prompt must be nonempty text")
        result = self._chat(prompt, model=self.text_model if model is None else _model(model),
                            reasoning_effort=reasoning_effort, max_output_tokens=max_output_tokens,
                            json_mode=json_mode)
        result["parsed"] = None
        if json_mode:
            try:
                result["parsed"] = _strict_json(result["raw"])
            except (ValueError, RecursionError):
                pass  # Keep the raw completion and cost for callers validating a specific schema.
        return result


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
