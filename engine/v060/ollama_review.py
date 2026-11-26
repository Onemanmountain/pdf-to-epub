"""One bounded local Ollama request for the shared visual review protocol.

Preflight inspects installed-model metadata only. It never pulls a model,
generates text, retries a request, or falls back to another provider.
"""
import base64
import copy
import hashlib
import ipaddress
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from .local_protocol import POLICY, encode, decode
from .focused_review import FocusedMap


DEFAULT_ENDPOINT = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen2.5vl:7b"
ADAPTER = "ollama-local-v061-2"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "local Ollama redirects are disabled", headers, fp)


def _endpoint(value):
    if not isinstance(value, str):
        raise ValueError("Ollama endpoint must be a loopback HTTP(S) URL")
    url = urllib.parse.urlsplit(value)
    try:
        local = url.hostname == "localhost" or ipaddress.ip_address(url.hostname or "").is_loopback
    except ValueError:
        local = False
    if (url.scheme not in {"http", "https"} or not local or url.username is not None
            or url.password is not None or url.path not in {"", "/"} or url.query or url.fragment):
        raise ValueError("Ollama endpoint must be loopback-only without credentials, path, query or fragment")
    # Accessing port validates malformed/out-of-range ports before any request.
    url.port
    return value.rstrip("/")


def _model(value):
    if (not isinstance(value, str) or not value or value.strip() != value
            or not re.fullmatch(r"[A-Za-z0-9_.:/-]+", value)
            or "://" in value or value.startswith(("/", "."))
            or "cloud" in re.split(r"[-:/]", value.lower())):
        raise ValueError("Ollama review requires an installed local model, never a cloud model")
    return value


def _canonical_model(value):
    return value if ":" in value.rsplit("/", 1)[-1] else value + ":latest"


