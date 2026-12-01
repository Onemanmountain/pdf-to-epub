"""Explicit local review configuration; external credentials never select a provider."""
import json
import os
from pathlib import Path
from typing import Any

from .cloud_client import _api_key_is_valid, _base_url, _reasoning_effort


DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "review_config.json"
_CLOUD = {"nous": "external", "openai_compat": "openai_compat"}
_UNSET = object()


def _integer(value, name, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value.strip()


def _boolean(value, name):
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")
    return value


def _bounded(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
    return value


def _max_candidates(value):
    if value is None or (type(value) is int and value == 0):
        return None
    return _bounded(value, "text_screen.max_candidates", 1, 1000)


def _min_confidence(value):
    if value not in ("high", "medium"):
        raise ValueError("text_screen.min_confidence must be high or medium")
    return value


def _text_screen(config, primary, *, enabled=None, provider=None, model=None,
                 max_candidates=_UNSET, min_confidence=None):
    values = config.get("text_screen", {})
    if not isinstance(values, dict):
        raise ValueError("text_screen must be an object")
    enabled = _boolean(values.get("enabled", False) if enabled is None else enabled, "text_screen.enabled")
    configured_provider = values.get("provider", primary["provider"])
    provider = configured_provider if provider is None else provider
    if provider not in ("nous", "openai_compat", "ollama"):
        raise ValueError("text_screen.provider must be nous, openai_compat, or ollama")
    if provider != configured_provider:
        # Connection information, concurrency and model are specific to a provider.
        values = {k: values[k] for k in ("max_candidates", "min_confidence", "chunk_chars") if k in values}
    default_workers, worker_limit = (1, 2) if provider == "ollama" else (3, 8)
    default_model = {"nous": "openai/gpt-6-luna", "ollama": "qwen3:8b"}.get(provider, primary["model"])
    raw_cap = values.get("max_candidates", 200) if max_candidates is _UNSET else max_candidates
    raw_conf = values.get("min_confidence", "high") if min_confidence is None else min_confidence
    result = dict(enabled=enabled, provider=provider,
                  model=_text(values.get("model", default_model) if model is None else model, "text_screen.model"),
                  reasoning_effort=_reasoning_effort(values.get("reasoning_effort", "none")),
                  max_candidates=_max_candidates(raw_cap),
                  min_confidence=_min_confidence(raw_conf),
                  chunk_chars=_bounded(values.get("chunk_chars", 3000), "text_screen.chunk_chars", 500, 12000),
                  max_workers=_bounded(values.get("max_workers", default_workers), "text_screen.max_workers", 1, worker_limit))
    if enabled and provider == "ollama":
        options = config.get("ollama", {})
        options = options if isinstance(options, dict) else {}
        options = options | values
        return result | dict(endpoint=_text(options.get("endpoint", "http://127.0.0.1:11434"), "text_screen.endpoint"),
            num_ctx=_integer(options.get("num_ctx", 8192), "text_screen.num_ctx", 1),
            timeout=_integer(options.get("timeout", 180), "text_screen.timeout", 1),
            keep_alive=_text(options.get("keep_alive", "5m"), "text_screen.keep_alive"))
    if not enabled:
        return result
    section = config.get(_CLOUD[provider])
    section = section if isinstance(section, dict) else {}
    if "timeout" in values or primary["provider"] != provider:
        result["timeout"] = _integer(values.get("timeout", section.get("timeout", 180)), "text_screen.timeout", 1)
    authorized = primary["provider"] == provider or section.get("enabled") is True
    if provider == "nous":
        # Paths identify the Hermes runtime, not credentials or consent to use them.
        if not authorized:
            raise ValueError("text_screen Nous requires external.enabled=true")
        if any(key in values for key in ("api_key", "api_key_env", "base_url")):
            raise ValueError("text_screen Nous uses only its fixed endpoint and Hermes authentication")
        for key in ("hermes_root", "hermes_python"):
            result[key] = values.get(key, primary.get(key) or section.get(key))
    else:
        # A distinct endpoint cannot inherit credentials approved for another origin.
        base = _base_url(values.get("base_url", section.get("base_url")))
        explicit = "api_key" in values or "api_key_env" in values
        if values.get("base_url") is not None and not explicit and base != _base_url(section.get("base_url")):
            raise ValueError("text_screen endpoint override requires its own credentials")
        source = values if explicit or not authorized else primary if primary["provider"] == provider else section
        key, env = source.get("api_key"), source.get("api_key_env")
        if env is not None and (not isinstance(env, str) or not env or any(c.isspace() or c in "=\x00" for c in env)):
            raise ValueError("invalid text_screen.api_key_env")
        if ((key is not None and not _api_key_is_valid(key)) or (key is None and not env)
                or (not authorized and key is None and not _api_key_is_valid(os.environ.get(env or "")))):
            raise ValueError("text_screen needs an enabled openai_compat section or explicit valid credentials")
        result["base_url"] = base
        if key is not None:
            result["api_key"] = key
        else:
            result["api_key_env"] = env
    return result


def resolve_review(path=None, *, review=None, model=None, max_calls=None,
                   output_token_budget=None, input_token_estimate_budget=None,
                   per_call_output_tokens=None, hermes_root=None, hermes_python=None,
                   text_screen=None, screen_provider=None, screen_model=None,
                   screen_max_candidates=None, screen_min_confidence=None):
    """Return effective settings, with a file-only gate for external review."""
    if screen_max_candidates is not None:
        _max_candidates(screen_max_candidates)
    if screen_min_confidence is not None:
        _min_confidence(screen_min_confidence)
    def offline(global_toc=False):
        if text_screen:
            raise ValueError("text screening requires a visual review backend; offline makes no model requests")
        for name, value in (("max_calls", max_calls), ("output_token_budget", output_token_budget),
                            ("input_token_estimate_budget", input_token_estimate_budget)):
            if value is not None:
                _integer(value, name)
        if per_call_output_tokens is not None:
            _integer(per_call_output_tokens, "per_call_output_tokens", 1)
        return dict(provider="offline", model="offline", max_calls=0, output_token_budget=0,
                    input_token_estimate_budget=None, per_call_output_tokens=per_call_output_tokens or 2048,
                    global_toc=global_toc, text_screen=dict(enabled=False))

    if review == "offline":
        # Explicit offline skips the file, even if absent or invalid.
        return offline()
    location = Path(path or DEFAULT_CONFIG).resolve()
    try:
        config = json.loads(location.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read review configuration {location}: {exc}; use --review offline to skip model review") from exc
    if not isinstance(config, dict):
        raise ValueError("review configuration must be a JSON object")
    configured = config.get("provider")
    provider = review or configured
    providers = ("offline", "ollama", "nous", "openai_compat")
    if configured not in providers or provider not in providers:
        raise ValueError("review provider must be offline, ollama, nous, or openai_compat")
    global_toc = _boolean(config.get("global_toc", provider != "offline"), "global_toc")
    if provider == "offline":
        return offline(global_toc)
    cloud = provider in ("nous", "openai_compat")
    section = "external" if provider == "nous" else provider
    if cloud:
        options = config.get(section)
        if (configured != provider or not isinstance(options, dict)
                or options.get("enabled", provider == "openai_compat") is not True):
            if provider == "nous":
                raise ValueError("External review is disabled: manually set provider=nous and external.enabled=true in review_config.json")
            raise ValueError("OpenAI-compatible review needs provider=openai_compat and an enabled openai_compat object in review_config.json")
        budget = options
    else:
        options = config.get("ollama")
        budget = config.get("local_budget")
        if not isinstance(options, dict) or not isinstance(budget, dict):
            raise ValueError("Ollama review needs ollama and local_budget objects in review_config.json")
    result: dict[str, Any] = dict(provider=provider, global_toc=global_toc,
                                 model=_text(model if model is not None else options.get("model"), f"{provider}.model"))
    result["max_workers"] = _bounded(options.get("max_workers", 3 if cloud else 1),
                                     f"{section}.max_workers", 1, 8 if cloud else 2)
    for name, override, minimum in (("max_calls", max_calls, 1), ("output_token_budget", output_token_budget, 1),
                                    ("per_call_output_tokens", per_call_output_tokens, 1)):
        result[name] = _integer(budget.get(name) if override is None else override, name, minimum)
        if cloud and result[name] > _integer(budget.get(name), f"{section}.{name}", minimum):
            raise ValueError(f"{name} exceeds the external budget approved in review_config.json; edit the file to authorize an increase")
    file_estimate = budget.get("input_token_estimate_budget")
    estimate = file_estimate if input_token_estimate_budget is None else input_token_estimate_budget
    result["input_token_estimate_budget"] = None if estimate is None else _integer(estimate, "input_token_estimate_budget")
    if (cloud and file_estimate is not None and _integer(file_estimate, f"{section}.input_token_estimate_budget") > 0
            and estimate > file_estimate):
        raise ValueError("input_token_estimate_budget exceeds the external budget approved in review_config.json; edit the file to authorize an increase")
    if provider == "ollama":
        result.update(endpoint=_text(options.get("endpoint"), "ollama.endpoint").rstrip("/"),
                      num_ctx=_integer(options.get("num_ctx"), "ollama.num_ctx", 1),
                      image_max_edge=_integer(options.get("image_max_edge", 1600), "ollama.image_max_edge", 512),
                      timeout=_integer(options.get("timeout"), "ollama.timeout", 1),
                      keep_alive=_text(options.get("keep_alive", "5m"), "ollama.keep_alive"))
    if cloud:
        result.update(text_model=_text(options.get("text_model", result["model"]), f"{section}.text_model"),
                      reasoning_effort=_reasoning_effort(options.get("reasoning_effort", "low")),
                      image_max_edge=_integer(options.get("image_max_edge", 1600), f"{section}.image_max_edge", 512),
                      timeout=_integer(options.get("timeout", 180), f"{section}.timeout", 1),
                      use_compact_protocol=_boolean(options.get("use_compact_protocol", True), f"{section}.use_compact_protocol"))
    if provider == "nous":
        result.update(hermes_root=hermes_root or options.get("hermes_root"),
                      hermes_python=hermes_python or options.get("hermes_python"))
    if provider == "openai_compat":
        result["base_url"] = _base_url(_text(options.get("base_url"), "openai_compat.base_url"))
        for key in ("api_key", "api_key_env"):
            if options.get(key) is not None:
                result[key] = _text(options[key], f"openai_compat.{key}")
        if not (result.get("api_key") or result.get("api_key_env")):
            raise ValueError("openai_compat requires api_key or api_key_env")
    screen_overrides = dict(enabled=text_screen, provider=screen_provider, model=screen_model,
                            min_confidence=screen_min_confidence)
    if screen_max_candidates is not None:
        screen_overrides["max_candidates"] = screen_max_candidates
    result["text_screen"] = _text_screen(config, result, **screen_overrides)
    return result
