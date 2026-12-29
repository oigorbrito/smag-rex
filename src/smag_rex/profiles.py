"""Named policy profiles (donor profiles.mjs).

Unknown names resolve to "safe", the least capable profile. Legacy names map to canonical ones.
The donor resolves names with JavaScript property lookup, so prototype names such as "constructor" and "toString"
are treated as legacy aliases and crash the loader. The port uses exact dictionary membership: those names resolve to
"safe". This is a deliberate divergence, recorded in ADR-0042 and tested.
"""

from __future__ import annotations

from typing import Any

DEFAULT_IGNORE = [".pytest_cache", "**/.pytest_cache"]

BUILT_IN_PROFILES: dict = {
    "safe": {
        "policy": {
            "allow": ["**"],
            "deny": [
                ".git/**", ".env", ".env.*", "**/*.key", "**/*.pem", "**/*.p12", "**/*.pfx", "**/*.secret",
                "node_modules/**", "dist/**", "build/**", ".smag/**",
            ],
            "overrides": [],
            "ignore": DEFAULT_IGNORE,
        },
        "approval": {"required": False},
        "budget": None,
        "risk": None,
        "maxTurns": 30,
        "maxCostUsd": None,
    },
    "docs": {
        "policy": {
            "allow": ["docs/**", "*.md", "*.mdx", "*.txt", "*.rst"],
            "deny": [
                "**/*.ts", "**/*.js", "**/*.mjs", "**/*.cjs", "**/*.py", "**/*.go", "**/*.rs", "**/*.cs",
                ".env", "**/*.key", "**/*.pem", ".git/**",
            ],
            "overrides": [],
            "ignore": DEFAULT_IGNORE,
        },
        "approval": {"required": False},
        "budget": None,
        "risk": None,
        "maxTurns": 20,
        "maxCostUsd": None,
    },
    "code": {
        "policy": {
            "allow": ["src/**", "lib/**", "test/**", "tests/**", "spec/**", "*.ts", "*.js", "*.mjs"],
            "deny": [
                ".git/**", ".env", ".env.*", "**/*.key", "**/*.pem", "**/*.p12", "**/*.pfx", "**/*.secret",
                "node_modules/**", ".smag/**",
            ],
            "overrides": [],
            "ignore": DEFAULT_IGNORE,
        },
        "approval": {"required": False},
        "budget": None,
        "risk": None,
        "maxTurns": 20,
        "maxCostUsd": None,
    },
    "destructive": {
        "policy": {
            "allow": ["**"],
            "deny": [".git/**", "**/*.key", "**/*.pem", "**/*.secret"],
            "overrides": [],
            "ignore": DEFAULT_IGNORE,
        },
        "approval": {"required": True},
        "budget": None,
        "risk": None,
        "maxTurns": 50,
        "maxCostUsd": None,
    },
}

LEGACY_ALIASES = {
    "strict": "code",
    "standard": "safe",
    "permissive": "destructive",
    "readonly": "safe",
}


def resolve_profile(name: Any) -> dict:
    """Donor resolveProfile: {profile, resolvedName, wasUnknown, wasAlias}. Non-string names resolve to "safe"."""
    if isinstance(name, str) and name in LEGACY_ALIASES:
        aliased = LEGACY_ALIASES[name]
        return {
            "profile": BUILT_IN_PROFILES[aliased],
            "resolvedName": aliased,
            "wasUnknown": False,
            "wasAlias": True,
            "originalName": name,
        }
    resolved = name if isinstance(name, str) and name in BUILT_IN_PROFILES else "safe"
    return {
        "profile": BUILT_IN_PROFILES[resolved],
        "resolvedName": resolved,
        "wasUnknown": resolved != name,
        "wasAlias": False,
    }
