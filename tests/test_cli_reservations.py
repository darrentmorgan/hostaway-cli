"""``hsctl reservation-lookup``, driven through the CLI test runner (seam 1).

The headline behaviour is what is *not* printed: every mocked reservation here
carries a guest name, a guest email and a phone number, so an assertion that
none of them reaches the terminal is a real assertion rather than a hope.
"""

from __future__ import annotations

import json

import pytest
import respx
from aiolimiter import AsyncLimiter
from typer.testing import CliRunner

from hostaway_cli.cli import app
from hostaway_cli.reservations import SAFE_RESERVATION_FIELDS
from hostaway_mocks import cli_env, mock_access_tokens, mock_endpoint, ok, reservation, toon

runner = CliRunner()

WINDOW = ["--departure-start", "2026-07-01", "--departure-end", "2026-07-31"]


@pytest.fixture
def no_rate_limit_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bypass aiolimiter's 15-req/10 s wait in mocked paging tests.

    ``tests/test_session_rate_limit.py`` exercises the real limiter.
    """

    async def _no_wait(self: AsyncLimiter, amount: float = 1) -> None:
        return None

    monkeypatch.setattr(AsyncLimiter, "acquire", _no_wait)


def personal_values(booking: dict[str, object]) -> list[str]:
    """The planted guest details that must never appear in the output."""
    return [str(booking[key]) for key in ("guestName", "guestEmail", "phone", "guestAddress")]


def test_reservation_lookup_prints_only_the_safe_reservation_fields(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    booking = reservation()
    mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([booking])])

    result = runner.invoke(app, ["reservation-lookup", *WINDOW, "--json"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [
        {
            "id": 5001,
            "reservationId": "HA-5001",
            "channelReservationId": "CH-5001",
            "channelName": "airbnbOfficial",
            "listingMapId": 1001,
            "listingName": "Villa Saka",
            "arrivalDate": "2026-07-01",
            "departureDate": "2026-07-05",
            "reservationDate": "2026-07-01 06:12:40",
            "status": "new",
            "totalPrice": 1375.0,
            "currency": "AUD",
            "currencyCode": "AUD",
            "paymentStatus": "Paid",
        }
    ]
    for planted in personal_values(booking):
        assert planted not in result.stdout
        assert planted not in result.stderr


def test_reservation_lookup_asks_hostaway_for_one_listing_when_given_one(
    respx_mock: respx.MockRouter,
) -> None:
    """The window is the bound; a listing narrows it, and both go to Hostaway."""
    mock_access_tokens(respx_mock)
    booking = reservation(listing_id=1002, listing_name="Villa Nira")
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([booking])])

    result = runner.invoke(
        app, ["reservation-lookup", *WINDOW, "--listing", "1002", "--json"], env=cli_env()
    )

    assert result.exit_code == 0, result.output
    query = dict(route.calls[0].request.url.params)
    assert query["listingId"] == "1002"
    assert query["departureStartDate"] == "2026-07-01"
    assert query["departureEndDate"] == "2026-07-31"
    assert json.loads(result.stdout)[0]["listingName"] == "Villa Nira"


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param("2026-07-31", "2026-07-01", id="ends_before_it_starts"),
        pytest.param("last tuesday", "2026-07-31", id="not_a_date"),
        pytest.param("2026-01-01", "2027-06-01", id="wider_than_a_year"),
    ],
)
def test_reservation_lookup_refuses_a_window_it_cannot_bound(
    respx_mock: respx.MockRouter, start: str, end: str
) -> None:
    """The window bounds the search, so an unbounded one is refused before sending."""
    mock_access_tokens(respx_mock)
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([reservation()])])

    result = runner.invoke(
        app,
        ["reservation-lookup", "--departure-start", start, "--departure-end", end],
        env=cli_env(),
    )

    assert result.exit_code == 2, result.output
    assert not route.called


def test_reservation_lookup_walks_on_while_hostaway_keeps_filling_the_page(
    respx_mock: respx.MockRouter,
) -> None:
    """A full page means there may be more; a short one means the window is exhausted."""
    mock_access_tokens(respx_mock)
    full_page = [reservation(5000 + n) for n in range(100)]
    last_page = [reservation(5100)]
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok(full_page), ok(last_page)])

    result = runner.invoke(app, ["reservation-lookup", *WINDOW], env=cli_env())

    assert result.exit_code == 0, result.output
    printed = toon(result.stdout)
    assert printed["count"] == 101
    assert printed["reservations"][-1]["id"] == 5100
    assert [dict(call.request.url.params)["offset"] for call in route.calls] == ["0", "100"]


def test_reservation_lookup_stops_rather_than_crawl_a_window_without_an_end(
    respx_mock: respx.MockRouter, no_rate_limit_wait: None
) -> None:
    """Every page comes back full: the command gives up and says how to fix it."""
    mock_access_tokens(respx_mock)
    full_page = [reservation(5000 + n) for n in range(100)]
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok(full_page)])

    result = runner.invoke(app, ["reservation-lookup", *WINDOW], env=cli_env())

    assert result.exit_code == 2, result.output
    assert len(route.calls) == 20
    refusal = toon(result.stdout)
    assert "narrow" in refusal["error"].lower()
    assert "reservations" not in refusal


def test_reservation_lookup_narrows_to_the_reservations_it_was_asked_for(
    respx_mock: respx.MockRouter,
) -> None:
    """A reservation is named by its Hostaway ID or by either channel ID it carries."""
    mock_access_tokens(respx_mock)
    page = [reservation(5001), reservation(5002), reservation(5003)]
    mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok(page)])

    result = runner.invoke(
        app,
        [
            "reservation-lookup",
            *WINDOW,
            "--reservation-id",
            "CH-5003",
            "--reservation-id",
            "5001",
        ],
        env=cli_env(),
    )

    assert result.exit_code == 0, result.output
    assert [booking["id"] for booking in toon(result.stdout)["reservations"]] == [5003, 5001]


def test_reservation_lookup_names_what_the_window_does_not_hold(
    respx_mock: respx.MockRouter,
) -> None:
    """Printing three rows where four were asked for is how a reconciliation goes wrong."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([reservation(5001)])])

    result = runner.invoke(
        app,
        [
            "reservation-lookup",
            *WINDOW,
            "--reservation-id",
            "HA-5001",
            "--reservation-id",
            "CH-9999",
        ],
        env=cli_env(),
    )

    assert result.exit_code == 2, result.output
    refusal = toon(result.stdout)
    assert "CH-9999" in refusal["error"]
    assert "reservations" not in refusal


