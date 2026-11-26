"""Explicit local review configuration; external credentials never select a provider."""
import json
from pathlib import Path


DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "review_config.json"


def _integer(value, name, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value.strip()


def resolve_review(path=None, *, review=None, model=None, max_calls=None,
                   output_token_budget=None, input_token_estimate_budget=None,
                   per_call_output_tokens=None, hermes_root=None, hermes_python=None):
    """Return effective settings, with a file-only gate for external review."""
    if review == "offline":
        # An explicit offline command remains usable even if a config file is absent.
        for name, value in (("max_calls", max_calls), ("output_token_budget", output_token_budget),
                            ("input_token_estimate_budget", input_token_estimate_budget)):
            if value is not None:
                _integer(value, name)
        if per_call_output_tokens is not None:
            _integer(per_call_output_tokens, "per_call_output_tokens", 1)
        return dict(provider="offline", model="offline", max_calls=0, output_token_budget=0,
                    input_token_estimate_budget=None, per_call_output_tokens=per_call_output_tokens or 2048)
    location = Path(path or DEFAULT_CONFIG).resolve()
    try:
        config = json.loads(location.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read review configuration {location}: {exc}; use --review offline to skip model review") from exc
    if not isinstance(config, dict):
        raise ValueError("review configuration must be a JSON object")
    configured = config.get("provider")
    provider = review or configured
    if configured not in ("offline", "ollama", "nous") or provider not in ("offline", "ollama", "nous"):
        raise ValueError("review provider must be offline, ollama, or nous")
    if provider == "offline":
        return resolve_review(review="offline", max_calls=max_calls, output_token_budget=output_token_budget,
                              input_token_estimate_budget=input_token_estimate_budget,
                              per_call_output_tokens=per_call_output_tokens)
    if provider == "nous":
        options = config.get("external")
        if configured != "nous" or not isinstance(options, dict) or options.get("enabled") is not True:
            raise ValueError("External review is disabled: manually set provider=nous and external.enabled=true in review_config.json")
        # External CLI options may only narrow a budget explicitly approved in the file.
        _integer(options.get("max_calls"), "external.max_calls", 1)
        _integer(options.get("output_token_budget"), "external.output_token_budget", 1)
        budget = options
    else:
        options = config.get("ollama")
        budget = config.get("local_budget")
        if not isinstance(options, dict) or not isinstance(budget, dict):
            raise ValueError("Ollama review needs ollama and local_budget objects in review_config.json")
    result = dict(provider=provider,
                  model=_text(model if model is not None else options.get("model"), f"{provider}.model"))
    for name, override, minimum in (("max_calls", max_calls, 1), ("output_token_budget", output_token_budget, 1),
                                    ("per_call_output_tokens", per_call_output_tokens, 1)):
        result[name] = _integer(budget.get(name) if override is None else override, name, minimum)
        if provider == "nous" and result[name] > _integer(budget.get(name), f"external.{name}", minimum):
            raise ValueError(f"{name} exceeds the external budget approved in review_config.json; edit the file to authorize an increase")
    estimate = budget.get("input_token_estimate_budget") if input_token_estimate_budget is None else input_token_estimate_budget
    result["input_token_estimate_budget"] = None if estimate is None else _integer(estimate, "input_token_estimate_budget")
    if provider == "ollama":
        result.update(endpoint=_text(options.get("endpoint"), "ollama.endpoint").rstrip("/"),
                      num_ctx=_integer(options.get("num_ctx"), "ollama.num_ctx", 1),
                      image_max_edge=_integer(options.get("image_max_edge", 1600), "ollama.image_max_edge", 512),
                      timeout=_integer(options.get("timeout"), "ollama.timeout", 1),
                      keep_alive=_text(options.get("keep_alive", "5m"), "ollama.keep_alive"))
    else:
        result.update(hermes_root=hermes_root or options.get("hermes_root"),
                      hermes_python=hermes_python or options.get("hermes_python"))
    return result
