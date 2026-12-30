"""The ``hsctl`` command-line entry point.

Every command that talks to Hostaway builds its session here, which is also
where the surface banner is printed: one place decides what an operator is
pointed at, so no command can quietly skip saying it (docs/adr/0004).

What a command prints is an AXI document on stdout (docs/adr/0005): TOON data,
the next commands worth running, and any refusal in the same notation. The words
are built here; :mod:`hostaway_cli.axi` turns them into text.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from importlib.metadata import version as package_version
from pathlib import Path
from types import MappingProxyType
from typing import Any, NoReturn, TypeVar

import typer
import yaml

from hostaway_cli import axi
from hostaway_cli._ids import is_id_field, read_id
from hostaway_cli.axi import AxiCommand, AxiGroup, Refusal, cell
from hostaway_cli.config import ConfigError, Configuration, load_config
from hostaway_cli.credentials import (
    ACCOUNT_ID_ENV_VAR,
    BASE_URL_ENV_VAR,
    SECRET_KEY_ENV_VAR,
    TOKEN_CACHE_ENV_VAR,
    Credentials,
    CredentialsError,
    environment,
    load_credentials,
)
from hostaway_cli.doctor import EXAMPLE_CONFIG, Check, Outcome, run_checks
from hostaway_cli.errors import (
    HostawayAuthError,
    HostawayCreateError,
    HostawayError,
    HostawayForbiddenError,
    HostawayNotFoundError,
    HostawayPaginationError,
    HostawayProtocolError,
    HostawayRateLimitError,
    HostawayReadbackError,
    HostawayServerError,
    HostawayTransportError,
    HostawayValidationError,
)
from hostaway_cli.export import Channel, ExportOutcome, send_airbnb_export
from hostaway_cli.listing_payload import (
    build_backfill_payload,
    build_create_payload,
    missing_for_complete,
)
from hostaway_cli.models import MAX_PAGE_LIMIT
from hostaway_cli.payloads import LISTING_FIELD_WIRE_NAMES
from hostaway_cli.reservations import (
    SAFE_RESERVATION_FIELDS,
    booking_day,
    is_cancelled,
    reservation_identities,
    safe_reservation,
)
from hostaway_cli.session import HOSTAWAY_API_BASE_URL, HostawaySession
from hostaway_cli.surface import Surface, surface_of
from hostaway_cli.token_cache import TokenCache, TokenCacheError
from hostaway_cli.writes import (
    DELETES_IMAGE,
    PROTECTED_FIELDS,
    REDACTED,
    UNREAD,
    Change,
    Observation,
    diff_rows,
    dropped,
    protected_fields_in,
    readback_rows,
    same_value,
    unverified,
)

T = TypeVar("T")
_CREDENTIALS_STDIN: ContextVar[bool] = ContextVar("credentials_stdin", default=False)

# What hsctl is, in the one sentence the home view and the help both open with.
DESCRIPTION = (
    "Operate one Hostaway account safely: every write is a dry run until --apply, "
    "a protected field needs --allow-protected as well, and every applied write is read back."
)

app = typer.Typer(
    name="hsctl",
    cls=AxiGroup,
    help=DESCRIPTION,
    invoke_without_command=True,
    no_args_is_help=False,
    add_completion=False,
    rich_markup_mode=None,
    # A crash prints a traceback; the locals beside it hold the secret key.
    pretty_exceptions_show_locals=False,
)

# Two or three ways each command is typed, shown under its --help and in a usage
# error. Every listing, draft and plan named here is invented. None of them carries
# --allow-protected: hsctl never hands its reader a protected write ready to run,
# because that flag stands for the account owner's approval (docs/adr/0001).
EXAMPLES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "version": ("hsctl version",),
        "doctor": ("hsctl doctor",),
        "listings": (
            "hsctl listings",
            "hsctl listings --fields city,personCapacity",
            "hsctl listings --limit 50 --offset 50",
        ),
        "get": (
            "hsctl get 1001",
            "hsctl get 1001 --fields price,cleaningFee,description",
            "hsctl get 1001 --json > listing.json",
        ),
        "calendar": ("hsctl calendar 1001 --start 2027-01-08 --end 2027-01-15",),
        "amenities": ("hsctl amenities", 'hsctl amenities --search "smoke"'),
        "listing-amenities": ("hsctl listing-amenities 1001",),
        "reservations-created": (
            "hsctl reservations-created --since 2027-01-01T09:00:00",
            "hsctl reservations-created --since 2027-01-01 --json",
        ),
        "reservation-lookup": (
            "hsctl reservation-lookup --departure-start 2027-01-01 --departure-end 2027-01-31",
            "hsctl reservation-lookup --departure-start 2027-01-01 --departure-end 2027-01-31 "
            "--listing 1001 --fields id,status,totalPrice",
            "hsctl reservation-lookup --departure-start 2027-01-01 --departure-end 2027-01-31 "
            "--reservation-id HA-7001",
        ),
        "set": (
            'hsctl set 1001 --name "Villa Saka Retreat"',
            "hsctl set 1001 --max-guests 8 --field externalListingName=Saka --apply",
            "hsctl set 1001 --field price=575",
        ),
        "create": ("hsctl create draft.yaml",),
        "backfill": (
            "hsctl backfill 1001",
            "hsctl backfill 1001 draft.yaml --markups --apply",
        ),
        "captions": (
            "hsctl captions 1001 captions.json",
            "hsctl captions 1001 captions.json --apply",
        ),
        "calendar-set": (
            "hsctl calendar-set 1001 --start 2027-02-01 --end 2027-02-28 --min-stay 3",
            "hsctl calendar-set 1001 --start 2027-02-01 --end 2027-02-07 --blocked",
        ),
        "amenities-set": (
            'hsctl amenities-set 1001 --add "Smoke detector"',
            'hsctl amenities-set 1001 --add "Washing machine" --remove 11 --apply --export',
        ),
        "export": ("hsctl export 1001", "hsctl export 1001 --apply"),
    }
)


def _command(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register one ``hsctl`` command, with its AXI help and its examples."""
    return app.command(name, cls=AxiCommand, epilog="\n".join(EXAMPLES[name]))


# How long a listing's description runs in the default ``get`` view before it is cut,
# with its full length said and the flag that shows it whole named.
DESCRIPTION_SHOWN = 500

# The fields ``get`` shows by default: what a listing is called, where it is, how
# many it sleeps, what it costs and whether it is on a channel. ``--fields`` and
# ``--full`` reach every other one.
LISTING_SUMMARY_FIELDS = (
    "id",
    "name",
    "internalListingName",
    "externalListingName",
    "city",
    "country",
    "personCapacity",
    "bedroomsNumber",
    "bathroomsNumber",
    "price",
    "currencyCode",
    "cleaningFee",
    "minNights",
    "maxNights",
    "airbnbExportStatus",
)

# The columns ``listings`` prints, under Hostaway's own keys so ``--fields`` speaks
# the same names as ``get`` and ``set --field``.
LISTING_COLUMNS = ("id", "name", "internalListingName", "airbnbExportStatus")

# The columns ``calendar`` prints for each day, under the keys a calendar day carries.
CALENDAR_COLUMNS = (
    "date",
    "isAvailable",
    "price",
    "minimumStay",
    "maximumStay",
    "closedOnArrival",
    "closedOnDeparture",
    "note",
)

# The safe reservation fields ``reservation-lookup`` prints unless ``--fields`` names
# others: which stay, where, when, its state and its worth. Every one of them is in
# SAFE_RESERVATION_FIELDS, and ``--fields`` can reach nothing outside it.
RESERVATION_COLUMNS = (
    "id",
    "channelReservationId",
    "listingMapId",
    "arrivalDate",
    "departureDate",
    "status",
    "totalPrice",
    "currencyCode",
)

# What a listing's amenity is called when the account catalog does not publish
# it: the ID is still printed, because that is the one the operator has to ask
# Hostaway about.
UNNAMED = "(unknown)"

# A create is asked for by name, so the whole account is read first to prove no
# listing already carries that name. The walk goes through the session's strict
# pagination seam — a page that skips or repeats a listing is refused rather than
# scanned — and these bound it: Hostaway's own page ceiling, and enough pages to
# cover an account far larger than any one operator runs.
LISTING_PAGE_SIZE = MAX_PAGE_LIMIT
MAX_LISTING_PAGES = 50

# The draft keys a create cannot be built without, and what each one is for. Every
# other key may be absent (property_type and hostaway_amenities are optional: when
# given they are resolved against the account's catalogs, when absent the field is
# left out of the payload); these are checked before a session exists, so a draft
# that cannot produce a listing costs no Hostaway call at all.
REQUIRED_DRAFT_KEYS: Mapping[str, str] = MappingProxyType(
    {
        "title": "the listing name, which is also what the duplicate check looks for",
    }
)

# What each draft key has to be, for the keys the builders walk into rather than read
# as one value. A draft is written by hand, and a key typed as the wrong kind of thing
# — an address written as the one line it is on an envelope, a bed configuration
# written as the list of bed names it reads like — is an ordinary mistake. It is named
# here, before a session exists, because further in it is an attribute error on a
# string: a traceback is not something an operator can act on.
DRAFT_SHAPES: Mapping[str, tuple[type, str]] = MappingProxyType(
    {
        "address": (Mapping, "a mapping of country, state, city, street and the rest"),
        "check_in": (Mapping, "a mapping of earliest, latest and check_out"),
        "pricing": (Mapping, "a mapping of base_price and currency"),
        "fees": (Mapping, "a mapping of cleaning_fee, security_deposit and the extra-guest fees"),
        "house_rules": (Mapping, "a mapping of rule name to rule text"),
        "bed_config": (list, "a list of beds, each a mapping of room_id, bed_type and quantity"),
        "hostaway_amenities": (list, "a list of amenity names or ids from the account's catalog"),
    }
)

# Reservations come back a page at a time; this is the page Hostaway is asked for.
RESERVATION_PAGE_SIZE = 100

# The widest check-out window a lookup will search. A reservation search is a
# bounded question about a season; a wider one is a report, and asking Hostaway
# for it a page at a time is how a terminal command turns into a crawl.
MAX_WINDOW_DAYS = 366

# And the most pages it will walk before refusing. Hostaway answers a window,
# not a count, so a window holding more reservations than this is one the
# operator has to narrow: the alternative is a command that never comes back.
MAX_RESERVATION_PAGES = 20

# The most reservations one lookup will be asked to find by ID. Beyond this it
# is an export rather than a reconciliation, and the walk above cannot promise
# to reach them all inside the window.
MAX_RESERVATION_IDS = 50

# ``calendar-set``'s own option names, the key each field carries on a calendar day,
# and what the diff calls it. The wire key is what the gate matches on.
CALENDAR_WIRE_NAMES: Mapping[str, str] = MappingProxyType(
    {
        "is_available": "isAvailable",
        "minimum_stay": "minimumStay",
        "maximum_stay": "maximumStay",
        "closed_on_arrival": "closedOnArrival",
        "closed_on_departure": "closedOnDeparture",
        "note": "note",
    }
)

CALENDAR_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "is_available": "availability",
        "minimum_stay": "minimum stay",
        "maximum_stay": "maximum stay",
        "closed_on_arrival": "closed on arrival",
        "closed_on_departure": "closed on departure",
        "note": "note",
    }
)

# The one way a date is written on the wire.
CALENDAR_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# The four caption fields Hostaway exposes on a photo. One caption fills all of them:
# the channels have no reason to carry different words for the same picture.
CAPTION_FIELDS = ("caption", "airbnbCaption", "vrboCaption", "bookingEngineCaption")

# Fields whose value is a secret. A secret passed as argv survives in shell history
# and in every process listing on the machine, so redacting the diff is not enough:
# it arrives through the environment or not at all.
SECRET_FIELDS = frozenset({"doorSecurityCode", "wifiPassword"})

DOOR_CODE_ENV = "HSCTL_DOOR_CODE"
WIFI_PASSWORD_ENV = "HSCTL_WIFI_PASSWORD"

# Whole-array fields: whatever is sent becomes the entire set, so a scalar typed on
# the command line here deletes everything the array holds. Each names what rebuilds
# it from the live listing instead.
REPLACE_SEMANTICS_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        "listingImages": "hsctl captions rebuilds it from the live listing",
        "listingBedTypes": "hsctl backfill rebuilds it from a draft's bed_config",
        "customFieldValues": "no hsctl command rebuilds it yet",
    }
)

# A misconfigured environment is not a mistyped command line, and neither is a
# refusal from Hostaway, so both exit with their own code. They exit differently
# because the operator's next move differs: fix the setup, or take it up with
# Hostaway. A usage mistake shares the setup code, 2: in both, nothing was sent.
SETUP_EXIT_CODE = 2
HOSTAWAY_EXIT_CODE = 1

