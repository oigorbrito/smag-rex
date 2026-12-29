"""OpenHands Agent Server bridge (control loop for one conversation at a time).

Ported from smag-governance/src/openhands-agent-server-bridge.mjs.

Declared divergences (ADR-0011):
- Concurrent execute: the source checks ``active`` and only sets it after an ``await`` (mkdtemp), so two calls both
  start a conversation. The port claims the bridge synchronously before any await, so the second call is rejected.
- Pre-aborted signal: the source registers an abort listener, which never fires for a signal already aborted, so the
  run starts anyway. The port returns CANCELLED before creating a conversation or a workspace.

Transport: ``fetch`` is injected as an async callable ``fetch(url, method=, headers=, body=)`` returning a Response
(``status``, ``ok``, ``async json()``). The default uses urllib in a worker thread. An in-flight request is abandoned
(not cancelled at socket level) when the bridge is cancelled; the source's fetch is aborted by the signal. Stated in ADR-0011.
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Awaitable, Callable, Optional

TERMINAL_STATUSES = frozenset(["finished", "error", "stuck"])
DEFAULT_POLL_MS = 250
DEFAULT_TIMEOUT_MS = 120_000
DEFAULT_FINISHED_STABILITY_MS = 30_000
DEFAULT_LIVENESS_TIMEOUT_MS = 30_000
DEFAULT_MAX_CORRECTIVE_TURNS = 2

_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
_SECRET_KEY_RE = re.compile(r"(?:api[_-]?key|token|secret|password|credential)", re.IGNORECASE)


class AbortError(Exception):
    name = "AbortError"


class AbortSignal:
    """Minimal AbortSignal: ``aborted``, ``reason``, ``abort(reason)``, listeners, awaitable ``wait()``."""

    def __init__(self) -> None:
        self.aborted = False
        self.reason: Any = None
        self._listeners: list = []
        self._event: Optional[asyncio.Event] = None

    def abort(self, reason: Any = None) -> None:
        if self.aborted:
            return
        self.aborted = True
        self.reason = reason
        if self._event is not None:
            self._event.set()
        for listener in list(self._listeners):
            listener(reason)

    def add_listener(self, listener: Callable[[Any], None]) -> None:
        self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[Any], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    async def wait(self) -> None:
        if self.aborted:
            return
        if self._event is None:
            self._event = asyncio.Event()
        await self._event.wait()


class Response:
    def __init__(self, status: int, text: str = "") -> None:
        self.status = status
        self._text = text

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    async def json(self) -> Any:
        return json.loads(self._text)


async def _urllib_fetch(url: str, *, method: str, headers: dict, body: Optional[str]) -> Response:
    def run() -> Response:
        data = body.encode("utf-8") if body is not None else None
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                return Response(reply.status, reply.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return Response(error.code, error.read().decode("utf-8", "replace"))

    return await asyncio.to_thread(run)


class _Active:
    def __init__(self, controller: AbortSignal) -> None:
        self.controller = controller
        self.cancel_requested = False
        self.conversation_id: Optional[str] = None


class OpenHandsAgentServerBridge:
    def __init__(
        self,
        *,
        base_url: Any,
        llm: Any,
        session_api_key: Optional[str] = None,
        fetch: Optional[Callable[..., Awaitable[Response]]] = None,
        poll_s: float = DEFAULT_POLL_MS / 1000,
        timeout_s: float = DEFAULT_TIMEOUT_MS / 1000,
        finished_stability_ms: int = DEFAULT_FINISHED_STABILITY_MS,
        liveness_timeout_ms: int = DEFAULT_LIVENESS_TIMEOUT_MS,
        max_corrective_turns: int = DEFAULT_MAX_CORRECTIVE_TURNS,
        workspace_root: Optional[str] = None,
        cleanup_conversation: bool = True,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise TypeError("OpenHands Agent Server bridge requires baseUrl")
        _assert_loopback_base_url(base_url)
        fetch = fetch if fetch is not None else _urllib_fetch
        if not callable(fetch):
            raise TypeError("OpenHands Agent Server bridge requires fetch")
        if not isinstance(llm, dict):
            raise TypeError("OpenHands Agent Server bridge requires non-secret llm config")
        _assert_no_secret_fields(llm)
        self._llm = normalize_openhands_llm_config(llm)
        if not _is_js_integer(finished_stability_ms) or finished_stability_ms < 0:
            raise TypeError("finishedStabilityMs must be a non-negative integer")
        if not _is_js_integer(liveness_timeout_ms) or liveness_timeout_ms <= 0:
            raise TypeError("livenessTimeoutMs must be a positive integer")
        if not _is_js_integer(max_corrective_turns) or max_corrective_turns < 0:
            raise TypeError("maxCorrectiveTurns must be a non-negative integer")

        self._root = base_url.rstrip("/")
        self._session_api_key = session_api_key or None
        self._fetch = fetch
        self._poll_s = poll_s
        self._timeout_ms = timeout_s * 1000
        self._finished_stability_ms = finished_stability_ms
        self._liveness_timeout_ms = liveness_timeout_ms
        self._max_corrective_turns = max_corrective_turns
        self._workspace_root = workspace_root or tempfile.gettempdir()
        self._cleanup_conversation = cleanup_conversation
        self._active: Optional[_Active] = None
        self._background: set = set()

    # ---- public API -------------------------------------------------------------------------------

    async def readiness(self) -> dict:
        response = await self._request("/health", method="GET")
        if not response.ok:
            return {"status": "NOT_READY", "reason": "OpenHands Agent Server health returned HTTP " + str(response.status)}
        return {"status": "READY"}

    async def execute(
        self,
        *,
        task: Any,
        mcp_config: Any,
        harness: Any = None,
        signal: Optional[AbortSignal] = None,
        on_event: Optional[Callable[[Any], None]] = None,
        completion_probe: Optional[Callable[[], Any]] = None,
    ) -> dict:
        if self._active is not None:
            raise RuntimeError("OpenHands Agent Server bridge already has an active conversation")
        if not isinstance(task, str) or not task.strip():
            raise TypeError("OpenHands Agent Server execute requires task")
        if not isinstance(mcp_config, dict):
            raise TypeError("OpenHands Agent Server execute requires SMAG mcpConfig")
        _validate_smag_mcp_config(mcp_config)

        # Divergence (ADR-0011): claim the bridge synchronously, before the first await.
        controller = AbortSignal()
        active = _Active(controller)
        self._active = active
        external_abort: Optional[Callable[[Any], None]] = None
        neutral_workspace: Optional[str] = None
        conversation_id: Optional[str] = None
        try:
            if signal is not None:
                # Divergence (ADR-0011): an already-aborted signal must not start a run.
                if signal.aborted:
                    controller.abort(signal.reason if signal.reason is not None else "cancelled")
                    return _cancelled_outcome(None)

                def external_abort(reason: Any) -> None:
                    controller.abort(reason if reason is not None else "cancelled")

                signal.add_listener(external_abort)

            neutral_workspace = tempfile.mkdtemp(prefix="smag-openhands-agent-", dir=self._workspace_root)
            return await self._run(
                task=task,
                mcp_config=mcp_config,
                harness=harness,
                controller=controller,
                active=active,
                neutral_workspace=neutral_workspace,
                on_event=on_event,
                completion_probe=completion_probe,
            )
        except Exception as error:  # noqa: BLE001 - mirrors the source catch block
            if active.cancel_requested or controller.aborted or _is_abort_error(error):
                return _cancelled_outcome(active.conversation_id)
            raise
        finally:
            if signal is not None and external_abort is not None:
                signal.remove_listener(external_abort)
            if active.conversation_id and self._cleanup_conversation:
                try:
                    await self._delete_conversation(active.conversation_id)
                except Exception:  # noqa: BLE001 - source ignores cleanup failures
                    pass
            if self._active is active:
                self._active = None
            if neutral_workspace is not None:
                shutil.rmtree(neutral_workspace, ignore_errors=True)

    def cancel(self, reason: Any = "cancelled") -> dict:
        if self._active is None:
            return {"status": "CANCEL_UNSUPPORTED", "reason": reason}
        active = self._active
        active.cancel_requested = True
        conversation_id = active.conversation_id
        if conversation_id:
            self._spawn(self._interrupt_conversation(conversation_id))
        active.controller.abort(reason)
        return {"status": "CANCEL_REQUESTED", "reason": reason}

    async def dispose(self) -> None:
        if self._active is None:
            return
        active = self._active
        active.cancel_requested = True
        conversation_id = active.conversation_id
        if conversation_id:
            try:
                await self._interrupt_conversation(conversation_id)
            except Exception:  # noqa: BLE001
                pass
        active.controller.abort("disposed")

    # ---- control loop -----------------------------------------------------------------------------

    async def _run(
        self,
        *,
        task: str,
        mcp_config: dict,
        harness: Any,
        controller: AbortSignal,
        active: _Active,
        neutral_workspace: str,
        on_event: Optional[Callable[[Any], None]],
        completion_probe: Optional[Callable[[], Any]],
    ) -> dict:
        signal = controller
        body = {
            "agent": {
                "kind": "Agent",
                "llm": copy.deepcopy(self._llm),
                "tools": [],
                "include_default_tools": [],
                "agent_context": {
                    "skills": [],
                    "load_user_skills": False,
                    "load_public_skills": False,
                    "load_project_skills": False,
                    "load_memory": False,
                    "registered_marketplaces": [],
                },
                "mcp_config": mcp_config,
            },
            "workspace": {"kind": "LocalWorkspace", "working_dir": neutral_workspace},
            "worktree": False,
            "max_iterations": 80,
            "stuck_detection": True,
            "autotitle": False,
            "initial_message": {
                "role": "user",
                "content": [{"type": "text", "text": render_task(task, harness)}],
                "run": True,
            },
        }
        create_response = await self._request("/api/conversations", method="POST", signal=signal, body=body)
        if create_response.status != 201:
            raise RuntimeError("OpenHands conversation create returned HTTP " + str(create_response.status))
        created = await create_response.json()
        conversation_id = created.get("id") if isinstance(created, dict) else None
        if not isinstance(conversation_id, str) or not conversation_id:
            raise RuntimeError("OpenHands conversation create response missing id")
        active.conversation_id = conversation_id

        seen_events = 0
        event_diagnostics: list = []
        started_at = _now_ms()
        last_progress_at = started_at
        last_status: Optional[str] = None
        finished_since: Optional[float] = None
        corrective_turns = 0

        while True:
            if active.cancel_requested or signal.aborted:
                return _cancelled_outcome(conversation_id)
            if _now_ms() - started_at > self._timeout_ms:
                try:
                    await self._interrupt_conversation(conversation_id)
                except Exception:  # noqa: BLE001
                    pass
                return {"status": "TIMEOUT", "sessionId": conversation_id, "usage": None, "cost": "UNKNOWN_COST"}

            events = await self._fetch_conversation_events(conversation_id, signal)
            for event in events[seen_events:]:
                if on_event is not None:
                    on_event(event)
                event_diagnostics.append(summarize_openhands_event(event))
                if len(event_diagnostics) > 100:
                    event_diagnostics.pop(0)
            if len(events) > seen_events:
                last_progress_at = _now_ms()
            seen_events = max(seen_events, len(events))

            state_response = await self._request(
                "/api/conversations/" + _encode(conversation_id), method="GET", signal=signal
            )
            if not state_response.ok:
                raise RuntimeError("OpenHands conversation state returned HTTP " + str(state_response.status))
            state = await state_response.json()
            status = _js_string(_get(state, "execution_status")).lower()

            if status != last_status:
                last_status = status
                last_progress_at = _now_ms()
                if status != "finished":
                    finished_since = None

            if status == "finished":
                if finished_since is None:
                    finished_since = _now_ms()
                if _now_ms() - finished_since >= self._finished_stability_ms:
                    completion: Any = {"complete": True}
                    if completion_probe is not None:
                        completion = completion_probe()
                        if asyncio.iscoroutine(completion) or isinstance(completion, Awaitable):
                            completion = await completion
                    if not (isinstance(completion, dict) and completion.get("complete") is True) and corrective_turns < self._max_corrective_turns:
                        continued = await self._continue_incomplete_conversation(
                            conversation_id, completion, corrective_turns + 1, self._max_corrective_turns, signal
                        )
                        if not continued.ok:
                            raise RuntimeError("OpenHands corrective continuation returned HTTP " + str(continued.status))
                        corrective_turns += 1
                        last_progress_at = _now_ms()
                        last_status = None
                        finished_since = None
                        continue

                    metrics = extract_metrics(state)
                    return {
                        "status": "PASS",
                        "kind": "openhands-agent-server",
                        "exitStatus": status,
                        "sessionId": conversation_id,
                        "usage": metrics["usage"],
                        "cost": metrics["cost"],
                        "correctiveTurns": corrective_turns,
                        "diagnostics": {"state": summarize_openhands_state(state), "events": event_diagnostics},
                    }

            if status in ("error", "stuck"):
                metrics = extract_metrics(state)
                return {
                    "status": "FAILED",
                    "kind": "openhands-agent-server",
                    "exitStatus": status,
                    "sessionId": conversation_id,
                    "usage": metrics["usage"],
                    "cost": metrics["cost"],
                    "diagnostics": {"state": summarize_openhands_state(state), "events": event_diagnostics},
                }

            if status == "waiting_for_confirmation":
                return {
                    "status": "FAILED",
                    "kind": "waiting-for-confirmation",
                    "sessionId": conversation_id,
                    "usage": None,
                    "cost": "UNKNOWN_COST",
                    "diagnostics": {"state": summarize_openhands_state(state), "events": event_diagnostics},
                }

            if status == "paused" and active.cancel_requested:
                return _cancelled_outcome(conversation_id)

            if status != "finished" and _now_ms() - last_progress_at > self._liveness_timeout_ms:
                try:
                    await self._interrupt_conversation(conversation_id)
                except Exception:  # noqa: BLE001
                    pass
                return {
                    "status": "FAILED",
                    "kind": "liveness-timeout",
                    "exitStatus": status or "unknown",
                    "sessionId": conversation_id,
                    "usage": None,
                    "cost": "UNKNOWN_COST",
                    "diagnostics": {"state": summarize_openhands_state(state), "events": event_diagnostics},
                }

            await _sleep(self._poll_s, signal)

    # ---- HTTP helpers -----------------------------------------------------------------------------

    async def _request(self, route: str, *, method: str = "GET", signal: Optional[AbortSignal] = None, body: Any = None) -> Response:
        headers = {"Accept": "application/json"}
        if self._session_api_key:
            headers["X-Session-API-Key"] = self._session_api_key
        text = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            text = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        pending = self._fetch(self._root + route, method=method, headers=headers, body=text)
        if signal is None:
            return await pending
        return await _race_abort(pending, signal)

    async def _fetch_conversation_events(self, conversation_id: str, signal: AbortSignal) -> list:
        events: list = []
        page_id: Optional[str] = None
        pages = 0
        while pages < 20:
            query = {"limit": "100"}
            if page_id:
                query["page_id"] = page_id
            response = await self._request(
                "/api/conversations/" + _encode(conversation_id) + "/events/search?" + urllib.parse.urlencode(query),
                method="GET",
                signal=signal,
            )
            if not response.ok:
                return events
            raw = await response.json()
            events.extend(normalize_events(raw))
            next_page = raw.get("next_page_id") if isinstance(raw, dict) else None
            page_id = next_page if isinstance(next_page, str) and next_page else None
            pages += 1
            if not page_id:
                break
        return events

    async def _continue_incomplete_conversation(self, conversation_id: str, completion: Any, attempt: int, limit: int, signal: AbortSignal) -> Response:
        trajectory = _get(completion, "trajectory") or {}
        message = " ".join([
            "SMAG execution is incomplete. Continue the existing task; do not declare completion yet.",
            "Governed progress: observations=" + _js_number_string(_js_number(_or_default(_get(trajectory, "observations"), 0)))
            + ", mutations=" + _js_number_string(_js_number(_or_default(_get(trajectory, "mutations"), 0)))
            + ", postMutationObservations=" + _js_number_string(_js_number(_or_default(_get(trajectory, "postMutationObservations"), 0))) + ".",
            "Complete the required mutation if still pending, re-observe the changed area, then call smag_submit.",
            "Do not return a final prose answer before smag_submit succeeds.",
            "Corrective continuation " + str(attempt) + " of " + str(limit) + ".",
        ])
        return await self._request(
            "/api/conversations/" + _encode(conversation_id) + "/events",
            method="POST",
            signal=signal,
            body={"role": "user", "content": [{"type": "text", "text": message}], "run": True},
        )

    async def _interrupt_conversation(self, conversation_id: str) -> Response:
        return await self._request("/api/conversations/" + _encode(conversation_id) + "/interrupt", method="POST")

    async def _delete_conversation(self, conversation_id: str) -> Response:
        return await self._request("/api/conversations/" + _encode(conversation_id), method="DELETE")

    def _spawn(self, awaitable: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(awaitable)
        self._background.add(task)
        task.add_done_callback(self._background.discard)


# ---- module-level helpers ---------------------------------------------------------------------------


def _now_ms() -> float:
    return asyncio.get_running_loop().time() * 1000


async def _race_abort(awaitable: Awaitable[Any], signal: AbortSignal) -> Any:
    if signal.aborted:
        raise AbortError("aborted")
    task = asyncio.ensure_future(awaitable)
    abort_task = asyncio.ensure_future(signal.wait())
    try:
        done, _ = await asyncio.wait({task, abort_task}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        abort_task.cancel()
    if task in done:
        return task.result()
    task.cancel()
    raise AbortError("aborted")


async def _sleep(seconds: float, signal: AbortSignal) -> None:
    if signal.aborted:
        raise AbortError("aborted")
    await _race_abort(asyncio.sleep(seconds), signal)


def _is_abort_error(error: BaseException) -> bool:
    return getattr(error, "name", None) == "AbortError" or isinstance(error, AbortError)


def _cancelled_outcome(conversation_id: Optional[str]) -> dict:
    return {"status": "CANCELLED", "sessionId": conversation_id or None, "usage": None, "cost": "UNKNOWN_COST"}


def _encode(value: str) -> str:
    # encodeURIComponent leaves these characters unescaped.
    return urllib.parse.quote(value, safe="-_.!~*'()")


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else None


def _or_default(value: Any, default: Any) -> Any:
    return default if value is None else value


def _js_string(value: Any) -> str:
    # String(x ?? "") for the cases used here: None -> "", strings as-is, others via JSON-like text.
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _js_number(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def _js_number_string(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value.is_integer():
        return str(int(value))
    return repr(value)


def _is_js_integer(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value) and value.is_integer()


def _assert_no_secret_fields(value: Any, path: tuple = ()) -> None:
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, list):
        items = ((str(index), child) for index, child in enumerate(value))
    else:
        return
    for key, child in items:
        next_path = path + (key,)
        if _SECRET_KEY_RE.search(str(key)):
            raise RuntimeError("OpenHands Agent Server llm config must not contain secrets: " + ".".join(next_path))
        _assert_no_secret_fields(child, next_path)


def _assert_loopback_base_url(value: str) -> None:
    try:
        url = _parse_url(value)
    except ValueError:
        raise TypeError("OpenHands Agent Server bridge baseUrl must be a valid URL")
    if url["scheme_bare"] != "http":
        raise RuntimeError("OpenHands Agent Server bridge requires host-local http")
    if (url["hostname"] or "").lower() not in _LOOPBACK_HOSTS:
        raise RuntimeError("OpenHands Agent Server bridge requires a host-local Agent Server")
    if url["username"] or url["password"]:
        raise RuntimeError("OpenHands Agent Server bridge baseUrl must not contain credentials")


def _parse_url(value: str) -> dict:
    """Parse like WHATWG URL for the cases used here; raises ValueError when there is no scheme or host."""
    parts = urllib.parse.urlsplit(value)
    if not parts.scheme or (parts.scheme in ("http", "https") and not parts.hostname):
        raise ValueError("Invalid URL")
    try:
        port = parts.port
    except ValueError as error:
        raise ValueError("Invalid URL") from error
    return {
        "scheme": parts.scheme.lower() + ":",
        "scheme_bare": parts.scheme.lower(),
        "hostname": parts.hostname,
        "port": port,
        "username": parts.username,
        "password": parts.password,
        "path": parts.path or "/",
        "query": parts.query,
        "fragment": parts.fragment,
    }


def _url_to_string(parts: dict) -> str:
    host = parts["hostname"].lower()
    if ":" in host:
        host = "[" + host + "]"
    port = parts["port"]
    default_port = {"http": 80, "https": 443}.get(parts["scheme_bare"])
    netloc = host + (":" + str(port) if port is not None and port != default_port else "")
    text = parts["scheme_bare"] + "://" + netloc + (parts["path"] or "/")
    if parts["query"]:
        text += "?" + parts["query"]
    if parts["fragment"]:
        text += "#" + parts["fragment"]
    return text


def _validate_smag_mcp_config(value: dict) -> None:
    names = list(value.keys())
    if len(names) != 1 or names[0] != "smag":
        raise RuntimeError("OpenHands SMAG authority mode requires exactly one MCP server named smag")
    server = value["smag"]
    if not isinstance(server, dict):
        raise TypeError("OpenHands SMAG MCP server config must be an object")
    if server.get("transport") != "streamable-http":
        raise RuntimeError("OpenHands SMAG MCP server must use streamable-http")
    try:
        url = _parse_url(server.get("url")) if isinstance(server.get("url"), str) else None
        if url is None:
            raise ValueError("no url")
    except ValueError:
        raise RuntimeError("OpenHands SMAG MCP server URL is invalid")
    if url["scheme"] != "http:":
        raise RuntimeError("OpenHands SMAG MCP loopback must use http")
    if url["hostname"] != "127.0.0.1":
        raise RuntimeError("OpenHands SMAG MCP server must bind to 127.0.0.1")
    if url["path"] != "/mcp":
        raise RuntimeError("OpenHands SMAG MCP server path must be /mcp")

    headers = server.get("headers") or {}
    header_names = list(headers.keys())
    if len(header_names) != 1 or header_names[0].lower() != "authorization":
        raise RuntimeError("OpenHands SMAG MCP server requires exactly one Authorization header")
    authorization = headers[header_names[0]]
    if not isinstance(authorization, str) or not authorization.startswith("Bearer ") or len(authorization) < 24:
        raise RuntimeError("OpenHands SMAG MCP server requires an ephemeral Bearer token")

    allowed = {"url", "transport", "headers"}
    for key in server:
        if key not in allowed:
            raise RuntimeError("OpenHands SMAG MCP server config contains unsupported field: " + str(key))


def normalize_openhands_llm_config(value: dict) -> dict:
    normalized = copy.deepcopy(value)
    model = normalized.get("model") if isinstance(normalized.get("model"), str) else ""

    if model.startswith("ollama_chat/"):
        base_url_value = normalized.get("base_url")
        raw_base = base_url_value.strip() if isinstance(base_url_value, str) and base_url_value.strip() else "http://127.0.0.1:11434"
        base = _parse_or_throw(raw_base)
        if base["hostname"].lower() not in _LOOPBACK_HOSTS:
            raise RuntimeError("OpenHands Ollama endpoint must remain host-local")
        normalized["base_url"] = _strip_one_trailing_slash(_url_to_string(base))
        normalized["api_key"] = "ollama"
        normalized["reasoning_effort"] = "none"
        normalized["api_mode"] = "chat"
        return normalized

    if model.startswith("ollama/"):
        served = model[len("ollama/"):]
        normalized["model"] = "openai/" + served
        raw_base = None
        if isinstance(normalized.get("base_url"), str) and normalized["base_url"].strip():
            raw_base = normalized["base_url"].strip()
        elif isinstance(normalized.get("ollama_base_url"), str) and normalized["ollama_base_url"].strip():
            raw_base = normalized["ollama_base_url"].strip()
        else:
            raw_base = "http://127.0.0.1:11434"
        base = _parse_or_throw(raw_base)
        if base["hostname"].lower() not in _LOOPBACK_HOSTS:
            raise RuntimeError("OpenHands Ollama compatibility endpoint must remain host-local")
        base["path"] = "/v1"
        base["query"] = ""
        base["fragment"] = ""
        normalized["base_url"] = _strip_one_trailing_slash(_url_to_string(base))
        normalized["api_key"] = "local-llm"
        normalized["api_mode"] = "chat"
        normalized.pop("ollama_base_url", None)
        normalized.pop("reasoning_effort", None)

    return normalized


def _strip_one_trailing_slash(text: str) -> str:
    return text[:-1] if text.endswith("/") else text


def _parse_or_throw(raw: str) -> dict:
    try:
        return _parse_url(raw)
    except ValueError as error:
        raise TypeError(str(error)) from error


def render_task(task: str, harness: Any = None) -> str:
    lines = [
        "SMAG execution contract — follow this sequence before solving the task:",
        "- YOUR FIRST TOOL CALL MUST BE smag_list with path '.'. Do not mutate first.",
        "- Required order: (1) smag_list '.'; (2) inspect further with smag_read or smag_search if needed; (3) mutate with smag_write or smag_replace; (4) re-observe the changed area with smag_read/list/search; (5) call smag_submit.",
        "- Never call smag_write or smag_replace before at least one successful SMAG observation.",
        "- If a SMAG tool returns an error, correct the sequence and continue. Do not stop or answer in prose while the required sequence is incomplete.",
        "- smag_submit is the only governed completion signal exposed in this mode.",
        "- Use only the SMAG MCP tools exposed to this agent. SMAG owns audit, acceptance, approval and promotion.",
        "",
        "Task:",
        task.strip(),
    ]
    rendered = _get(_get(harness, "repository"), "rendered")
    if isinstance(rendered, str) and rendered:
        lines.extend(["", "Policy-filtered repository map:", rendered])
    return "\n".join(lines)


def normalize_events(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("events", "items"):
            if isinstance(value.get(key), list):
                return value[key]
    return []


def extract_metrics(state: Any) -> dict:
    usage_to_metrics = _get(_get(state, "stats"), "usage_to_metrics")
    if not isinstance(usage_to_metrics, dict):
        return {"usage": None, "cost": "UNKNOWN_COST"}
    accumulated = 0.0
    saw_cost = False
    usage: dict = {}
    for key, metrics in usage_to_metrics.items():
        usage[key] = metrics
        cost = _get(metrics, "accumulated_cost")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost):
            accumulated += cost
            saw_cost = True
    return {"usage": usage, "cost": accumulated if saw_cost else "UNKNOWN_COST"}


def summarize_openhands_state(state: Any) -> Optional[dict]:
    if not isinstance(state, dict):
        return None
    return {
        "execution_status": _coalesce(state.get("execution_status")),
        "error": _sanitize_diagnostic_text(_coalesce(state.get("error"), state.get("last_error"), state.get("failure_reason"))),
        "status_message": _sanitize_diagnostic_text(_coalesce(state.get("status_message"), state.get("message"))),
    }


def summarize_openhands_event(event: Any) -> dict:
    if event is None or not isinstance(event, (dict, list)):
        return {"kind": _js_typeof(event)}
    kind = _coalesce(_get(event, "kind"), _get(event, "type"), _get(event, "event_type"))
    source = _coalesce(_get(event, "source"), _get(event, "actor"))
    tool_name = _coalesce(
        _get(event, "tool_name"),
        _get(_get(event, "tool"), "name"),
        _get(_get(event, "action"), "tool_name"),
        _get(_get(event, "tool_call"), "name"),
    )
    message = _get(event, "llm_message")
    tool_calls = _get(message, "tool_calls")
    message_tool_names: list = []
    if isinstance(tool_calls, list):
        for call in tool_calls:
            name = _coalesce(_get(call, "name"), _get(_get(call, "function"), "name"))
            if name:
                message_tool_names.append(str(name))
    error = _coalesce(_get(event, "error"), _get(event, "failure_reason"))
    observation = _get(event, "observation")
    return {
        "kind": None if kind is None else _js_string(kind),
        "source": None if source is None else _js_string(source),
        "toolName": None if tool_name is None else _js_string(tool_name),
        "messageToolNames": message_tool_names,
        "observation": _sanitize_diagnostic_text(observation),
        "error": _sanitize_diagnostic_text(error),
    }


def _coalesce(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _js_typeof(value: Any) -> str:
    if value is None:
        return "object"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return "object"


def _sanitize_diagnostic_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    text = re.sub(r"Bearer\s+[A-Za-z0-9._~-]+", "Bearer [REDACTED]", text, flags=re.IGNORECASE)
    text = re.sub(r'"(?:api[_-]?key|token|secret|password|credential)"\s*:\s*"[^"]*"', '"[REDACTED]"', text, flags=re.IGNORECASE)
    text = re.sub(r"(?:api[_-]?key|token|secret|password|credential)\s*[:=]\s*[^\s,;]+", "[REDACTED]", text, flags=re.IGNORECASE)
    return text[:1000]
