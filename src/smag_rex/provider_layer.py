"""Responses API provider: one JSON POST per turn, with the source's error mapping.

Ported from smag-governance/src/provider-layer.mjs. The cloud kind sends a Bearer key and refuses to start without one;
the local kind sends none. Error messages match the source. ``usage`` and ``cost`` are normalised as in the source
(the native executor ignores them; they are kept for the provider's own tests).
"""

from __future__ import annotations

import asyncio
import json
import math
import urllib.error
import urllib.request
from typing import Any, Awaitable, Callable, Optional

UNKNOWN_COST = "UNKNOWN_COST"


class ProviderError(Exception):
    pass


def create_responses_provider(
    *,
    kind: str = "cloud",
    provider: Optional[str] = None,
    model: Optional[str] = None,
    api_url: Optional[str] = None,
    api_key: Optional[str] = None,
    fetch_impl: Optional[Callable[..., Awaitable[tuple]]] = None,
) -> dict:
    kind = kind if kind is not None else "cloud"
    resolved_provider = provider if provider is not None else ("local-responses" if kind == "local" else "openai-responses")
    resolved_model = model if model is not None else "unknown-model"
    if not api_url:
        raise TypeError("provider apiUrl is required")
    if kind == "cloud" and not api_key:
        raise RuntimeError("cloud provider credentials are required")
    fetch = fetch_impl if fetch_impl is not None else _default_fetch

    async def request(input_: dict, signal: Any = None) -> dict:
        headers = {"content-type": "application/json"}
        if kind == "cloud":
            headers["authorization"] = "Bearer " + str(api_key)
        body = json.dumps({"model": resolved_model, **input_}, separators=(",", ":"), ensure_ascii=False)
        status, text = await fetch(api_url, headers, body)
        try:
            payload = json.loads(text)
        except ValueError:
            raise ProviderError("provider returned non-JSON response (HTTP " + str(status) + ")")
        if not (200 <= status < 300):
            message = None
            if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                message = payload["error"].get("message")
            raise ProviderError("provider request failed: " + (str(message) if message is not None else "HTTP " + str(status)))
        return {
            "payload": payload,
            "usage": normalize_usage(payload.get("usage") if isinstance(payload, dict) else None),
            "cost": normalize_cost(payload.get("cost") if isinstance(payload, dict) else None),
        }

    return {
        "identity": {"provider": resolved_provider, "model": resolved_model, "kind": kind},
        "request": request,
        "dispose": lambda: {"status": "DISPOSED"},
    }


_UNDEFINED = object()


def normalize_usage(usage: Any) -> Optional[dict]:
    if not isinstance(usage, dict):
        return None
    input_tokens = _js_number(_js_nullish(_key(usage, "input_tokens"), _key(usage, "prompt_tokens")))
    output_tokens = _js_number(_js_nullish(_key(usage, "output_tokens"), _key(usage, "completion_tokens")))
    if not _is_finite(input_tokens) and not _is_finite(output_tokens):
        return None
    total = _js_number(_key(usage, "total_tokens"))
    return {
        "inputTokens": input_tokens if _is_finite(input_tokens) else None,
        "outputTokens": output_tokens if _is_finite(output_tokens) else None,
        "totalTokens": total if _is_finite(total) else None,
    }


def normalize_cost(cost: Any) -> Any:
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0:
        return cost
    return UNKNOWN_COST


def _key(obj: dict, name: str) -> Any:
    """Property read that distinguishes an absent key (JavaScript undefined) from null."""
    return obj[name] if name in obj else _UNDEFINED


def _js_nullish(left: Any, right: Any) -> Any:
    """JavaScript ``left ?? right``."""
    return right if left is None or left is _UNDEFINED else left


def _js_number(value: Any) -> float:
    """JavaScript ``Number(value)``. Hex/octal/binary string literals are not reproduced (declared limit)."""
    if value is _UNDEFINED:
        return math.nan
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text == "":
            return 0.0
        try:
            return float(text)
        except ValueError:
            return math.nan
    return math.nan


def _is_finite(value: float) -> bool:
    return math.isfinite(value)


async def _default_fetch(url: str, headers: dict, body: str) -> tuple:
    return await asyncio.to_thread(_post, url, headers, body)


def _post(url: str, headers: dict, body: str) -> tuple:
    request = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=120) as reply:
            return reply.status, reply.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8")