# A write the gate refused. Nothing was sent and Hostaway was never asked, so it is
# neither of the two above: the change itself is what needs the operator's decision.
REFUSED_EXIT_CODE = 3

# A write that landed, followed by an export that did not. Its own code because the
# operator's next move is its own: the listing is correct on Hostaway and stale on the
# channel, and re-running the write would be the wrong repair.
EXPORT_EXIT_CODE = 4

# What --export says on every write command that offers it. Content and amenities do
# not reach a channel on a save, so the operator has to ask.
EXPORT_HELP = "After the write lands, export the listing to Airbnb."

# The ``code:`` each kind of stop carries, beside its exit code. The exit code says
# which of the five outcomes it was; the code says which failure within it, so a
# caller can branch on the one word rather than parse the sentence.
SETUP_CODE = "setup"
PROTECTED_CODE = "protected"
DROPPED_CODE = "dropped"
SENT_UNVERIFIED_CODE = "sent_unverified"
EXPORT_FAILED_CODE = "export_failed"
# An export that may have been queued has no read-back, so only the channel can settle it.
EXPORT_CHECK = "Look at the listing on the channel in a few minutes before exporting it again"
PROTOCOL_CODE = "protocol"

# The create failures after which a listing may exist: the request may have landed
# (``create_ambiguous``), or Hostaway answered success without an ID to prove which
# listing it made (``create_no_positive_id``). Every other create code is a refusal.
CREATE_MAY_EXIST = frozenset({"create_ambiguous", "create_no_positive_id"})

# Each typed refusal from Hostaway, the code it carries and the one next step that
# answers it. A subclass sits before its parent: the first match wins.
HOSTAWAY_FAILURES: tuple[tuple[type[HostawayError], str, str], ...] = (
    (
        HostawayAuthError,
        "auth",
        "Check that HOSTAWAY_ACCOUNT_ID and HOSTAWAY_SECRET_KEY belong to one account, "
        "then run `hsctl doctor`",
    ),
    (
        HostawayForbiddenError,
        "forbidden",
        "Hostaway refused this account that request: check the API key's permissions",
    ),
    (
        HostawayNotFoundError,
        "not_found",
        "Run `hsctl listings` to see the listing IDs this account carries",
    ),
    (HostawayValidationError, "rejected", "Change the values Hostaway refused, then re-run"),
    (HostawayRateLimitError, "rate_limited", "Wait a minute, then re-run the same command"),
    (HostawayServerError, "hostaway_down", "Hostaway is failing; re-run the same command later"),
    (
        HostawayTransportError,
        "unreachable",
        "Check the network and HOSTAWAY_API_BASE_URL, then run `hsctl doctor`",
    ),
)

# The outcome lines a write ends on, word for word, so every command says them alike.
DRY_RUN = "dry run - nothing sent"
DELETED = "(deleted - the plan omits this photo)"
NO_CHANGE = "no change - nothing to send"
APPLIED = "applied"
RERUN_WITH_APPLY = "Re-run the same command with --apply to send it"


def _print_version(value: bool) -> None:
    """Answer ``-v``, ``-V`` or ``--version`` with the bare version, and nothing else."""
    if value:
        typer.echo(package_version("hostaway-cli"))
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    credentials_stdin: bool = typer.Option(
        False, "--credentials-stdin", help="Read credential JSON from non-terminal stdin."
    ),
    show_version: bool = typer.Option(
        False,
        "--version",
        "-v",
        "-V",
        is_eager=True,
        callback=_print_version,
        help="Print the installed version and exit.",
    ),
) -> None:
    """Operate one Hostaway account safely: every write is a dry run until applied."""
    _CREDENTIALS_STDIN.set(credentials_stdin)
    if credentials_stdin and ctx.invoked_subcommand in (None, "doctor"):
        raise Refusal("--credentials-stdin requires a command that connects to Hostaway.")
    if ctx.invoked_subcommand is None:
        _home(ctx)


def _home(ctx: typer.Context) -> None:
    """What ``hsctl`` with no command shows: where it is pointed and whether it is ready.

    Read from the environment and the configuration alone, like doctor: a bare
    ``hsctl`` is how an agent finds its bearings, and it should not cost a request
    to a production account to do so (docs/adr/0005).
    """
    checks = run_checks()
    env = environment()
    base_url = env.get(BASE_URL_ENV_VAR) or HOSTAWAY_API_BASE_URL
    data: dict[str, Any] = {
        "bin": _executable(),
        "description": DESCRIPTION,
        "surface": str(surface_of(base_url)),
        "account": env.get(ACCOUNT_ID_ENV_VAR) or f"unknown - {ACCOUNT_ID_ENV_VAR} is not set",
        "base_url": base_url,
        "setup": _tally(checks),
        "commands": list(ctx.command.commands) if isinstance(ctx.command, AxiGroup) else [],
    }
    hints = []
    if any(check.outcome is not Outcome.PASS for check in checks):
        hints.append("Run `hsctl doctor` to see what each setup check found and how to fix it")
    hints += [
        "Run `hsctl listings` to see the account's listings",
        "Run `hsctl <command> --help` for one command's flags and examples",
    ]
    axi.emit(data, hints=hints)


def _executable() -> str:
    """The path this hsctl runs from, with the home directory written as ``~``."""
    path = Path(sys.argv[0]).resolve()
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def _tally(checks: Sequence[Check]) -> str:
    """``3 pass, 1 warn, 0 fail``: the setup in one line."""
    return ", ".join(
        f"{sum(check.outcome is outcome for check in checks)} {outcome.value.lower()}"
        for outcome in Outcome
    )


@_command("version")
def version() -> None:
    """Print the installed hsctl version."""
    typer.echo(package_version("hostaway-cli"))


@_command("doctor")
def doctor() -> None:
    """Check the environment and configuration offline; call Hostaway not at all.

    Every check reports, whatever the ones before it found. A FAIL is something wrong
    and exits 2; a WARN is something optional that is absent and does not.
    """
    checks = run_checks()
    axi.emit(
        {
            "checks": [
                {"check": check.name, "outcome": check.outcome.value, "detail": check.summary}
                for check in checks
            ],
            "summary": _tally(checks),
        }
    )
    fixes = [check.fix for check in checks if check.outcome is not Outcome.PASS and check.fix]
    failed = [check.name for check in checks if check.outcome is Outcome.FAIL]
    if failed:
        axi.fail(
            f"{len(failed)} of {len(checks)} checks failed: {', '.join(failed)}",
            code=SETUP_CODE,
            exit_code=SETUP_EXIT_CODE,
            hints=fixes,
        )
    axi.emit({}, hints=fixes)


@_command("listings")
def listings(
    limit: int = typer.Option(200, "--limit", help="Most listings to fetch in one page."),
    offset: int = typer.Option(0, "--offset", help="Listings to skip first, for the next page."),
    fields: str = typer.Option(
        "",
        "--fields",
        help="More columns, as Hostaway field keys separated by commas, such as city,price.",
    ),
) -> None:
    """List the account's listings: ID, name, internal name and channel status."""
    extra = _field_list(fields, option="--fields")
    if secrets := sorted(SECRET_FIELDS & set(extra)):
        raise Refusal(
            f"{', '.join(secrets)} {'is a secret' if len(secrets) == 1 else 'are secrets'}, "
            "and a listings table would print it for every listing at once.",
            hints=[f"Run `hsctl get <id> --fields {secrets[0]}` to read it for one listing"],
        )

    async def run(session: HostawaySession) -> None:
        page, total = await session.list_listings(limit=limit, offset=offset)
        if not page:
            where = f" from offset {offset}" if offset else ""
            axi.emit(
                {"listings": f"0 listings{where} on account {_account_label(session.account_id)}"},
                hints=["Run `hsctl create <draft.yaml>` to add one"] if not offset else [],
            )
            return
        if absent := [key for key in extra if not any(key in listing for listing in page)]:
            raise Refusal(
                f"No listing on this page carries {', '.join(absent)}.",
                hints=["Run `hsctl get <id> --full` to see the field keys one listing carries"],
            )
        columns = [*LISTING_COLUMNS, *(key for key in extra if key not in LISTING_COLUMNS)]
        hints = ["Run `hsctl get <id>` for one listing"]
        if offset + len(page) < total:
            hints.append(
                f"Run `hsctl listings --offset {offset + len(page)} --limit {limit}"
                + (f" --fields {','.join(extra)}" if extra else "")
                + "` "
                f"for the next {min(limit, total - offset - len(page))} "
                f"of {total - offset - len(page)} more"
            )
        axi.emit(
            {
                "count": _count(len(page), total, offset=offset),
                "listings": [
                    {column: cell(listing.get(column)) for column in columns} for listing in page
                ],
            },
            hints=hints,
        )

    _with_session(run)


@_command("get")
def get(
    listing_id: int = typer.Argument(..., help="Hostaway listing ID."),
    fields: str = typer.Option(
        "", "--fields", help="Only these fields, as Hostaway field keys separated by commas."
    ),
    full: bool = typer.Option(False, "--full", help="Every field, nothing shortened."),
    as_json: bool = typer.Option(
        False, "--json", help="Print JSON instead of TOON; every field unless --fields."
    ),
) -> None:
    """Show one listing: its key fields by default, every field with --full.

    The default view is the fields an operator reads first, the counts of its
    amenities and photos, and the description cut at 500 characters with its full
    length said. ``--fields`` picks exact fields, whole; ``--full`` shows all of them;
    ``--json`` prints the listing as JSON for a file or another program.
    """
    selected = _field_list(fields, option="--fields")
    if selected and full:
        raise Refusal(
            "--fields and --full ask for different views; give one of them.",
            hints=[f"Run `hsctl get {listing_id} --full` for every field"],
        )

    async def run(session: HostawaySession) -> None:
        listing = await _listing(session, listing_id)
        if absent := [key for key in selected if key not in listing]:
            raise Refusal(
                f"Listing {listing_id} carries no field named {', '.join(absent)}.",
                hints=[f"Run `hsctl get {listing_id} --full` to see all {len(listing)} fields"],
            )
        chosen = {key: listing[key] for key in selected} if selected else listing
        if as_json:
            typer.echo(json.dumps(chosen, indent=2, ensure_ascii=False))
        elif selected or full:
            axi.emit(chosen)
        else:
            _listing_summary(listing_id, listing)

    _with_session(run)


def _listing_summary(listing_id: int, listing: Mapping[str, Any]) -> None:
    """The default ``get`` view: the key fields, two counts, and a cut description."""
    data: dict[str, Any] = {key: cell(listing.get(key)) for key in LISTING_SUMMARY_FIELDS}
    data["amenities"] = (
        len(_listing_amenity_ids(listing)) if _has_readable_amenities(listing) else None
    )
    images = listing.get("listingImages")
    data["photos"] = len(images) if isinstance(images, list) else None
    hints = [
        f"Run `hsctl get {listing_id} --full` for all {len(listing)} fields, "
        "or --fields <a,b> for some"
    ]
    description = listing.get("description")
    if isinstance(description, str) and description:
        if len(description) > DESCRIPTION_SHOWN:
            data["description"] = description[:DESCRIPTION_SHOWN] + "..."
            data["description_length"] = len(description)
            hints.insert(
                0,
                f"Run `hsctl get {listing_id} --fields description` for the whole "
                f"{len(description)}-character description",
            )
        else:
            data["description"] = description
    axi.emit(data, hints=hints)


@_command("calendar")
def calendar(
    listing_id: int = typer.Argument(..., help="Hostaway listing ID."),
    start: str = typer.Option(..., "--start", help="First date to show, YYYY-MM-DD."),
    end: str = typer.Option(..., "--end", help="Last date to show, YYYY-MM-DD."),
) -> None:
    """Show a listing's calendar days across an inclusive date range."""
    _checked_range(start, end)

    async def run(session: HostawaySession) -> None:
        days = await session.get_listing_availability(listing_id, start, end)
        if not days:
            axi.emit({"days": f"0 calendar days for listing {listing_id} from {start} to {end}"})
            return
        open_days = sum(_is_set(day.get("isAvailable")) for day in days)
        closed_days = sum(_is_unset(day.get("isAvailable")) for day in days)
        summary = f"{_plural(len(days), 'day')}, {open_days} available, {closed_days} blocked"
        if unknown := len(days) - open_days - closed_days:
            summary += f", {unknown} unreadable"
        axi.emit(
            {
                "listing": listing_id,
                "range": f"{start}..{end}",
                "summary": summary,
                "days": [
                    {column: cell(day.get(column)) for column in CALENDAR_COLUMNS} for day in days
                ],
            },
            hints=[
                f"Run `hsctl calendar-set {listing_id} --start <date> --end <date> "
                "--min-stay <nights>` to change the stay rules"
            ],
        )

    _with_session(run)


