"""Pushing a saved listing out to a channel.

A Hostaway PUT saves a listing edit but does not send it to Airbnb — only
booking settings reach a channel on their own. Any write that changes content or
amenities has to be followed by an export, or the change is invisible to guests.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Protocol

from hostaway_cli._token import ACCESS_TOKEN_PATH
from hostaway_cli.errors import HostawayError, HostawayProtocolError

logger = logging.getLogger(__name__)


class Channel(StrEnum):
    """A channel a listing can be exported to.

    Hostaway exposes one export endpoint per channel, and this client carries
    Airbnb's. The enum is the whole of what an operator may name, so a channel
    added here needs a session method behind it before it can be offered.
    """

    AIRBNB = "airbnb"


class SupportsAirbnbExport(Protocol):
    """The one thing this helper needs from a session."""

    async def export_to_airbnb(self, listing_id: int) -> dict[str, object]: ...


class ExportOutcome(StrEnum):
    """What came of asking for an export."""

    TRIGGERED = "triggered"
    FAILED = "failed"
    UNVERIFIED = "unverified"


async def send_airbnb_export(session: SupportsAirbnbExport, listing_id: int) -> ExportOutcome:
    """Export a listing, reporting rather than raising if the export fails.

    ``UNVERIFIED`` is an export that may have been queued: it timed out or met a failure on
    Hostaway's side on some attempt, or was accepted in an answer nobody can read. Only
    ``FAILED`` says that nothing reached the channel.
    """
    try:
        answer = await session.export_to_airbnb(listing_id)
    except Exception as exc:
        logger.warning("Airbnb export failed for listing %s: %s", listing_id, exc)
        unread = isinstance(exc, HostawayProtocolError) and exc.endpoint != ACCESS_TOKEN_PATH
        unsettled = isinstance(exc, HostawayError) and exc.unsettled
        return ExportOutcome.UNVERIFIED if unread or unsettled else ExportOutcome.FAILED
    if answer.get("status") == "fail":
        logger.warning("Hostaway refused the Airbnb export for listing %s", listing_id)
        return ExportOutcome.FAILED
    logger.info("Triggered Airbnb export for listing %s", listing_id)
    return ExportOutcome.TRIGGERED


async def export_listing_to_airbnb(session: SupportsAirbnbExport, listing_id: int) -> bool:
    """Export a listing, reporting rather than raising if the export fails.

    Returns ``True`` when the export was accepted and ``False`` otherwise.
    The exception is swallowed either way: the write it follows has already
    landed, and a flaky export must not fail the caller on top of it. A caller
    that needs the signal branches on the returned bool, and one that has to tell a
    refusal from an export that may have gone uses :func:`send_airbnb_export`.
    """
    return await send_airbnb_export(session, listing_id) is ExportOutcome.TRIGGERED
