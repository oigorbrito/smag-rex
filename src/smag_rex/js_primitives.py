"""JavaScript value primitives used by every port: ``??``, ``||`` and truthiness (one definition for the repository).

``None`` is JavaScript null; ``UNDEFINED`` is JavaScript undefined. Both are nullish for ``??``. Truthiness follows
JavaScript: null, undefined, false, 0, NaN and the empty string are falsy. This module depends only on js_undefined, so
every other module can import it without a cycle.
"""

from __future__ import annotations

import math
from typing import Any

from .js_undefined import UNDEFINED

__all__ = ["is_nullish", "nullish", "nullish_chain", "js_truthy", "js_or", "js_or_chain"]


def is_nullish(value: Any) -> bool:
    return value is None or value is UNDEFINED


def nullish(value: Any, default: Any) -> Any:
    """JavaScript ``value ?? default``."""
    return default if is_nullish(value) else value


def nullish_chain(*values: Any) -> Any:
    """JavaScript ``a ?? b ?? c``: the first value that is neither null nor undefined, else null."""
    for value in values:
        if not is_nullish(value):
            return value
    return None


def js_truthy(value: Any) -> bool:
    if value is None or value is False or value is UNDEFINED:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0 and not (isinstance(value, float) and math.isnan(value))
    if isinstance(value, str):
        return value != ""
    return True


def js_or(value: Any, default: Any) -> Any:
    """JavaScript ``value || default``."""
    return value if js_truthy(value) else default


def js_or_chain(*values: Any) -> Any:
    """JavaScript ``a || b || c``: the first truthy value, else the last."""
    for value in values[:-1]:
        if js_truthy(value):
            return value
    return values[-1]