def test_reservation_lookup_stops_reading_once_it_has_what_it_was_asked_for(
    respx_mock: respx.MockRouter,
) -> None:
    """A full first page holds the named reservation, so the second is never fetched."""
    mock_access_tokens(respx_mock)
    full_page = [reservation(5000 + n) for n in range(100)]
    route = mock_endpoint(
        respx_mock, "GET", "/reservations", steps=[ok(full_page), ok([reservation(5200)])]
    )

    result = runner.invoke(
        app, ["reservation-lookup", *WINDOW, "--reservation-id", "HA-5007"], env=cli_env()
    )

    assert result.exit_code == 0, result.output
    assert [booking["id"] for booking in toon(result.stdout)["reservations"]] == [5007]
    assert len(route.calls) == 1


def test_reservation_lookup_refuses_more_reservation_ids_than_it_will_search_for(
    respx_mock: respx.MockRouter,
) -> None:
    """Fifty is a reconciliation; more than that is an export, and is refused."""
    mock_access_tokens(respx_mock)
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([reservation()])])
    named = [arg for n in range(51) for arg in ("--reservation-id", f"HA-{6000 + n}")]

    result = runner.invoke(app, ["reservation-lookup", *WINDOW, *named], env=cli_env())

    assert result.exit_code == 2, result.output
    assert not route.called


# The personal fields Hostaway sends on a reservation, each planted with a value that
# appears nowhere else in the fixture, so finding one in the output is finding a leak.
GUEST_DETAILS = {
    "guestName": "Jamie Invented",
    "guestFirstName": "Jamiesyn",
    "guestLastName": "Inventedottir",
    "guestEmail": "jamie@example.invalid",
    "phone": "+15550000001",
    "guestAddress": "12 Imaginary Street",
    "guestCity": "Inventedville",
    "guestZipCode": "99999",
    "guestCountry": "Nowhereland",
    "guestPicture": "https://images.example.invalid/guest-5001.jpg",
}


def test_no_fields_request_of_up_to_two_keys_prints_a_guest_detail(
    respx_mock: respx.MockRouter,
) -> None:
    """Rule: reservation-lookup never prints a guest's details, whatever --fields asks for.

    README and SECURITY.md promise it, and ``--fields`` is a path a request can take to
    ask for them by name. Bounded check: every ``--fields`` list of up to two keys drawn
    from the safe fields, every guest field above and one key Hostaway does not send, in
    both TOON and ``--json``. A list of safe fields alone must still succeed, so the rule
    is not met by refusing everything.
    """
    mock_access_tokens(respx_mock)
    booking = reservation() | GUEST_DETAILS
    mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([booking])])
    keys = [*SAFE_RESERVATION_FIELDS, *GUEST_DETAILS, "notAField"]
    requests = [[], *([key] for key in keys), *([a, b] for a in keys for b in keys)]

    for asked in requests:
        for mode in ([], ["--json"]):
            fields = ["--fields", ",".join(asked)] if asked else []
            result = runner.invoke(
                app, ["reservation-lookup", *WINDOW, *fields, *mode], env=cli_env()
            )

            case = f"--fields {','.join(asked)} {' '.join(mode)}"
            leaked = [value for value in GUEST_DETAILS.values() if value in result.output]
            assert not leaked, f"{case} printed {leaked}"
            all_safe = all(key in SAFE_RESERVATION_FIELDS for key in asked)
            assert result.exit_code == (0 if all_safe else 2), f"{case}: {result.output}"