def _reject_remote(value):
    """Ollama cloud entries expose remote_host/remote_model metadata."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"remote_host", "remote_model"} and item:
                raise ValueError("Ollama model metadata identifies a remote/cloud model")
            _reject_remote(item)
    elif isinstance(value, list):
        for item in value:
            _reject_remote(item)


def _usage(data):
    data = data if isinstance(data, dict) else {}
    result = {key: copy.deepcopy(value) for key, value in data.items()
              if key in {"prompt_eval_count", "eval_count"} or key.endswith("_duration")}
    result["input_tokens"] = data.get("prompt_eval_count")
    result["output_tokens"] = data.get("eval_count")
    return result


class OllamaAdapter:
    def __init__(self, endpoint=DEFAULT_ENDPOINT, model=DEFAULT_MODEL, *, num_ctx=16384,
                 timeout=600, keep_alive="5m"):
        self.endpoint, self.model = _endpoint(endpoint), _model(model)
        if type(num_ctx) is not int or num_ctx <= 0:
            raise ValueError("num_ctx must be a positive integer")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number of seconds")
        if not ((type(keep_alive) in (int, float) and math.isfinite(keep_alive))
                or isinstance(keep_alive, str) and re.fullmatch(r"-?\d+(?:\.\d+)?(?:ms|s|m|h)?", keep_alive)):
            raise ValueError("keep_alive must be an Ollama duration or finite number")
        self.num_ctx, self.timeout, self.keep_alive = num_ctx, timeout, keep_alive
        self.transport_identity = None
        # No credential stores or environment proxy settings are consulted.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _json_request(self, path, body=None):
        request = urllib.request.Request(self.endpoint + path,
                    data=None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json"})
        data = None
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read()
            try:
                data = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                data = {"unparsed_response": raw.decode("utf-8", errors="replace")}
                raise ValueError("Ollama returned invalid JSON")
            if not isinstance(data, dict) or data.get("error"):
                raise ValueError("Ollama returned an error or non-object response")
            return data
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError):
                raw = exc.read()
                try:
                    data = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    data = {"http_status": exc.code, "unparsed_response": raw.decode("utf-8", errors="replace")}
            exc.review_response, exc.review_request = data, body
            raise

    def _installed_model(self):
        tags = self._json_request("/api/tags")
        candidates = [entry for entry in tags.get("models", []) if isinstance(entry, dict)
                      and _canonical_model(entry.get("name", "")) == _canonical_model(self.model)]
        if len(candidates) != 1:
            raise ValueError("configured Ollama model is not uniquely installed; no automatic pull")
        entry = candidates[0]
        digest = entry.get("digest")
        if not isinstance(digest, str) or not re.fullmatch(r"(?:sha256:)?[0-9a-fA-F]{64}", digest):
            raise ValueError("installed Ollama model lacks a stable SHA256 digest")
        _reject_remote(entry)
        return entry

    def _check_current_model(self):
        entry = self._installed_model()
        if entry["digest"] != self.transport_identity["model_digest"]:
            raise ValueError("installed Ollama model digest changed after preflight")

    def preflight(self):
        """Identify the installed vision model without loading it or generating."""
        self.transport_identity = None
        version = self._json_request("/api/version")
        entry = self._installed_model()
        shown = self._json_request("/api/show", {"model": self.model})
        _reject_remote(shown)
        capabilities = shown.get("capabilities")
        if capabilities is not None and (not isinstance(capabilities, list) or "vision" not in capabilities):
            raise ValueError("installed Ollama model does not advertise vision capability")
        if not isinstance(version.get("version"), str) or not version["version"].strip():
            raise ValueError("Ollama version identity is missing")
        self.transport_identity = dict(
            adapter=ADAPTER, provider="ollama", locality="local", endpoint=self.endpoint, model=self.model,
            num_ctx=self.num_ctx, timeout=self.timeout, keep_alive=self.keep_alive,
            temperature=0, format=POLICY, focused_num_ctx_cap=4096, focused_output_cap=512, ollama_version=version["version"],
            model_digest=entry["digest"], model_details=copy.deepcopy(shown.get("details", entry.get("details"))),
            capabilities=copy.deepcopy(capabilities),
            model_metadata_sha256=hashlib.sha256(json.dumps(shown, ensure_ascii=False, sort_keys=True,
                                               separators=(",", ":")).encode("utf-8")).hexdigest())
        return copy.deepcopy(self.transport_identity)

    def __call__(self, prompt, images, *, max_output_tokens):
        if self.transport_identity is None:
            raise ValueError("Ollama review requires a successful metadata preflight")
        if type(max_output_tokens) is not int or max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be a positive integer")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("review prompt must be nonempty text")
        if not isinstance(images, (list, tuple)) or not images:
            raise ValueError("Ollama visual review requires an ordered collection of images")
        payloads = []
        for image in images:
            encoded = image.get("base64_png") if isinstance(image, dict) else None
            if not isinstance(encoded, str):
                raise ValueError("every review image requires base64_png")
            decoded = base64.b64decode(encoded, validate=True)
            if not decoded.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("review image must contain PNG bytes")
            payloads.append(encoded)
        provider_prompt, response_format, inverse = encode(prompt)
        focused=isinstance(inverse,FocusedMap)
        effective_output=min(max_output_tokens,512) if focused else max_output_tokens
        body = dict(model=self.model, messages=[dict(role="user", content=provider_prompt, images=payloads)],
                    stream=False, format=response_format, keep_alive=self.keep_alive,
                    options=dict(temperature=0, num_ctx=min(self.num_ctx,4096) if focused else self.num_ctx, num_predict=effective_output))
        data = None
        inference_started = False
        try:
            # The mutable tag must still identify the preflight digest. These
            # metadata reads do not load a model or perform inference.
            self._check_current_model()
            inference_started = True
            data = self._json_request("/api/chat", body)
            self._check_current_model()
            if data.get("done") is not True or data.get("done_reason") != "stop":
                raise ValueError("Ollama response did not finish normally")
            returned = data.get("model")
            if not isinstance(returned, str) or _canonical_model(returned) != _canonical_model(self.model):
                raise ValueError("Ollama returned another model")
            raw = data.get("message", {}).get("content")
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("Ollama returned empty/non-text content")
            count = data.get("eval_count")
            if type(count) is int and count > effective_output:
                raise ValueError("Ollama exceeded the requested output ceiling")
        except Exception as exc:
            transport_response = getattr(exc, "review_response", None)
            exc.review_response = (data if data is not None else transport_response if inference_started else None)
            if transport_response is not None and transport_response is not exc.review_response:
                exc.review_transport_response = transport_response
            exc.review_request = body
            exc.review_usage = _usage(exc.review_response)
            exc.review_inference_started = inference_started
            # Truncation or an invalid candidate answer does not prove backend
            # failure. Native errors/empty transport responses do.
            exc.review_backend_unavailable = (isinstance(exc,(urllib.error.URLError,TimeoutError))
                or isinstance(exc.review_response,dict) and (bool(exc.review_response.get('error'))
                    or not exc.review_response.get('model')))
            raise
        # Unknown counters remain unknown; no invented zero usage.
        try:
            normalized = decode(raw, inverse)
        except Exception as exc:
            exc.review_response, exc.review_request, exc.review_usage = data, body, _usage(data)
            exc.review_inference_started = True
            raise
        return dict(raw=normalized, usage=_usage(data), response=data, request=body)
