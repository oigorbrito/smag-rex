"""OpenHands Agent Server environment, ported from smag-governance/src/openhands-agent-server-env.mjs.

Copies the base environment without sensitive keys, then sets the server's session, telemetry, persistence,
secret and config variables. Parity: tests/fixtures/openhands_modules_parity.json.
"""

from __future__ import annotations

import os
import re
from typing import Any, Mapping, Optional

SENSITIVE_KEY = re.compile(r"(?:^|_)(?:API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)(?:$|_)", re.IGNORECASE)


def looks_sensitive_environment_key(key: Any) -> bool:
    return bool(SENSITIVE_KEY.search("" if key is None else str(key)))


def build_openhands_agent_server_environment(
    *,
    session_api_key: Any,
    config_path: Any,
    persistence_dir: Any,
    secret_key: Any,
    base_environment: Optional[Mapping[str, str]] = None,
    telemetry_exporter: str = "none",
) -> dict:
    _require_non_empty(session_api_key, "sessionApiKey")
    _require_non_empty(config_path, "configPath")
    _require_non_empty(persistence_dir, "persistenceDir")
    _require_non_empty(secret_key, "secretKey")

    base = dict(os.environ) if base_environment is None else dict(base_environment)
    env = {k: v for k, v in base.items() if not looks_sensitive_environment_key(k)}
    env["SESSION_API_KEY"] = session_api_key
    env["OH_SESSION_API_KEYS_0"] = session_api_key
    env["OH_TELEMETRY_EXPORTER"] = telemetry_exporter
    env["OH_PERSISTENCE_DIR"] = persistence_dir
    env["OH_SECRET_KEY"] = secret_key
    env["OPENHANDS_AGENT_SERVER_CONFIG_PATH"] = config_path
    return env


def _require_non_empty(value: Any, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise TypeError("OpenHands Agent Server environment requires " + name)
