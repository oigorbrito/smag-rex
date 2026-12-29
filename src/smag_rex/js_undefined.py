"""The JavaScript ``undefined`` sentinel, in a leaf module so that every port can import it without cycles (ADR-0027).

``None`` is JavaScript null; ``UNDEFINED`` is JavaScript undefined. Both are falsy in JavaScript.
"""


class _Undefined:
    """JavaScript ``undefined``: a missing member or an absent array element."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNDEFINED"

    def __bool__(self) -> bool:
        return False


UNDEFINED = _Undefined()
