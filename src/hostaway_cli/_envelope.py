"""Readers for the parts of a Hostaway envelope more than one resource shares.

Package-private.  Hostaway wraps a page as ``{"status", "result", "count"}``,
and how much of that a seam is willing to guess at is a decision, not a detail.
The rows are never guessed at: an answer nobody can read is not an answer of
nothing.  The count is, because it costs a caller who only wants the page
nothing; a seam that has to *prove* a scan refuses that too — see
``HostawayListingPage`` in ``models.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hostaway_cli.errors import HostawayProtocolError


def readable_rows(body: Mapping[str, Any], *, endpoint: str, code: str) -> list[dict[str, Any]]:
    """The rows an envelope carries, or a refusal when it carries no list of objects.

    Only an empty list means there is nothing there. An absent, null or misshapen
    ``result`` read as empty would tell an operator a night is free, a season has no
    reservations or an account has no listings on no evidence at all.
    """
    rows = body.get("result")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HostawayProtocolError(code, endpoint=endpoint)
    return rows


def readable_count(value: object) -> int:
    """The total an envelope carries, or zero when it carries none readable.

    A count is an integer or it is not.  Absent, null, a string, a bool or a
    negative all become zero: parsing a numeric string here would be the
    half-guard that lets a malformed body pass as a page, and raising would hand
    a caller who only wanted the page an error about a field it never read.
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value
