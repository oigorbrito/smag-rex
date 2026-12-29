"""Project configuration loader (donor config.mjs, loadConfig only).

``smagInit`` is not ported here: it needs project detection, which is not ported yet (GAP). The returned keys keep the
donor's camelCase names, so the loaded configuration and the CLI JSON read the same on both sides.

Donor behaviour kept: a config file that is JSON ``null`` throws (the donor reads a property of null). Any other
non-object JSON reads as an empty object. A policy override is used field by field, and only null/undefined falls back.
"""

from __future__ import annotations

import json
import os
from typing import Any

from .profiles import resolve_profile
from .js_primitives import nullish

CONFIG_FILENAME = os.path.join(".smag", "config.json")


def merge_policy(base: dict, override: Any) -> dict:
    """Donor mergePolicy: a falsy override returns the base; otherwise each field falls back to the base."""
    if not override:
        return base
    fields = override if isinstance(override, dict) else {}
    return {
        "allow": nullish(fields.get("allow"), base["allow"]),
        "deny": nullish(fields.get("deny"), base["deny"]),
        "overrides": nullish(fields.get("overrides"), base["overrides"]),
        "ignore": nullish(fields.get("ignore"), base["ignore"]),
    }


def load_config(directory: str) -> dict:
    config_path = os.path.join(directory, CONFIG_FILENAME)
    file_config: Any = {}
    has_config_file = os.path.exists(config_path)
    if has_config_file:
        with open(config_path, encoding="utf-8") as handle:
            file_config = json.loads(handle.read())
    if file_config is None:
        raise TypeError("config file is JSON null")
    fields = file_config if isinstance(file_config, dict) else {}

    profile_name = nullish(fields.get("profile"), "safe")
    resolved = resolve_profile(profile_name)
    profile = resolved["profile"]
    policy = merge_policy(profile["policy"], fields.get("policy"))

    return {
        "hasConfigFile": has_config_file,
        "configPath": config_path,
        "profileName": resolved["resolvedName"],
        "executor": nullish(fields.get("executor"), None),
        "targetWorkspace": nullish(fields.get("targetWorkspace"), "."),
        "policy": policy,
        "acceptance": nullish(fields.get("acceptance"), None),
        "completion": nullish(fields.get("completion"), {"mode": "mutation-or-acceptance"}),
        "approval": nullish(fields.get("approval"), profile["approval"]),
        "maxTurns": nullish(fields.get("maxTurns"), profile["maxTurns"]),
        "maxCostUsd": nullish(fields.get("maxCostUsd"), profile["maxCostUsd"]),
        "github": nullish(fields.get("github"), None),
        "isolation": nullish(fields.get("isolation"), None),
        "promotionApproval": nullish(fields.get("promotionApproval"), None),
        "miniSwe": nullish(fields.get("miniSwe"), None),
        "sweAgent": nullish(fields.get("sweAgent"), None),
        "routing": nullish(fields.get("routing"), None),
        "harness": nullish(fields.get("harness"), None),
    }
