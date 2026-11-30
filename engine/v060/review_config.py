"""Explicit local review configuration; external credentials never select a provider."""
import json
from pathlib import Path
from typing import Any

from .cloud_client import _base_url, _reasoning_effort


DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "review_config.json"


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


def resolve_review(path=None, *, review=None, model=None, max_calls=None,
                   output_token_budget=None, input_token_estimate_budget=None,
                   per_call_output_tokens=None, hermes_root=None, hermes_python=None):
    """Return effective settings, with a file-only gate for external review."""
    def offline(global_toc=False):
        for name, value in (("max_calls", max_calls), ("output_token_budget", output_token_budget),
                            ("input_token_estimate_budget", input_token_estimate_budget)):
            if value is not None:
                _integer(value, name)
        if per_call_output_tokens is not None:
            _integer(per_call_output_tokens, "per_call_output_tokens", 1)
        return dict(provider="offline", model="offline", max_calls=0, output_token_budget=0,
                    input_token_estimate_budget=None, per_call_output_tokens=per_call_output_tokens or 2048,
                    global_toc=global_toc)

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
    return result