@_command("amenities")
def amenities(
    search: str = typer.Option("", "--search", help="Only amenities whose name contains this."),
) -> None:
    """List the account's amenity catalog: the names amenity IDs stand for."""

    async def run(session: HostawaySession) -> None:
        catalog = await session.get_amenities()
        term = search.casefold()
        rows = [row for row in catalog if term in str(row.get("name", "")).casefold()]
        matching = f' match "{search}"' if search else ""
        if not rows:
            axi.emit(
                {"amenities": f"0 of {len(catalog)}{matching}"},
                hints=[f"Run `hsctl amenities` to list all {len(catalog)}"] if search else [],
            )
            return
        count: int | str = f"{len(rows)} of {len(catalog)}{matching}" if search else len(rows)
        axi.emit(
            {
                "count": count,
                "amenities": [{"id": row.get("id"), "name": row.get("name")} for row in rows],
            },
            hints=['Run `hsctl amenities-set <listing_id> --add "<name>"` to add one to a listing'],
        )

    _with_session(run)


@_command("listing-amenities")
def listing_amenities(listing_id: int = typer.Argument(..., help="Hostaway listing ID.")) -> None:
    """Show one listing's current amenities, resolved to their catalog names."""

    async def run(session: HostawaySession) -> None:
        catalog = await session.get_amenities()
        # Every catalog row is validated by the session, so both keys are there.
        names = {row["id"]: row["name"] for row in catalog}
        listing = await _listing(session, listing_id)
        if not _has_readable_amenities(listing):
            raise HostawayProtocolError("amenity_set_invalid", endpoint=f"/listings/{listing_id}")
        amenity_ids = _listing_amenity_ids(listing)
        hints = [
            f'Run `hsctl amenities-set {listing_id} --add "<name>"` or '
            "`--remove <id>` to change the set"
        ]
        if not amenity_ids:
            axi.emit({"amenities": f"0 on listing {listing_id}"}, hints=hints)
            return
        axi.emit(
            {
                "listing": listing_id,
                "count": len(amenity_ids),
                "amenities": [
                    {"id": amenity_id, "name": str(names.get(amenity_id, UNNAMED))}
                    for amenity_id in amenity_ids
                ],
            },
            hints=hints,
        )

    _with_session(run)


@_command("reservations-created")
def reservations_created(
    since: str = typer.Option(
        ...,
        "--since",
        help="ISO date or date-time to search from; one without a zone is read as UTC.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Print a JSON object for another program."),
) -> None:
    """List reservations booked since a date or time, using only safe fields.

    Each reservation carries its booking date, reservationDate, in UTC. Reservations booked
    before the day of --since are left out, also when Hostaway ignores its creation filter.
    Results can include earlier reservations that day or omit reservations that moved during paging.
    """
    try:
        moment = datetime.fromisoformat(since)
    except ValueError:
        raise Refusal("--since must be an ISO date or date-time.") from None
    # Hostaway keeps every time in UTC, so the day searched from is the UTC day of --since.
    # The day in the zone --since was written in can be a day later, and would leave out a
    # reservation booked after --since whose UTC day is still the day before.
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC)
    day = moment.date()

    async def run(session: HostawaySession) -> None:
        rows: list[dict[str, Any]] = []
        returned = 0
        booked_before = 0
        undated = 0
        cursor: int | None = None
        seen: set[int] = set()
        stopped = "end"
        for _ in range(MAX_RESERVATION_PAGES):
            page = await session.search_created_bookings(
                start_date=day.isoformat(), limit=RESERVATION_PAGE_SIZE, after_id=cursor
            )
            if not page:
                break
            last_id = read_id(page[-1].get("id"))
            if last_id in seen:
                stopped = "repeated_cursor"
                break
            for row in page:
                returned += 1
                booked = booking_day(row)
                if booked is None:
                    undated += 1
                    continue
                if booked < day:
                    booked_before += 1
                    continue
                safe = safe_reservation(row)
                rows.append(
                    {
                        key: value if isinstance(value, str | int | float | bool) else None
                        for key, value in safe.items()
                    }
                )
            if last_id is None:
                stopped = "invalid_cursor"
                break
            seen.add(last_id)
            cursor = last_id
        else:
            stopped = "page_limit"
        notes = ["Hostaway filters by date only; results can precede the supplied time."]
        if booked_before:
            notes.append(
                f"Hostaway ignored the creation filter; hsctl left out {booked_before} of the "
                f"{returned} reservations it returned as booked before {day}."
            )
        if undated:
            notes.append(
                f"hsctl left out {undated} of the {returned} reservations Hostaway returned "
                "as carrying no readable booking date."
            )
        notes.append(
            "Reservations can move between pages while the search runs; results may be incomplete."
        )
        if stopped != "end":
            notes.append(f"Pagination stopped at {stopped}; results may be incomplete.")
        result = {
            "since": since,
            "date_filter": day.isoformat(),
            "pagination": stopped,
            "notices": notes,
            "reservations": rows,
        }
        if as_json:
            typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            axi.emit(result)

    _with_session(run)


@_command("reservation-lookup")
def reservation_lookup(
    departure_start: str = typer.Option(
        ..., "--departure-start", help="First check-out date to include, YYYY-MM-DD."
    ),
    departure_end: str = typer.Option(
        ..., "--departure-end", help="Last check-out date to include, YYYY-MM-DD."
    ),
    listing_id: int | None = typer.Option(
        None, "--listing", help="Only this listing's reservations."
    ),
    reservation_ids: list[str] = typer.Option(
        [],
        "--reservation-id",
        help="Only this reservation, by Hostaway or channel ID; repeatable.",
    ),
    fields: str = typer.Option(
        "",
        "--fields",
        help="Columns to print, from the safe reservation fields, separated by commas.",
    ),
    as_json: bool = typer.Option(
        False, "--json", help="Print JSON instead of TOON; every safe field unless --fields."
    ),
) -> None:
    """Find reservations by check-out window and print only the safe fields.

    Guest name, email, phone and address are never printed, whatever is asked for:
    ``--fields`` chooses among the safe fields and nothing else.
    """
    _checked_window(departure_start, departure_end)
    requested = list(dict.fromkeys(reservation_ids))
    if len(requested) > MAX_RESERVATION_IDS:
        raise Refusal(f"Name at most {MAX_RESERVATION_IDS} reservations in one lookup.")
    columns = _field_list(fields, option="--fields")
    if unsafe := [key for key in columns if key not in SAFE_RESERVATION_FIELDS]:
        raise Refusal(
            f"{', '.join(unsafe)} {'is' if len(unsafe) == 1 else 'are'} not among the safe "
            "reservation fields, so hsctl will not print "
            f"{'it' if len(unsafe) == 1 else 'them'}. Guest details are never printed.",
            hints=[f"safe reservation fields: {', '.join(SAFE_RESERVATION_FIELDS)}"],
        )

    async def run(session: HostawaySession) -> None:
        found = await _reservations_in_window(
            session,
            listing_id=listing_id,
            departure_start=departure_start,
            departure_end=departure_end,
            wanted=set(requested),
        )
        once = _once_each(found)
        safe_rows = [safe_reservation(b) for b in _selected(once, requested)]
        if as_json:
            projected = (
                [{key: row[key] for key in columns} for row in safe_rows] if columns else safe_rows
            )
            typer.echo(json.dumps(projected, indent=2, ensure_ascii=False))
            return
        where = f" on listing {listing_id}" if listing_id is not None else ""
        if not safe_rows:
            axi.emit({"reservations": f"0 checking out {departure_start}..{departure_end}{where}"})
            return
        shown = columns or list(RESERVATION_COLUMNS)
        axi.emit(
            {
                "count": len(safe_rows),
                "window": f"{departure_start}..{departure_end}{where}",
                "reservations": [{key: cell(row.get(key)) for key in shown} for row in safe_rows],
                "totals": _reservation_totals(safe_rows),
            },
            notices=_totals_notices(safe_rows, repeated=len(found) - len(once)),
        )

    _with_session(run)


