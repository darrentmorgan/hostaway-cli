"""Reading an ID in either form Hostaway sends it: a JSON number, or text.

Package-private.  Hostaway is moving IDs from numbers to text one endpoint at a
time, with the value unchanged, so ``1001`` and ``"1001"`` name one row and have to
match wherever an ID is compared, looked up or read back.  Only the type may differ:
text that would have to be altered to become a number, such as ``"01001"``, is not
that number.
"""

from __future__ import annotations

import re
from typing import Any

# A positive whole number exactly as a JSON number would be written: ASCII digits,
# no sign, space or leading zero. The bound is far past any real ID, and keeps the
# text inside what Python will convert.
_ID_TEXT = re.compile(r"[1-9][0-9]{0,99}")

# ``id`` itself, or a wire key that carries one or several: ``propertyTypeId``.
_ID_FIELD = re.compile(r"(?:id|.*I[dD])s?")


def read_id(value: Any) -> int | None:
    """The positive whole-number ID ``value`` is, or ``None`` when it is not one.

    Exact at any size: neither form passes through a float.
    """
    if isinstance(value, str) and _ID_TEXT.fullmatch(value):
        return int(value)
    # A bool is an int in Python but never an ID.
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def is_id_field(name: str) -> bool:
    """Does this wire key carry an ID, judged from its name?"""
    return _ID_FIELD.fullmatch(name) is not None


def same_id(left: Any, right: Any) -> bool:
    """Whether two values are one ID, whichever of the two forms each arrived in."""
    if isinstance(left, int | str) and isinstance(right, int | str):
        return str(left) == str(right)
    return bool(left == right)