def _reservation_totals(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """What the reservations are worth, summed per currency, so nobody adds them up.

    A cancelled stay is worth nothing to a season and may still carry its old price, so
    cancelled reservations have a line of their own and every line says which it is.

    A reservation whose price is not a number is counted under its currency and left
    out of the sum, and the row says how many were summed: a total that quietly
    skipped one would reconcile against the wrong number.
    """
    totals: dict[tuple[str, bool], dict[str, Any]] = {}
    for row in sorted(rows, key=is_cancelled):
        currency = str(row.get("currencyCode") or row.get("currency") or "unknown")
        cancelled = is_cancelled(row)
        entry = totals.setdefault(
            (currency, cancelled),
            {
                "currency": currency,
                "stays": "cancelled" if cancelled else "not cancelled",
                "reservations": 0,
                "priced": 0,
                "totalPrice": 0.0,
            },
        )
        entry["reservations"] += 1
        price = row.get("totalPrice")
        if isinstance(price, int | float) and not isinstance(price, bool):
            entry["priced"] += 1
            entry["totalPrice"] = round(entry["totalPrice"] + price, 2)
    return list(totals.values())


def _totals_notices(rows: Sequence[Mapping[str, Any]], *, repeated: int) -> list[str]:
    """What a reader of the count and the totals has to know about how they were made."""
    notices = []
    if any(is_cancelled(row) for row in rows):
        notices.append(
            "Cancelled reservations have their own totals line; no other line includes them"
        )
    if repeated:
        notices.append(
            f"Hostaway sent {_plural(repeated, 'repeated row')}; each reservation is counted once"
        )
    return notices


def _once_each(found: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The reservations found, each once, where it first appeared.

    Hostaway pages by offset, so a reservation that moves while the walk runs can come
    back on two pages. The later copy is the one kept: it was read last. A row with no
    readable ID cannot be told from another, so it always stands for itself.
    """
    once: dict[object, dict[str, Any]] = {}
    for index, booking in enumerate(found):
        booking_id = read_id(booking.get("id"))
        once[("row", index) if booking_id is None else booking_id] = booking
    return list(once.values())


async def _reservations_in_window(
    session: HostawaySession,
    *,
    listing_id: int | None,
    departure_start: str,
    departure_end: str,
    wanted: set[str],
) -> list[dict[str, Any]]:
    """Every reservation checking out inside the window, a page at a time.

    ``wanted`` is what the operator named, and the walk stops as soon as all of
    it has been seen: a lookup for one reservation should not read the season.
    """
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    offset = 0
    for _ in range(MAX_RESERVATION_PAGES):
        page = await session.search_bookings(
            listing_id=listing_id,
            check_out_from=departure_start,
            check_out_to=departure_end,
            limit=RESERVATION_PAGE_SIZE,
            offset=offset,
        )
        found.extend(page)
        for booking in page:
            seen |= reservation_identities(booking) & wanted
        if seen == wanted and wanted:
            break
        # A short page is the end of the window; a full one may have more behind it.
        if len(page) < RESERVATION_PAGE_SIZE:
            break
        offset += len(page)
    else:
        raise Refusal(
            f"More than {MAX_RESERVATION_PAGES * RESERVATION_PAGE_SIZE} reservations "
            "check out in that window. Narrow it and look again.",
            hints=[
                "Re-run with a narrower --departure-start/--departure-end, or add --listing <id>"
            ],
        )
    return found


def _selected(found: list[dict[str, Any]], requested: list[str]) -> list[dict[str, Any]]:
    """The reservations the operator named, in the order they named them, each once.

    With nothing named, the window itself is the answer.  With something named
    and not found, the answer is a refusal: a lookup that silently returns fewer
    rows than it was asked for is how a reconciliation goes quietly wrong.
    """
    if not requested:
        return found
    by_identity: dict[str, dict[str, Any]] = {}
    for booking in found:
        for identity in reservation_identities(booking) & set(requested):
            by_identity.setdefault(identity, booking)
    missing = [identity for identity in requested if identity not in by_identity]
    if missing:
        raise Refusal(
            "No reservation checking out in that window is " + ", ".join(missing) + ".",
            hints=[
                "Re-run without --reservation-id to see what does check out in the window, "
                "or widen the window"
            ],
        )
    # Two of the names given can belong to one reservation.
    return list({id(by_identity[name]): by_identity[name] for name in requested}.values())


def _checked_window(start: str, end: str) -> None:
    """Refuse a check-out window that cannot bound a search, before anything is sent."""
    first, last = _checked_range(start, end, what="departure window")
    if (last - first).days > MAX_WINDOW_DAYS:
        raise Refusal(f"The departure window must be no wider than {MAX_WINDOW_DAYS} days.")


def _checked_range(start: str, end: str, *, what: str = "date range") -> tuple[date, date]:
    """Two YYYY-MM-DD dates in order, or a refusal before any request is built.

    Python also reads ``20270201`` and ``2027-W05-3`` as dates, and Hostaway is sent the
    text as it was typed, so only the one form Hostaway documents is let through.
    """
    try:
        if not all(CALENDAR_DATE.fullmatch(day) for day in (start, end)):
            raise ValueError
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as error:
        raise Refusal(
            f"The {what} needs dates written YYYY-MM-DD; got {start!r} and {end!r}."
        ) from error
    if last < first:
        raise Refusal(f"The {what} must end on or after it starts.")
    return first, last


def _field_list(text: str, *, option: str) -> list[str]:
    """``a,b,c`` as field keys, in order, once each; a blank entry is refused."""
    if not text:
        return []
    keys = [key.strip() for key in text.split(",")]
    if not all(keys):
        raise Refusal(f"{option} wants keys separated by commas, got {text!r}.")
    return list(dict.fromkeys(keys))


def _count(shown: int, total: int, *, offset: int = 0) -> int | str:
    """How many rows are printed, and out of how many when that differs.

    Counts what is on the page first, because that is the one number this command
    can prove. The account total is Hostaway's, and a session that could not read
    it reports zero, which must never be mistaken for an empty account.
    """
    if offset + shown < total or (offset and total > shown):
        start = f", from offset {offset}" if offset else ""
        return f"{shown} of {total} total{start}"
    return shown


def _is_set(flag: Any) -> bool:
    """Hostaway's 0/1 flag reads as on."""
    return flag is True or flag == 1


def _is_unset(flag: Any) -> bool:
    """Hostaway's 0/1 flag reads as off. Neither for anything else: unreadable is not off."""
    return flag is False or (flag == 0 and not isinstance(flag, str))


@_command("set")
def set_fields(
    listing_id: int = typer.Argument(..., help="Hostaway listing ID."),
    name: str = typer.Option(None, "--name", help="Listing name."),
    description: str = typer.Option(None, "--description", help="Listing description."),
    bedrooms: int = typer.Option(None, "--bedrooms", help="Number of bedrooms."),
    bathrooms: float = typer.Option(None, "--bathrooms", help="Number of bathrooms."),
    max_guests: int = typer.Option(None, "--max-guests", help="Maximum guests."),
    address: str = typer.Option(None, "--address", help="Street address."),
    city: str = typer.Option(None, "--city", help="City."),
    state: str = typer.Option(None, "--state", help="State or province."),
    country: str = typer.Option(None, "--country", help="Country."),
    zip_code: str = typer.Option(None, "--zip", help="Postal code."),
    lat: float = typer.Option(None, "--lat", help="Latitude."),
    lng: float = typer.Option(None, "--lng", help="Longitude."),
    cancellation_policy: str = typer.Option(
        None, "--cancellation-policy", help="Cancellation policy name Hostaway validates."
    ),
    field: list[str] = typer.Option(
        [], "--field", help="Any other Hostaway field as KEY=VALUE. Repeatable."
    ),
    door_code: bool = typer.Option(
        False, "--door-code", help=f"Write doorSecurityCode from the {DOOR_CODE_ENV} variable."
    ),
    apply: bool = typer.Option(False, "--apply", help="Send the change (default: dry run)."),
    allow_protected: bool = typer.Option(
        False, "--allow-protected", help="Also send a change that touches a protected field."
    ),
    export: bool = typer.Option(False, "--export", help=EXPORT_HELP),
) -> None:
    """Set listing fields. Dry run unless --apply.

    The named options cover the fields an operator sets by hand; ``--field`` reaches
    any other field under Hostaway's own wire key. Money and availability are reachable
    that way too, and the gate is what stands in front of them (docs/adr/0001).

    A save does not reach a channel. ``--export`` exports the listing once the write
    has been read back, so the change is visible where guests read it.
    """
    named = {
        key: value
        for key, value in {
            "name": name,
            "description": description,
            "bedrooms": bedrooms,
            "bathrooms": bathrooms,
            "max_guests": max_guests,
            "address": address,
            "city": city,
            "state": state,
            "country": country,
            "zip_code": zip_code,
            "latitude": lat,
            "longitude": lng,
            "cancellation_policy": cancellation_policy,
        }.items()
        if value is not None
    }
    if unsendable := _not_numbers(named):
        flags = {"latitude": "--lat", "longitude": "--lng"}
        names = ", ".join(flags.get(key, f"--{key}") for key in unsendable)
        raise Refusal(f"{names} needs an ordinary number. Nothing sent.")
    typed = _parse_fields(field)
    raw = {key: _wire_value(value) for key, value in typed.items()}
    if unsendable := _not_numbers(raw):
        given = ", ".join(f"--field {key}={typed[key]}" for key in unsendable)
        raise Refusal(f"{given} is not an ordinary number and cannot be sent. Nothing sent.")
    for key, owner in REPLACE_SEMANTICS_FIELDS.items():
        if key in raw:
            raise Refusal(
                f"{key} replaces the whole set - a value here deletes the rest ({owner})."
            )
    if secrets := sorted(SECRET_FIELDS & set(raw)):
        routes = {
            "doorSecurityCode": f"Export {DOOR_CODE_ENV}, then re-run with --door-code",
            "wifiPassword": (
                f"Export {WIFI_PASSWORD_ENV}, then run `hsctl backfill <listing_id> <draft.yaml>` "
                "with a draft naming the wifi network"
            ),
        }
        raise Refusal(
            f"{', '.join(secrets)} must not be passed on the command line, where shell "
            "history keeps it.",
            hints=[routes[secret] for secret in secrets],
        )
    if door_code:
        secret = os.environ.get(DOOR_CODE_ENV, "")
        if not secret.strip():
            raise Refusal(
                f"--door-code needs {DOOR_CODE_ENV} set to a non-blank value.",
                hints=[f"Export {DOOR_CODE_ENV} in the environment, then re-run"],
            )
        raw["doorSecurityCode"] = secret
    if twice := sorted({LISTING_FIELD_WIRE_NAMES[key] for key in named} & set(raw)):
        raise Refusal(f"Named twice, once as an option and once as --field: {', '.join(twice)}.")
    if not named and not raw:
        raise Refusal("Name at least one field to set.")

    async def run(session: HostawaySession) -> None:
        current = await _listing(session, listing_id)
        changes = [
            Change(
                field=LISTING_FIELD_WIRE_NAMES[key],
                before=current.get(LISTING_FIELD_WIRE_NAMES[key]),
                after=value,
                label=key,
            )
            for key, value in named.items()
        ] + [
            Change(
                field=key,
                before=current.get(key),
                after=typed[key] if key in typed and _holds_text(current, key) else value,
                secret=key in SECRET_FIELDS,
                typed=typed.get(key),
            )
            for key, value in raw.items()
        ]
        axi.emit(
            _about(session, listing_id) | _diff(changes),
            notices=_export_intent(listing_id, export=export),
        )
        if not _gate(changes, apply=apply, allow_protected=allow_protected):
            return
        check = _check_fields(listing_id, changes, before=current)
        await _send(
            session.update_listing(
                listing_id, fields={change.field: change.after for change in changes}
            ),
            check=check,
        )
        read_back = await _read_back(
            _listing(session, listing_id), listing_id=listing_id, check=check
        )
        _verify(
            [
                (change, _as_read(change.after, read_back.get(change.field, UNREAD)))
                for change in changes
            ],
            check=check,
        )
        await _after_write(session, listing_id, export=export)

    _with_session(run)


@_command("create")
def create(
    draft_path: Path = typer.Argument(..., exists=True, readable=True, help="Listing draft YAML."),
    apply: bool = typer.Option(False, "--apply", help="Send the change (default: dry run)."),
    allow_protected: bool = typer.Option(
        False, "--allow-protected", help="Also send a change that touches a protected field."
    ),
) -> None:
    """Create a listing from a YAML draft. Dry run unless --apply.

    The draft is the property's own facts; the house defaults come from the
    configuration and fill only what the draft does not say (docs/adr/0002). The
    catalog names in the draft - its property type, bed types, amenities and the
    custom field carrying the map link - are resolved against this account's own
    catalogs, because an ID means nothing outside the account that published it.

    The whole payload is printed before anything is sent, and an applied create is
    read back field by field. Every create carries a price, a currency, a cleaning
    fee and a deposit, so every create is a protected write and needs
    --allow-protected as well as --apply: the gate reads the fields in front of it
    and never the name of the command (docs/adr/0001). A create is also the one
    write that can be neither retried nor taken back, which is the last place to
    spend the second flag.
    """
    config = _configuration()
    draft = _draft(draft_path)

    async def run(session: HostawaySession) -> None:
        # Resolved and built before the account walk below: a draft that cannot become
        # a payload is refused for the price of the catalog reads, not of a scan of
        # every listing on the account.
        amenity_ids = (
            _resolve_catalog(
                await session.get_amenities(), draft["hostaway_amenities"], kind="amenity"
            )
            if draft.get("hostaway_amenities")
            else []
        )
        property_type_id = (
            _resolve_catalog(
                await session.get_property_types(), [draft["property_type"]], kind="property type"
            )[0]
            if draft.get("property_type")
            else None
        )
        bed_types = await _bed_type_ids(session, draft)
        map_link_custom_field_id = await _map_link_field_id(session, draft)
        try:
            payload = build_create_payload(
                draft,
                config,
                amenity_ids=amenity_ids,
                bed_types=bed_types,
                property_type_id=property_type_id,
                map_link_custom_field_id=map_link_custom_field_id,
            )
        except (ValueError, OverflowError) as error:
            # The builder refuses a draft it cannot map rather than guessing - a bed
            # with no room, a check-in time that is not an hour. An operator writes
            # drafts by hand, so that refusal is theirs to read, not a traceback.
            raise Refusal(f"{draft_path}: {error}") from error
        except (AttributeError, TypeError) as error:
            # A shape DRAFT_SHAPES does not name yet, met one layer down: a value
            # inside a mapping that is itself the wrong kind of thing. Still the
            # operator's to read. The named refusals above are where a shape belongs.
            raise Refusal(
                f"{draft_path} is not a shape a listing can be built from: {error}"
            ) from error
        _refuse_not_numbers(payload, source=f"{draft_path} or the configuration")
        await _refuse_duplicate_name(session, str(draft["title"]))
        changes = [Change(field=key, before=None, after=value) for key, value in payload.items()]
        missing = missing_for_complete(payload)
        shown = _about(session, "new") | {
            "draft": str(draft_path),
            "fields": len(payload),
            "payload": {
                key: REDACTED if key in SECRET_FIELDS and value not in (None, "") else value
                for key, value in payload.items()
            },
        }
        if not missing:
            shown["complete"] = "every field Hostaway needs to activate the listing is set"
        axi.emit(shown | _protected(changes))
        if missing:
            raise Refusal(
                f"Hostaway cannot activate a listing without {', '.join(missing)}; "
                f"the draft leaves {_plural(len(missing), 'field')} unset.",
                hints=[f"Give {draft_path} the values behind {', '.join(missing)}, then re-run"],
            )
        if not _gate(changes, apply=apply, allow_protected=allow_protected):
            return
        body = await session.create_listing(payload)
        listing_id = int(body["result"]["id"])
        # Said the moment Hostaway answers: a create cannot be retried, so the new ID
        # has to be on the screen even if everything after it fails.
        axi.emit({"created": listing_id})
        check = (
            f"Check listing {listing_id} in Hostaway. "
            "Do not run create again. It could make a duplicate listing."
        )
        read_back = await _read_back(
            _listing(session, listing_id), listing_id=listing_id, check=check
        )
        # Every field sent is one a listing carries, so one that is missing was not read.
        _verify(
            [
                (change, _as_read(change.after, read_back.get(change.field, UNREAD)))
                for change in changes
            ],
            check=check,
        )
        axi.emit({}, hints=[f"Run `hsctl get {listing_id}` to read the new listing"])

    _with_session(run)


@_command("backfill")
def backfill(
    listing_id: int = typer.Argument(..., help="Hostaway listing ID."),
    draft_path: Path = typer.Argument(
        None,
        exists=True,
        readable=True,
        help="Optional listing draft YAML: the property facts a create does not send.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Also write the fill-only-if-empty fields over the values the listing carries.",
    ),
    markups: bool = typer.Option(
        False, "--markups", help="Also write the configured channel markups."
    ),
    apply: bool = typer.Option(False, "--apply", help="Send the change (default: dry run)."),
    allow_protected: bool = typer.Option(
        False, "--allow-protected", help="Also send a change that touches a protected field."
    ),
    export: bool = typer.Option(False, "--export", help=EXPORT_HELP),
) -> None:
    """Write the configured house defaults onto a listing that exists. Dry run unless --apply.

    The values are the operator's own, from the configuration and nowhere else
    (docs/adr/0002). What reaches the listing is only what it does not already say:
    a field already carrying the configured value is not a change, and a
    fill-only-if-empty field carrying anything at all is left alone, because a house
    default is a convention and an operator's edit is a decision. ``--force`` writes
    those over the top.

    A draft adds the property's own facts the create path never sent - its headline,
    floor area, wifi network and bed configuration. Without one the backfill is the
    configuration alone, which is what ``hsctl backfill <id>`` means.

    ``--markups`` adds the configured channel multipliers. They are ordinary fields -
    a markup multiplies an amount rather than being one (docs/adr/0001) - so they need
    no second flag, and they are off by default because a multiplier that rides along
    with a content backfill is not one the operator chose.
    """
    config = _configuration()
    draft: Mapping[str, Any] = {} if draft_path is None else _draft(draft_path, required={})
    wifi_password = _wifi_password(draft, apply=apply)

    async def run(session: HostawaySession) -> None:
        bed_types = await _bed_type_ids(session, draft)
        try:
            payload = build_backfill_payload(
                draft,
                config,
                bed_types=bed_types,
                wifi_password=wifi_password,
                markups=markups,
            )
        except (ValueError, OverflowError) as error:
            # Only a draft can make the builder refuse - a bed with no room, a
            # check-in time that is not an hour - so the path is always known here.
            raise Refusal(f"{draft_path}: {error}") from error
        source = "the configuration" if draft_path is None else f"{draft_path} or the configuration"
        _refuse_not_numbers(payload, source=source)
        current = await _listing(session, listing_id)
        changes, held = _backfill_plan(payload, current, config, force=force)
        notices = _wifi_notice(draft, wifi_password)
        if held:
            notices.append(
                f"Left alone, because the listing already sets them: {', '.join(held)}. "
                "--force writes the configured values over them"
            )
        # Asked for and actually changing: a multiplier the listing already carries
        # is nothing to warn about, and a warning that fires anyway is one an
        # operator learns to scroll past.
        if quoted := sorted(set(config.markups.wire_fields()) & {c.field for c in changes}):
            notices.append(
                f"Channel markups in this change: {', '.join(quoted)}. A markup is what "
                "a guest is quoted on that channel - read the multipliers above"
            )
        if changes:
            notices += _export_intent(listing_id, export=export)
        axi.emit(_about(session, listing_id) | _diff(changes), notices=notices)
        # An empty write is not a no-op on the wire: Hostaway is asked nothing, so it
        # is not asked at all. Ending here also keeps --apply honest - there is no
        # read-back to report on a write that was never made.
        if not changes:
            axi.emit({"outcome": NO_CHANGE})
            return
        if not _gate(changes, apply=apply, allow_protected=allow_protected):
            return
        check = _check_fields(listing_id, changes, before=current)
        await _send(
            session.update_listing(
                listing_id, fields={change.field: change.after for change in changes}
            ),
            check=check,
        )
        read_back = await _read_back(
            _listing(session, listing_id), listing_id=listing_id, check=check
        )
        _verify(
            [
                (change, _as_read(change.after, read_back.get(change.field, UNREAD)))
                for change in changes
            ],
            check=check,
        )
        await _after_write(session, listing_id, export=export)

    _with_session(run)


@_command("captions")
def captions(
    listing_id: int = typer.Argument(..., help="Hostaway listing ID."),
    plan_path: Path = typer.Argument(
        ..., exists=True, readable=True, help="Caption plan: JSON array of {id, caption}."
    ),
    apply: bool = typer.Option(False, "--apply", help="Send the change (default: dry run)."),
    allow_protected: bool = typer.Option(
        False, "--allow-protected", help="Also send a change that touches a protected field."
    ),
    export: bool = typer.Option(False, "--export", help=EXPORT_HELP),
) -> None:
    """Set per-photo captions from a plan file. Dry run unless --apply.

    One caption goes to all four fields Hostaway exposes: the channels have no reason
    to diverge. ``listingImages`` is replace-semantics - the array sent becomes the
    whole photo set - so the command rebuilds the full array from the live listing.
    A plan that omits a live photo is asking for that photo to be deleted, which is a
    protected change and needs --allow-protected as well as --apply. A caption is text
    a guest reads on the channel, and a save does not send it: ``--export`` does.
    """
    wanted = _caption_plan(plan_path)

    async def run(session: HostawaySession) -> None:
        live = sorted(
            await _photos_by_id(session, listing_id), key=lambda photo: _sort_order(photo[1])
        )
        if unknown := sorted(set(wanted) - {image_id for image_id, _ in live}):
            raise Refusal(
                f"Plan names photo ids listing {listing_id} does not carry: {unknown}",
                hints=[f"Run `hsctl get {listing_id} --fields listingImages` for its photo ids"],
            )
        kept = [(image_id, image) for image_id, image in live if image_id in wanted]
        rows = [
            {
                "id": image_id,
                "url": image["url"],
                "sortOrder": image["sortOrder"],
                **dict.fromkeys(CAPTION_FIELDS, wanted[image_id]),
            }
            for image_id, image in kept
        ]
        # Each planned change stays paired with the photo it is about, because the
        # read-back has to look that photo up again by ID.
        planned = [
            (
                Change(
                    field="caption",
                    before=_captions_of(image),
                    after=dict.fromkeys(CAPTION_FIELDS, wanted[image_id]),
                    label=f"photo {image['sortOrder']}",
                ),
                image_id,
            )
            for image_id, image in kept
        ] + [
            (
                Change(
                    field=DELETES_IMAGE,
                    before=_captions_of(image),
                    after=None,
                    label=f"photo {image['sortOrder']}",
                ),
                image_id,
            )
            for image_id, image in live
            if image_id not in wanted
        ]
        changes = [change for change, _ in planned]
        moving = [
            (change, image_id) for change, image_id in planned if change.before != change.after
        ]
        shown = _about(session, listing_id) | {"photos": f"{len(moving)} of {len(live)} change"}
        if moving:
            shown["changes"] = [
                {
                    "photo": change.name,
                    "id": image_id,
                    "before": change.before["caption"],
                    "after": DELETED if change.after is None else change.after["caption"],
                }
                for change, image_id in moving
            ]
        if not moving:
            axi.emit(shown | {"outcome": NO_CHANGE})
            return
        axi.emit(
            shown | _protected(changes),
            notices=[
                f"Sending all {len(rows)} photos - the array replaces the whole photo set",
                *_export_intent(listing_id, export=export),
            ],
        )
        if not _gate(changes, apply=apply, allow_protected=allow_protected):
            return
        check = _check_command(f"hsctl get {listing_id} --fields listingImages")
        await _send(session.update_listing(listing_id, fields={"listingImages": rows}), check=check)
        photos = await _read_back(
            _photos_by_id(session, listing_id), listing_id=listing_id, check=check
        )
        read_back = dict(photos)
        # A deletion is proved by a photo's absence, and only from a set that still shows
        # every photo that was kept: one that lost those as well proves nothing.
        absent = None if read_back.keys() >= wanted.keys() else UNREAD
        _verify(
            [
                (
                    change,
                    absent
                    if image_id not in read_back and image_id not in wanted
                    else _captions_read(read_back.get(image_id, {}), change.after),
                )
                for change, image_id in planned
            ],
            check=check,
        )
        await _after_write(session, listing_id, export=export)

    _with_session(run)


@_command("calendar-set")
def calendar_set(
    listing_id: int = typer.Argument(..., help="Hostaway listing ID."),
    start: str = typer.Option(..., "--start", help="First date of the range, YYYY-MM-DD."),
    end: str = typer.Option(..., "--end", help="Last date of the range, YYYY-MM-DD."),
    available: bool = typer.Option(
        None, "--available/--blocked", help="Open or block the range. Protected."
    ),
    min_stay: int = typer.Option(None, "--min-stay", help="Minimum nights."),
    max_stay: int = typer.Option(None, "--max-stay", help="Maximum nights."),
    closed_arrival: bool = typer.Option(
        None, "--closed-arrival/--open-arrival", help="Whether guests may arrive."
    ),
    closed_departure: bool = typer.Option(
        None, "--closed-departure/--open-departure", help="Whether guests may depart."
    ),
    note: str = typer.Option(None, "--note", help="Calendar note for the range."),
    apply: bool = typer.Option(False, "--apply", help="Send the change (default: dry run)."),
    allow_protected: bool = typer.Option(
        False, "--allow-protected", help="Also send a change that touches a protected field."
    ),
) -> None:
    """Set calendar days across an inclusive date range. Dry run unless --apply.

    Availability is a protected field and needs --allow-protected as well as --apply;
    stays, closures and the note are ordinary writes (docs/adr/0001). Per-day price is
    reachable through no flag here.
    """
    first, last = _checked_range(start, end)
    named = {
        key: value
        for key, value in {
            "is_available": available,
            "minimum_stay": min_stay,
            "maximum_stay": max_stay,
            "closed_on_arrival": closed_arrival,
            "closed_on_departure": closed_departure,
            "note": note,
        }.items()
        if value is not None
    }
    if not named:
        raise Refusal("Name at least one calendar field to set.")

    async def run(session: HostawaySession) -> None:
        days = await session.get_listing_availability(listing_id, start, end)
        changes = [
            Change(
                field=CALENDAR_WIRE_NAMES[key],
                before=_values_across(days, CALENDAR_WIRE_NAMES[key]),
                after=int(value) if isinstance(value, bool) else value,
                label=CALENDAR_LABELS[key],
            )
            for key, value in named.items()
        ]
        axi.emit(
            _about(session, listing_id)
            | {"range": f"{start}..{end}", "days": len(days)}
            | _diff(changes)
        )
        if not _gate(changes, apply=apply, allow_protected=allow_protected):
            return
        check = _check_command(f"hsctl calendar {listing_id} --start {start} --end {end}")
        # Every field is named, and the payload builder drops the ones left unset.
        await _send(
            session.update_listing_availability(
                listing_id,
                start,
                end,
                is_available=available,
                minimum_stay=min_stay,
                maximum_stay=max_stay,
                closed_on_arrival=closed_arrival,
                closed_on_departure=closed_departure,
                note=note,
            ),
            check=check,
        )
        read_back = await _read_back(
            session.get_listing_availability(listing_id, start, end),
            listing_id=listing_id,
            check=check,
        )
        # Judged by the days asked for, never by the days that came back: a day the
        # read-back leaves out is a night nobody has shown to be blocked.
        asked = [
            (first + timedelta(days=step)).isoformat() for step in range((last - first).days + 1)
        ]
        shown = {day: [row for row in read_back if row.get("date") == day] for day in asked}
        seen = sum(bool(rows) for rows in shown.values())
        _verify(
            [
                (change, _day_value(row, change))
                for change in changes
                for rows in shown.values()
                for row in rows or [{}]
            ],
            check=check,
            extent=f"It shows {seen} of the {_plural(len(asked), 'day')} asked for.",
        )

    _with_session(run)


@_command("amenities-set")
def amenities_set(
    listing_id: int = typer.Argument(..., help="Hostaway listing ID."),
    add: list[str] = typer.Option(
        [], "--add", help="Amenity ID or catalog name to add. Repeatable."
    ),
    remove: list[str] = typer.Option(
        [], "--remove", help="Amenity ID or catalog name to remove. Repeatable."
    ),
    apply: bool = typer.Option(False, "--apply", help="Send the change (default: dry run)."),
    export: bool = typer.Option(False, "--export", help=EXPORT_HELP),
) -> None:
    """Add or remove amenities, merged against the listing's current set.

    Hostaway replaces the whole amenity set on every write, so this command always
    sends the complete set: the listing's own amenities, plus the ones added, less
    the ones removed. Dry run unless --apply.

    Amenities do not reach a channel on a save; ``--export`` exports the listing
    once the merged set has been read back.
    """
    if not add and not remove:
        raise Refusal("Name at least one amenity to --add or --remove.")

    async def run(session: HostawaySession) -> None:
        catalog = await session.get_amenities()
        names = {int(row["id"]): str(row["name"]) for row in catalog}
        added = _resolve_catalog(catalog, add, kind="amenity")
        removed = _resolve_catalog(catalog, remove, kind="amenity")
        listing = await _listing(session, listing_id)
        current = _amenity_ids(listing, listing_id)
        merged = sorted((set(current) | set(added)) - set(removed))
        moves = [
            {"change": "add", "id": amenity_id, "name": names.get(amenity_id, UNNAMED)}
            for amenity_id in sorted(set(added) - set(current))
        ] + [
            {"change": "remove", "id": amenity_id, "name": names.get(amenity_id, UNNAMED)}
            for amenity_id in sorted(set(removed) & set(current))
        ]
        # The whole set, before and after: Hostaway replaces it on every write, so the
        # after list is exactly what the listing will carry.
        shown = _about(session, listing_id) | {
            "before": [f"{a}:{names.get(a, UNNAMED)}" for a in current],
            "after": [f"{a}:{names.get(a, UNNAMED)}" for a in merged],
        }
        if moves:
            shown["changes"] = moves
        notices = _amenity_notices(current, added, removed, names)
        if merged == current:
            axi.emit(shown | {"outcome": NO_CHANGE}, notices=notices)
            return

        change = Change(field="listingAmenities", before=current, after=merged, label="amenities")
        axi.emit(shown, notices=notices + _export_intent(listing_id, export=export))
        if not _gate([change], apply=apply, allow_protected=False):
            return
        check = _check_command(f"hsctl listing-amenities {listing_id}")
        await _send(session.update_listing_amenities(listing_id, merged), check=check)
        read_back = await _read_back(
            _listing(session, listing_id), listing_id=listing_id, check=check
        )
        readable = _has_readable_amenities(read_back)
        _verify(
            [(change, _listing_amenity_ids(read_back) if readable else UNREAD)],
            check=check if readable else _check_command(_amenity_view(read_back, listing_id)),
        )
        await _after_write(session, listing_id, export=export)

    _with_session(run)


@_command("export")
def export(
    listing_id: int = typer.Argument(..., help="Hostaway listing ID."),
    channel: Channel = typer.Option(
        Channel.AIRBNB, "--channel", help="Channel to push the listing to."
    ),
    apply: bool = typer.Option(False, "--apply", help="Send the export (default: dry run)."),
) -> None:
    """Push a listing's saved content to a channel. Dry run unless --apply.

    Hostaway saves an edit without sending it onward: only booking settings reach a
    channel on their own, so content, amenities and captions stay invisible to guests
    until they are exported. This is the one hsctl command whose effect is on the
    channel rather than on Hostaway, which is why it is a dry run first like any write.
    """

    async def run(session: HostawaySession) -> None:
        axi.emit(
            _about(session, listing_id) | {"channel": channel.value},
            notices=[_channel_facing(listing_id, channel)],
        )
        if not apply:
            axi.emit({"outcome": DRY_RUN}, hints=[RERUN_WITH_APPLY])
            return
        outcome = await send_airbnb_export(session, listing_id)
        if outcome is not ExportOutcome.TRIGGERED:
            _fail_export(outcome, listing_id=listing_id, channel=channel)
        axi.emit({"outcome": _triggered(channel)})

    _with_session(run)


# --- the write gate --------------------------------------------------------


def _about(session: HostawaySession, listing: int | str) -> dict[str, Any]:
    """The lines every write's diff opens with: which listing, surface and account.

    The banner says the same on stderr. A reader of stdout alone - an agent piping
    the document somewhere - still has to see where the write is going.
    """
    return {
        "listing": listing,
        "surface": str(surface_of(session.base_url)),
        "account": _account_label(session.account_id),
    }


def _diff(changes: Sequence[Change]) -> dict[str, Any]:
    """The change table and its protected fields, as a write's diff prints them."""
    if not changes:
        return {}
    rows = [{key: cell(value) for key, value in row.items()} for row in diff_rows(changes)]
    return {"changes": rows} | _protected(changes)


def _protected(changes: Sequence[Change]) -> dict[str, Any]:
    """The protected fields a change touches, when it touches any."""
    protected = protected_fields_in(changes)
    return {"protected": protected} if protected else {}


def _gate(changes: Sequence[Change], *, apply: bool, allow_protected: bool) -> bool:
    """Judge a write whose diff is printed, and say whether the caller may send it.

    The diff is already on stdout, so the reader can always see what the write would
    do. What is decided here is whether it goes: asking to apply a change to a
    protected field without ``--allow-protected`` stops the command, with nothing
    sent (docs/adr/0001).

    Every mutating command ends here, ``create`` included: what makes a write
    protected is a protected field in the change, never the name of the command that
    built it. No hint here is a command line carrying ``--allow-protected``: that flag
    stands for the account owner's approval, and a reader handed it ready to run is
    one keystroke from sending a change nobody approved.
    """
    protected = protected_fields_in(changes)
    names = ", ".join(protected)
    approval = (
        f"Ask the account owner to approve the change to {names} before adding --allow-protected"
    )
    if protected and apply and not allow_protected:
        verb = "is protected and needs" if len(protected) == 1 else "are protected and need"
        axi.fail(
            f"{names} {verb} --allow-protected as well as --apply. Nothing sent.",
            code=PROTECTED_CODE,
            exit_code=REFUSED_EXIT_CODE,
            hints=[approval],
        )
    if not apply:
        hints = (
            [
                f"{names} {'is' if len(protected) == 1 else 'are'} protected: sending takes "
                "--apply and --allow-protected",
                approval,
            ]
            if protected
            else [RERUN_WITH_APPLY]
        )
        axi.emit({"outcome": DRY_RUN}, hints=hints)
        return False
    return True


async def _listing(session: HostawaySession, listing_id: int) -> dict[str, Any]:
    """One listing, or a refusal when what Hostaway answered is not one.

    The session hands back an empty mapping for an answer it cannot read. A diff or a
    read-back made from that would show every field unset, which is a claim about the
    listing rather than about the answer.
    """
    listing = await session.get_listing(listing_id)
    if not listing:
        raise HostawayProtocolError("listing_invalid", endpoint=f"/listings/{listing_id}")
    return listing


def _check_command(command: str) -> str:
    return f"Run `{command}` to see what it carries before re-running"


async def _send(write: Awaitable[object], *, check: str) -> None:
    """Send a write, and treat an answer that settles nothing as one.

    A refusal is a refusal and goes up as it is. A success whose body cannot be read is
    still a success, and the read-back that follows says what came of it. A timeout or a
    failure on Hostaway's side, on any attempt, may have come after the change was stored,
    so telling the operator to send it again would be a guess.
    """
    try:
        await write
    except HostawayError as error:
        if not error.unsettled:
            raise
        if isinstance(error, HostawayProtocolError):
            return
        axi.fail(
            f"Sent, not verified: the write got no usable answer ({error}). "
            "Whether it landed is not known.",
            code=SENT_UNVERIFIED_CODE,
            exit_code=HOSTAWAY_EXIT_CODE,
            hints=[check],
        )


async def _read_back(read: Awaitable[T], *, listing_id: int, check: str) -> T:
    """Read a listing again after a write was sent, or say the write is unverified.

    The request has gone by now, so a failed read is not a failed write: it is a
    write nobody can vouch for. Said as its own error, because the next move is to
    look before sending anything again, not to re-run.
    """
    try:
        return await read
    except HostawayError as error:
        axi.fail(
            f"Sent, not verified: reading listing {listing_id} back failed ({error}). "
            "Whether the write landed is not known.",
            code=SENT_UNVERIFIED_CODE,
            exit_code=HOSTAWAY_EXIT_CODE,
            hints=[check],
        )


def _verify(observations: Sequence[Observation], *, check: str, extent: str = "") -> None:
    """Print what the read-back shows, and say ``applied`` only if it shows all of it.

    A field shown under another value was dropped. A field not shown at all is neither
    applied nor dropped: the write was sent and nothing here proves what came of it.
    ``extent`` is how much of the range or set the read-back covered, for that error.
    """
    axi.emit({"readback": readback_rows(observations)})
    if missing := dropped(observations):
        axi.fail(
            f"The read-back shows a different value for {', '.join(missing)}.",
            code=DROPPED_CODE,
            exit_code=HOSTAWAY_EXIT_CODE,
            hints=[check],
        )
    unproved = unverified(observations)
    if unproved or not observations:
        axi.fail(
            " ".join(
                [
                    "Sent, not verified: the read-back does not show "
                    f"{', '.join(unproved) or 'the change'}.",
                    *([extent] if extent else []),
                    "Whether the write landed is not known.",
                ]
            ),
            code=SENT_UNVERIFIED_CODE,
            exit_code=HOSTAWAY_EXIT_CODE,
            hints=[check],
        )
    axi.emit({"outcome": APPLIED})


def _check_fields(listing_id: int, changes: Sequence[Change], *, before: Mapping[str, Any]) -> str:
    """How to check a write without printing a secret.

    ``get --fields`` refuses a key the listing does not carry, and a field that was not
    there before may not be there after, so those are looked for in the whole listing.
    """
    fields = [change.field for change in changes]
    if SECRET_FIELDS.intersection(fields):
        return f"Check listing {listing_id} in Hostaway to avoid printing a secret"
    if any(field not in before for field in fields):
        return _check_command(f"hsctl get {listing_id} --full")
    return _check_command(f"hsctl get {listing_id} --fields {','.join(fields)}")


def _as_read(sent: Any, observed: Any) -> Any:
    """A field as a read-back shows it, or ``UNREAD`` when what is there shows nothing.

    A name cannot be a list and an amenity set cannot be a word, so an answer of the wrong
    shape is no evidence. Nor are rows that lack the keys sent, in any order or number,
    unless one of them shows a value that no row sent has.
    """
    if isinstance(sent, list) != isinstance(observed, list) or (
        isinstance(observed, Mapping) and not isinstance(sent, Mapping)
    ):
        return UNREAD
    if isinstance(sent, list) and isinstance(observed, list):
        if len(sent) == len(observed) and _same_rows(sent, observed):
            return sent
        if _rows_show_too_little(sent, observed):
            return UNREAD
    return _as_sent(sent, observed)


def _rows_show_too_little(sent: Sequence[Any], observed: Sequence[Any]) -> bool:
    """Do these rows agree with the ones sent as far as they go, and not go far enough?"""
    if not all(isinstance(row, Mapping) for row in sent):
        return False
    lacking = False
    for row in (row if isinstance(row, Mapping) else {} for row in observed):
        alike = [
            sent_row
            for sent_row in sent
            if all(
                same_value(row[key], value, field=key)
                for key, value in sent_row.items()
                if key in row
            )
        ]
        if not alike:
            return False
        lacking = lacking or any(not row.keys() >= sent_row.keys() for sent_row in alike)
    return lacking


def _same_rows(sent: Sequence[Any], observed: Sequence[Any]) -> bool:
    """Do two arrays of one length hold the same rows, whatever order they are in?

    An amenity set has no order, and Hostaway need not hand one back in the order sent.
    A row that lacks a key that was sent is not the same row, even when the value was null.
    """
    left = list(observed)
    for sent_row in sent:
        for index, row in enumerate(left):
            if (
                isinstance(row, Mapping)
                and isinstance(sent_row, Mapping)
                and not row.keys() >= sent_row.keys()
            ):
                continue
            if same_value(_as_sent([sent_row], [row]), [sent_row]):
                del left[index]
                break
        else:
            return False
    return True


def _day_value(day: Mapping[str, Any], change: Change) -> Any:
    """What one calendar day shows for a field, or ``UNREAD`` when it shows nothing usable.

    A day carries its flags and stays as numbers and its note as text, null when there is
    no note. Anything else is a day ``hsctl calendar`` would call unreadable.
    """
    value = day.get(change.field, UNREAD)
    readable = str | None if isinstance(change.after, str) else int | float
    return value if isinstance(value, readable) else UNREAD


async def _after_write(session: HostawaySession, listing_id: int, *, export: bool) -> None:
    """Export a listing whose write has just been verified, or say a save is not one.

    Only reached once the read-back agreed, so the write is not in question here: an
    export that fails leaves a listing that is right on Hostaway and stale on the
    channel. That is worth its own exit code and its own sentence - a reader told
    only "failed" re-runs the write, which repairs nothing.
    """
    if not export:
        axi.emit(
            {},
            hints=[
                f"A save does not reach the channel: run `hsctl export {listing_id}` "
                "to see what exporting it does"
            ],
        )
        return
    outcome = await send_airbnb_export(session, listing_id)
    if outcome is not ExportOutcome.TRIGGERED:
        _fail_export(outcome, listing_id=listing_id, after_write=True)
    axi.emit({"export": _triggered(Channel.AIRBNB)})


def _fail_export(
    outcome: ExportOutcome,
    *,
    listing_id: int,
    channel: Channel = Channel.AIRBNB,
    after_write: bool = False,
) -> NoReturn:
    """Stop with the error, exit code and hint for a non-triggered export."""
    if outcome is ExportOutcome.UNVERIFIED:
        message = (
            "The write applied and was verified. Then the export to "
            f"{channel.value} was sent, not verified: it got no usable answer, and "
            "whether the change reached the channel is not known."
            if after_write
            else f"Sent, not verified: the export to {channel.value} got no usable answer. "
            "Whether it reached the channel is not known."
        )
        hint = (
            f"{EXPORT_CHECK}; re-running the write repairs nothing" if after_write else EXPORT_CHECK
        )
        axi.fail(
            message,
            code=SENT_UNVERIFIED_CODE,
            exit_code=EXPORT_EXIT_CODE if after_write else HOSTAWAY_EXIT_CODE,
            hints=[hint],
        )
    message = (
        f"The write applied and was verified, then the export to {channel.value} "
        "failed: the listing is saved on Hostaway and stale on the channel."
        if after_write
        else f"Export to {channel.value} failed - nothing reached the channel."
    )
    hint = (
        f"Run `hsctl export {listing_id} --apply` to retry the export alone; "
        "re-running the write repairs nothing"
        if after_write
        else "Re-run the same command; if it fails again, run `hsctl doctor`"
    )
    axi.fail(
        message,
        code=EXPORT_FAILED_CODE,
        exit_code=EXPORT_EXIT_CODE if after_write else HOSTAWAY_EXIT_CODE,
        hints=[hint],
    )


def _export_intent(listing_id: int, *, export: bool) -> list[str]:
    """The notice a write carrying ``--export`` prints beside its diff.

    ``--export`` is the only thing that carries an ordinary save past Hostaway, so a
    run carrying it is channel-facing from the start. The reader hears that beside the
    diff, before --apply, rather than after the export has gone.
    """
    return [_channel_facing(listing_id, Channel.AIRBNB)] if export else []


def _channel_facing(listing_id: int, channel: Channel) -> str:
    """What an export does, said before it is a dry run or sent."""
    return (
        f"Channel-facing: this pushes listing {listing_id}'s saved content to "
        f"{channel.value}, where guests see it"
    )


def _triggered(channel: Channel) -> str:
    """An accepted export. Hostaway queues it, so the channel is not there yet."""
    return f"triggered to {channel.value} - the channel reflects it in a few minutes"


def _plural(count: int, noun: str) -> str:
    """``2 fields``, ``1 field``: a count reads wrong without its noun agreeing."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


# --- what a command reads from its arguments and from the listing ----------


def _backfill_plan(
    payload: Mapping[str, Any],
    listing: Mapping[str, Any],
    config: Configuration,
    *,
    force: bool,
) -> tuple[list[Change], list[str]]:
    """Which configured values this listing still wants, and which it already answers.

    Two reasons a configured value is not written. A field already holding it is not a
    change at all. A fill-only-if-empty field holding anything else is a change the
    operator made on purpose, and a house default is a convention rather than a
    correction: it fills the gap and stops there (docs/adr/0002). ``force`` drops the
    second rule and writes the configured value over what is there.

    The second list is those held-back fields, so the diff can say what it did not do.
    """
    changes: list[Change] = []
    held: list[str] = []
    for field, value in payload.items():
        # Projected onto what a write sends: Hostaway hands every row of an array
        # field an ID and a back-reference of its own, and a bed configuration
        # compared whole would read as a change on a listing that already carries it.
        before = _as_sent(value, listing.get(field))
        if same_value(before, value, field=field):
            continue
        if not force and config.is_fill_only_if_empty(field) and not _is_empty(before):
            held.append(field)
            continue
        changes.append(
            Change(field=field, before=before, after=value, secret=field in SECRET_FIELDS)
        )
    return changes, held


def _is_empty(value: Any) -> bool:
    """Has the listing no value here yet?

    Absent, null, blank text and an empty array are gaps. A zero and a ``False`` are
    not: ``sameDayBookingLeadTime: 0`` is midnight, and a backfill that read it as
    silence would overwrite an answer with a convention.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list | dict):
        return not value
    return False


def _wifi_password(draft: Mapping[str, Any], *, apply: bool) -> str | None:
    """The wifi password from the environment, and what to do when it is not there.

    A password is a secret, so it never lives in a draft that is committed to a
    repository and never arrives as an argument that survives in shell history: the
    environment is the only way in. Its absence stops a write and not a dry run —
    an operator who cannot see the diff cannot approve the write they are being
    asked to approve — so the refusal is here and the dry run's warning is in
    :func:`_wifi_notice`, which runs where the operator is reading the diff.

    Both are scoped to the draft, deliberately. A configuration whose house defaults
    name ``wifiUsername`` writes that network name on its own, because a house default
    is a standing choice the operator made for every listing on the account, while a
    draft is one property written down in one sitting by someone who may simply not
    have exported the password yet.
    """
    secret = os.environ.get(WIFI_PASSWORD_ENV, "")
    if secret.strip():
        return secret
    if apply and draft.get("wifi_ssid"):
        raise Refusal(
            f"The draft names a wifi network but {WIFI_PASSWORD_ENV} is unset. "
            "Refusing to publish a network name with no password.",
            hints=[f"Export {WIFI_PASSWORD_ENV} in the environment, then re-run"],
        )
    return None


def _wifi_notice(draft: Mapping[str, Any], wifi_password: str | None) -> list[str]:
    """The notice that a network name in the diff is missing its password."""
    if draft.get("wifi_ssid") and wifi_password is None:
        return [
            f"{WIFI_PASSWORD_ENV} is unset, so wifiPassword is absent from this dry run. "
            "Set it before --apply, or the network name goes up without its password"
        ]
    return []


def _not_numbers(values: Mapping[str, Any]) -> list[str]:
    """The keys holding NaN or an infinity, at any depth. JSON can carry neither."""

    def unsendable(value: Any) -> bool:
        if isinstance(value, Mapping):
            return any(unsendable(item) for item in value.values())
        if isinstance(value, list):
            return any(unsendable(item) for item in value)
        return isinstance(value, float) and not math.isfinite(value)

    return [key for key, value in values.items() if unsendable(value)]


def _refuse_not_numbers(payload: Mapping[str, Any], *, source: str) -> None:
    """Stop before the diff when a payload holds a number that cannot be sent."""
    if fields := _not_numbers(payload):
        raise Refusal(
            f"{source} gives {', '.join(fields)} a value that is not an ordinary number "
            "and cannot be sent. Nothing sent."
        )


def _holds_text(listing: Mapping[str, Any], field: str) -> bool:
    """Does the listing hold words here, so that a value typed for it is text as well?

    Blank text, or text that reads as a number, settles nothing. An ID may arrive as text
    and is still sent as a number, and a protected field is never sent in another type on
    a guess.
    """
    held = listing.get(field)
    return (
        isinstance(held, str)
        and bool(held.strip())
        and isinstance(_wire_value(held), str)
        and field not in PROTECTED_FIELDS
        and not is_id_field(field)
    )


def _parse_fields(assignments: Sequence[str]) -> dict[str, str]:
    """Repeated ``--field KEY=VALUE`` options as wire keys and the text typed for each."""
    fields: dict[str, str] = {}
    for assignment in assignments:
        key, separator, value = assignment.partition("=")
        if not separator or not key.strip():
            raise Refusal(f"--field wants KEY=VALUE, got {assignment!r}")
        fields[key.strip()] = value
    return fields


def _wire_value(value: str) -> Any:
    """A command-line string as the type Hostaway stores it under.

    Hostaway reads numbers and flags back as numbers, so a quoted "23" would be sent
    as text and then reported dropped by the read-back on a write it accepted. Flags
    go as the integer enum 0/1: JSON true can be discarded outright. Anything that is
    not a JSON number or boolean stays a string — a villa name is not JSON.
    """
    try:
        parsed = json.loads(value)
    except ValueError:
        return value
    if isinstance(parsed, bool):
        return int(parsed)
    return parsed if isinstance(parsed, int | float) else value


def _caption_plan(plan_path: Path) -> dict[int, str]:
    """The plan file as photo ID to caption, or a refusal naming what is wrong with it."""
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise Refusal(f"Caption plan is not valid JSON: {error}") from error
    if not isinstance(plan, list) or not all(isinstance(row, dict) for row in plan):
        raise Refusal("Caption plan must be a JSON array of {id, caption} objects.")
    wanted: dict[int, str] = {}
    for index, row in enumerate(plan):
        if absent := [key for key in ("id", "caption") if key not in row]:
            raise Refusal(
                f"Every caption plan row needs id and caption: row {index} has no {absent[0]}"
            )
        image_id = read_id(row["id"])
        if image_id is None:
            raise Refusal(
                "Every caption plan row needs id and caption: "
                f"row {index} has id {row['id']!r}, which is not a photo ID"
            )
        wanted[image_id] = str(row["caption"])
    if blank := sorted(image_id for image_id, text in wanted.items() if not text.strip()):
        raise Refusal(f"Blank caption for photo ids: {blank}")
    return wanted


async def _photos_by_id(
    session: HostawaySession, listing_id: int
) -> list[tuple[int, dict[str, Any]]]:
    """The listing's photos, each beside its ID, or a refusal if one has none readable.

    The caption write replaces the whole photo set, so a photo hsctl cannot name is
    one it could delete or misreport rather than one it may pass over.
    """
    images = (await _listing(session, listing_id)).get("listingImages")
    if not isinstance(images, list):
        raise HostawayProtocolError("photo_set_invalid", endpoint=f"/listings/{listing_id}")
    photos: list[tuple[int, dict[str, Any]]] = []
    for image in images:
        image_id = read_id(image.get("id")) if isinstance(image, dict) else None
        if image_id is None:
            raise HostawayProtocolError("photo_id_invalid", endpoint=f"/listings/{listing_id}")
        photos.append((image_id, image))
    return photos


def _captions_of(image: Mapping[str, Any]) -> dict[str, Any]:
    """The four captions one photo carries, which is what a caption write controls."""
    return {field: image.get(field) for field in CAPTION_FIELDS}


def _captions_read(image: Mapping[str, Any], sent: Mapping[str, Any] | None) -> Any:
    """The captions a photo shows after a write, or ``UNREAD`` when it does not show them.

    With nothing sent the photo was to be deleted, and any photo still there says it was not.
    """
    if sent is None:
        return _captions_of(image)
    # A caption is text, or null when there is none. Anything else shows nothing.
    shown = {key: image[key] for key in sent if key in image and isinstance(image[key], str | None)}
    differs = any(value != sent[key] for key, value in shown.items())
    return _captions_of(image) if differs or len(shown) == len(sent) else UNREAD


def _sort_order(image: Mapping[str, Any]) -> int:
    """Where a photo sits in the listing's own order."""
    order = image.get("sortOrder")
    return order if isinstance(order, int) else 0


def _values_across(days: Sequence[Mapping[str, Any]], field: str) -> list[Any]:
    """The distinct values a field holds across the range, so a diff shows what it hides."""
    seen: list[Any] = []
    for day in days:
        value = day.get(field)
        if value not in seen:
            seen.append(value)
    return sorted(seen, key=repr)


def _resolve_catalog(
    catalog: Sequence[Mapping[str, Any]], tokens: Sequence[Any], *, kind: str
) -> list[int]:
    """Catalog IDs for what the operator typed or wrote: a catalog name, or an ID.

    An ID the account's catalog does not publish is refused rather than sent: it is a
    valid number that stands for another row, or for none at all. Names match
    whatever their case; order is the caller's, because a bed configuration is read
    back positionally.
    """
    by_name = {str(row["name"]).lower(): int(row["id"]) for row in catalog}
    known = set(by_name.values())
    resolved: list[int] = []
    for token in tokens:
        text = str(token).strip()
        number = read_id(text)
        if number is not None and number in known:
            resolved.append(number)
        elif text.lower() in by_name:
            resolved.append(by_name[text.lower()])
        else:
            raise Refusal(f"Unknown {kind}: {token!r}")
    return resolved


def _draft(path: Path, *, required: Mapping[str, str] = REQUIRED_DRAFT_KEYS) -> dict[str, Any]:
    """The listing draft, or a refusal naming the key that is missing or misshapen.

    Read before a session exists, so a draft that cannot become a listing costs no
    Hostaway call: the whole point of the checks here is that nothing is sent — not
    even the catalog reads a create makes before it builds anything.

    ``required`` is the set of keys the caller cannot do without. A create needs a
    title; a backfill adds to a listing that
    already has all three, so it passes none.
    """
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise Refusal(f"{path} is not valid YAML: {error}") from error
    if not isinstance(document, dict):
        raise Refusal(f"{path} must be a YAML mapping describing one listing.")
    for key, purpose in required.items():
        if not document.get(key):
            raise Refusal(f"{path} has no {key}: {purpose}.")
    for key, (shape, expected) in DRAFT_SHAPES.items():
        value = document.get(key)
        if value is not None and not isinstance(value, shape):
            raise Refusal(f"{path}: {key} must be {expected}.")
    for index, bed in enumerate(document.get("bed_config") or []):
        if not isinstance(bed, Mapping):
            raise Refusal(
                f"{path}: bed_config[{index}] must be a mapping of room_id, bed_type "
                "and quantity, not one name on its own."
            )
    return document


async def _bed_type_ids(session: HostawaySession, draft: Mapping[str, Any]) -> dict[str, int]:
    """The draft's own bed labels mapped to this account's bed-type IDs."""
    labels = [str(bed.get("bed_type")) for bed in draft.get("bed_config") or []]
    if not labels:
        return {}
    ids = _resolve_catalog(await session.get_bed_types(), labels, kind="bed type")
    return dict(zip(labels, ids, strict=True))


async def _map_link_field_id(session: HostawaySession, draft: Mapping[str, Any]) -> int | None:
    """The custom-field ID the map link is written under, if the draft names one.

    A custom field ID belongs to the account that published it, so the draft names
    the field and the account's catalog answers with the number. A draft that names
    no field, or carries no link, writes no custom field at all.
    """
    field_name = draft.get("map_link_custom_field")
    address = draft.get("address") or {}
    if not field_name or not address.get("google_map_link"):
        return None
    catalog = await session.get_custom_fields()
    return _resolve_catalog(catalog, [field_name], kind="listing custom field")[0]


async def _refuse_duplicate_name(session: HostawaySession, title: str) -> None:
    """Stop if the account already has a listing of this name.

    A create cannot be retried and cannot be taken back, and two listings of the
    same name are indistinguishable in every table an operator reads afterwards.
    """
    offset = 0
    for _ in range(MAX_LISTING_PAGES):
        try:
            page = await session.list_listings_page(limit=LISTING_PAGE_SIZE, offset=offset)
        except HostawayPaginationError as error:
            # The strict seam names the contract Hostaway broke, which is the right
            # thing to keep and the wrong thing to hand an operator on its own.
            axi.fail(
                f"Hostaway did not answer a page this walk can trust ({error.code}), "
                f"so a listing named {title!r} cannot be ruled out. Nothing sent.",
                code=PROTOCOL_CODE,
                exit_code=HOSTAWAY_EXIT_CODE,
                hints=["Re-run the same command; the duplicate check walks the account again"],
            )
        if any(str(listing.get("name")) == title for listing in page.result):
            raise Refusal(
                f"A listing named {title!r} already exists on this account; "
                "refusing to create a second one.",
                hints=[
                    "Run `hsctl listings` to find it, or give the draft a different title "
                    "to create another listing"
                ],
            )
        offset = page.next_offset
        if offset >= page.count:
            return
    raise Refusal(
        f"Could not read the whole account within {MAX_LISTING_PAGES} pages, so a "
        "listing of this name cannot be ruled out. Nothing sent."
    )


def _as_sent(sent: Any, observed: Any) -> Any:
    """A read-back row projected onto the keys the write actually sent.

    Hostaway gives every row of a sub-resource array an ID of its own and a
    back-reference to the listing, neither of which a create sends, so comparing
    whole rows would report a field dropped on a write that landed perfectly.
    """
    if not isinstance(sent, list) or not isinstance(observed, list) or len(sent) != len(observed):
        return observed
    return [
        {key: row.get(key) for key in sent_row}
        if isinstance(sent_row, Mapping) and isinstance(row, Mapping)
        else row
        for sent_row, row in zip(sent, observed, strict=True)
    ]


def _amenity_view(listing: Mapping[str, Any], listing_id: int) -> str:
    """Show only the amenity field, or the summary if that field is missing."""
    view = f"hsctl get {listing_id}"
    return f"{view} --fields listingAmenities" if "listingAmenities" in listing else view


def _amenity_ids(listing: Mapping[str, Any], listing_id: int) -> list[int]:
    """The same IDs ``listing-amenities`` reads, for a command that merges them.

    An absent array is not an empty one, nor is a row nobody can read an amenity that
    is not there, and a write sends the whole set, so a set computed from a guess
    would delete amenities the listing actually has.
    """
    if not _has_readable_amenities(listing):
        axi.fail(
            f"Listing {listing_id} came back without a readable amenity set; "
            "refusing to compute a merge that could delete amenities it has.",
            code=PROTOCOL_CODE,
            exit_code=HOSTAWAY_EXIT_CODE,
            hints=[f"Run `{_amenity_view(listing, listing_id)}` to see what Hostaway returns"],
        )
    return _listing_amenity_ids(listing)


def _has_readable_amenities(listing: Mapping[str, Any]) -> bool:
    """Does the listing carry an amenity set with every amenity in it named?"""
    rows = listing.get("listingAmenities")
    return isinstance(rows, list) and all(_amenity_id(row) is not None for row in rows)


def _amenity_notices(
    current: Sequence[int],
    added: Sequence[int],
    removed: Sequence[int],
    names: Mapping[int, str],
) -> list[str]:
    """What was asked for that the listing's own set makes a no-op."""
    notices = []
    if absent := sorted(set(removed) - set(current)):
        notices.append(f"Not on the listing, so not removed: {_named(absent, names)}")
    if present := sorted(set(added) & set(current)):
        notices.append(f"Already on the listing, so not added: {_named(present, names)}")
    return notices


def _named(amenity_ids: Sequence[int], names: Mapping[int, str]) -> str:
    """Amenity IDs as ``id:name`` pairs, because an ID alone names nothing."""
    return ", ".join(f"{a}:{names.get(a, '?')}" for a in amenity_ids) or "(none)"


# --- session and failures --------------------------------------------------


def _configuration() -> Configuration:
    """The operator's house defaults, or a refusal naming what to fix.

    A create merges the operator's own values into every payload and this package
    ships none of its own, so an absent or unreadable configuration stops the
    command before a session exists - nothing is sent (docs/adr/0002).
    """
    try:
        return load_config()
    except ConfigError as error:
        _setup_failed(
            error,
            f"Copy {EXAMPLE_CONFIG}, fill in your house defaults, and point HSCTL_CONFIG at it",
        )


def _with_session(operation: Callable[[HostawaySession], Awaitable[None]]) -> None:
    """Run one operation against a freshly built session, then close it."""

    async def runner() -> None:
        session = _build_session()
        try:
            await operation(session)
        finally:
            await session.aclose()

    try:
        asyncio.run(runner())
    except HostawayError as error:
        message, code, hints = _hostaway_failure(error)
        axi.fail(message, code=code, exit_code=HOSTAWAY_EXIT_CODE, hints=hints)


def _stdin_requested() -> bool:
    return _CREDENTIALS_STDIN.get()


def _account_label(account_id: str) -> str:
    return "(redacted)" if _stdin_requested() else account_id


def _stdin_credentials() -> Credentials:
    if sys.stdin.isatty():
        raise CredentialsError("Credential JSON must be supplied through non-terminal stdin.")
    try:
        raw = sys.stdin.read(16385)
        if len(raw) > 16384:
            raise ValueError
        values = json.loads(raw, object_pairs_hook=_unique_json_object)
    except (ValueError, UnicodeError, OSError, RecursionError):
        raise CredentialsError("Credential stdin must contain one valid JSON object.") from None
    if not isinstance(values, dict) or set(values) != {"account_id", "secret_key"}:
        raise CredentialsError("Credential JSON must contain account_id and secret_key only.")
    if any(not isinstance(values[key], str) or not values[key] for key in values):
        raise CredentialsError("Credential JSON values must be nonempty strings.")
    source = {
        ACCOUNT_ID_ENV_VAR: values["account_id"],
        SECRET_KEY_ENV_VAR: values["secret_key"],
        BASE_URL_ENV_VAR: os.environ.get(BASE_URL_ENV_VAR, ""),
        TOKEN_CACHE_ENV_VAR: os.environ.get(TOKEN_CACHE_ENV_VAR, ""),
    }
    return load_credentials(source)


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _build_session() -> HostawaySession:
    """The session this command runs on, announced before it is used."""
    try:
        credentials = _stdin_credentials() if _stdin_requested() else load_credentials()
    except CredentialsError as error:
        if _stdin_requested():
            _setup_failed(error, "Send valid credential JSON on non-terminal stdin")
        _setup_failed(error, "Run `hsctl doctor` to see which setting is missing")
    _announce(credentials)
    try:
        return HostawaySession(
            account_id=credentials.account_id,
            secret_key=credentials.secret_key,
            base_url=credentials.base_url,
            token_cache=_token_cache(credentials),
        )
    except TokenCacheError as error:
        if _stdin_requested():
            _setup_failed(
                TokenCacheError("The token cache cannot be used for this account."),
                "Repair or delete the token cache file, or unset HSCTL_TOKEN_CACHE",
            )
        _setup_failed(error, "Repair or delete the token cache file, or unset HSCTL_TOKEN_CACHE")


def _token_cache(credentials: Credentials) -> TokenCache | None:
    """The token cache this account is configured to use, if any."""
    if credentials.token_cache_path is None:
        return None
    return TokenCache(path=credentials.token_cache_path, account_id=credentials.account_id)


def _setup_failed(error: Exception, fix: str) -> NoReturn:
    """Report a setup problem the operator has to fix, and stop with nothing sent."""
    axi.fail(str(error), code=SETUP_CODE, exit_code=SETUP_EXIT_CODE, hints=[fix])


def _hostaway_failure(error: HostawayError) -> tuple[str, str, list[str]]:
    """The sentence, ``code:`` and next step for one way Hostaway can fail a request.

    The exit code is 1 for all of them: Hostaway refused or dropped the request. The
    code says which, because the next move differs - fix the credentials, wait out a
    rate limit, or look for a listing a create may have made before trying again.
    """
    if isinstance(error, HostawayCreateError):
        if error.code in CREATE_MAY_EXIST:
            return (
                f"The create may or may not have happened ({error.code}).",
                error.code,
                [
                    "Run `hsctl listings` and look for the draft's title. "
                    "Running create again could make a duplicate listing."
                ],
            )
        return (
            f"Hostaway did not create the listing ({error.code}).",
            error.code,
            ["Nothing was created; correct what Hostaway refused, then re-run"],
        )
    if isinstance(error, HostawayReadbackError):
        return (
            f"The write was sent and listing {error.listing_id} does not read back as sent "
            f"({error.code}).",
            error.code,
            [f"Run `hsctl get {error.listing_id}` to see what it carries before re-running"],
        )
    if isinstance(error, HostawayProtocolError):
        return (
            f"Hostaway answered {error.endpoint} in a form hsctl cannot trust ({error.code}).",
            PROTOCOL_CODE,
            ["Re-run the same command, and run `hsctl doctor` if it repeats"],
        )
    for kind, code, hint in HOSTAWAY_FAILURES:
        if isinstance(error, kind):
            return str(error), code, [hint]
    return (
        str(error),
        PROTOCOL_CODE,
        ["Re-run the same command, and run `hsctl doctor` if it repeats"],
    )


def _announce(credentials: Credentials) -> None:
    """Say which account and which surface, on stderr, before anything is sent."""
    surface = credentials.surface
    typer.secho(
        f"hsctl {surface} | account {_account_label(credentials.account_id)}"
        f" | {credentials.base_url}",
        fg=typer.colors.RED if surface is Surface.LIVE else typer.colors.CYAN,
        err=True,
    )


def _listing_amenity_ids(listing: Mapping[str, Any]) -> list[int]:
    """The amenity IDs a listing carries, in ascending order.

    A row's own ``id`` is the ID of the *attachment* of an amenity to this
    listing, not of the amenity: only ``amenityId`` names something the catalog
    can resolve, so a row without one is not counted rather than guessed at.
    """
    rows = listing.get("listingAmenities") or []
    return sorted({amenity_id for row in rows if (amenity_id := _amenity_id(row)) is not None})


def _amenity_id(row: Any) -> int | None:
    """The amenity one ``listingAmenities`` row names, or ``None`` when it names none."""
    return read_id(row.get("amenityId")) if isinstance(row, dict) else None
