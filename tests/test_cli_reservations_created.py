"""Created-reservation reads use only safe fields and bounded Hostaway requests."""

from __future__ import annotations

import itertools
import json
from typing import Any

import httpx
import pytest
import respx
from aiolimiter import AsyncLimiter
from typer.testing import CliRunner

from hostaway_cli.cli import app
from hostaway_cli.reservations import SAFE_RESERVATION_FIELDS
from hostaway_mocks import cli_env, mock_access_tokens, mock_endpoint, ok, reservation, toon

runner = CliRunner()
SINCE = ["--since", "2026-07-01T09:30:00"]


@pytest.fixture
def no_rate_limit_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bypass aiolimiter's 15-req/10 s wait in mocked paging tests.

    ``tests/test_session_rate_limit.py`` exercises the real limiter.
    """

    async def _no_wait(self: AsyncLimiter, amount: float = 1) -> None:
        return None

    monkeypatch.setattr(AsyncLimiter, "acquire", _no_wait)


def test_created_reservations_requests_the_documented_filter_and_cursor(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    route = mock_endpoint(
        respx_mock,
        "GET",
        "/reservations",
        steps=[ok([reservation(5001)]), ok([reservation(5002)]), ok([])],
    )
    result = runner.invoke(app, ["reservations-created", *SINCE, "--json"], env=cli_env())
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert [row["id"] for row in doc["reservations"]] == [5001, 5002]
    assert doc["pagination"] == "end"
    assert "date only" in doc["notices"][0]
    assert "incomplete" in doc["notices"][1]
    assert len(doc["notices"]) == 2
    assert [dict(call.request.url.params) for call in route.calls] == [
        {"dateType": "creation", "startDate": "2026-07-01", "limit": "100"},
        {"dateType": "creation", "startDate": "2026-07-01", "limit": "100", "afterId": "5001"},
        {"dateType": "creation", "startDate": "2026-07-01", "limit": "100", "afterId": "5002"},
    ]
    assert all(call.request.method == "GET" for call in route.calls)


def test_created_reservations_rejects_bad_time_before_hostaway(
    respx_mock: respx.MockRouter,
) -> None:
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([])])
    result = runner.invoke(app, ["reservations-created", "--since", "Monday"], env=cli_env())
    assert result.exit_code == 2
    assert not route.called


def test_created_reservations_stops_on_repeated_cursor(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([reservation()])])
    result = runner.invoke(app, ["reservations-created", *SINCE, "--json"], env=cli_env())
    doc = json.loads(result.stdout)
    assert result.exit_code == 0
    assert doc["pagination"] == "repeated_cursor"
    assert len(doc["reservations"]) == 1
    assert "incomplete" in doc["notices"][-1]
    assert len(route.calls) == 2


def test_created_reservations_has_a_hard_page_limit(
    respx_mock: respx.MockRouter, no_rate_limit_wait: None
) -> None:
    mock_access_tokens(respx_mock)
    pages = [ok([reservation(5000 + i)]) for i in range(21)]
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=pages)
    result = runner.invoke(app, ["reservations-created", *SINCE, "--json"], env=cli_env())
    doc = json.loads(result.stdout)
    assert result.exit_code == 0
    assert len(route.calls) == 20
    assert len(doc["reservations"]) == 20
    assert doc["pagination"] == "page_limit"
    assert "incomplete" in doc["notices"][-1]


def test_created_reservations_refuses_malformed_page(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(
        respx_mock,
        "GET",
        "/reservations",
        steps=[httpx.Response(200, json={"status": "success", "result": {}})],
    )
    result = runner.invoke(app, ["reservations-created", *SINCE], env=cli_env())
    assert result.exit_code == 1
    assert toon(result.stdout)["code"] == "protocol"


def test_created_reservations_never_emits_guest_fields_in_either_output(
    respx_mock: respx.MockRouter,
) -> None:
    """The read-only listing must preserve the safe-field boundary in both output modes."""
    mock_access_tokens(respx_mock)
    booking = reservation() | {
        "newGuestField": "Unlisted personal value",
        "listingName": {"guestName": "Nested personal value"},
    }
    mock_endpoint(
        respx_mock, "GET", "/reservations", steps=[ok([booking]), ok([]), ok([booking]), ok([])]
    )
    for mode in ([], ["--json"]):
        result = runner.invoke(app, ["reservations-created", *SINCE, *mode], env=cli_env())
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout) if mode else toon(result.stdout)
        assert set(doc["reservations"][0]) == set(SAFE_RESERVATION_FIELDS)
        for forbidden in (
            "Jamie Invented",
            "jamie@example.invalid",
            "+15550000001",
            "12 Imaginary Street",
            "Unlisted personal value",
            "Nested personal value",
        ):
            assert forbidden not in result.output


@pytest.mark.parametrize("page_count", range(21))
def test_created_paging_is_bounded_for_each_length_up_to_the_cap(
    respx_mock: respx.MockRouter, page_count: int, no_rate_limit_wait: None
) -> None:
    """The task requires a bounded read and a warning whenever the bound stops it."""
    mock_access_tokens(respx_mock)
    pages = [ok([reservation(5000 + i)]) for i in range(page_count)] + [ok([])]
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=pages)
    result = runner.invoke(app, ["reservations-created", *SINCE, "--json"], env=cli_env())
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert len(route.calls) == min(page_count + 1, 20)
    assert len(doc["reservations"]) == page_count
    assert doc["pagination"] == ("page_limit" if page_count == 20 else "end")
    if page_count == 20:
        assert "incomplete" in doc["notices"][-1]


def test_created_reservations_leaves_out_what_hostaway_returned_despite_its_filter(
    respx_mock: respx.MockRouter,
) -> None:
    """An account still on Hostaway's previous list query ignores ``dateType=creation`` and
    returns its whole history; the output must hold only reservations booked since, and say
    that Hostaway ignored the filter."""
    mock_access_tokens(respx_mock)
    history = [
        reservation(5001, reservationDate="2025-03-14 10:02:11"),
        reservation(5002, reservationDate="2026-06-30 23:59:59"),
        reservation(5003, reservationDate="2026-07-01 00:00:00"),
        reservation(5004, reservationDate="2026-07-03 17:45:09"),
    ]
    mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok(history), ok([])])

    result = runner.invoke(app, ["reservations-created", *SINCE, "--json"], env=cli_env())

    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert [(row["id"], row["reservationDate"]) for row in doc["reservations"]] == [
        (5003, "2026-07-01 00:00:00"),
        (5004, "2026-07-03 17:45:09"),
    ]
    assert doc["notices"] == [
        "Hostaway filters by date only; results can precede the supplied time.",
        "Hostaway ignored the creation filter; hsctl left out 2 of the 4 reservations it "
        "returned as booked before 2026-07-01.",
        "Reservations can move between pages while the search runs; results may be incomplete.",
    ]


def test_created_reservations_leaves_out_reservations_with_no_booking_date(
    respx_mock: respx.MockRouter,
) -> None:
    """A reservation whose booking date is missing or unreadable cannot be shown to be new."""
    mock_access_tokens(respx_mock)
    missing = reservation(5001)
    del missing["reservationDate"]
    page = [
        missing,
        reservation(5002, reservationDate=""),
        reservation(5003, reservationDate=None),
        reservation(5004, reservationDate="2026-07-02 08:30:00"),
    ]
    mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok(page), ok([])])

    result = runner.invoke(app, ["reservations-created", *SINCE, "--json"], env=cli_env())

    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert [row["id"] for row in doc["reservations"]] == [5004]
    assert (
        "hsctl left out 3 of the 4 reservations Hostaway returned as carrying no readable "
        "booking date." in doc["notices"]
    )
    assert not any("ignored" in note for note in doc["notices"])


def test_created_reservations_searches_from_the_utc_day_of_a_zoned_since(
    respx_mock: respx.MockRouter,
) -> None:
    """8:30 on 1 July in Adelaide (UTC+9:30) is 23:00 on 30 June in UTC, the zone Hostaway
    keeps booking dates in, so a reservation booked at 23:30 UTC that evening is new."""
    mock_access_tokens(respx_mock)
    route = mock_endpoint(
        respx_mock,
        "GET",
        "/reservations",
        steps=[
            ok(
                [
                    reservation(5001, reservationDate="2026-06-29 22:00:00"),
                    reservation(5002, reservationDate="2026-06-30 23:30:00"),
                ]
            ),
            ok([]),
        ],
    )

    result = runner.invoke(
        app,
        ["reservations-created", "--since", "2026-07-01T08:30:00+09:30", "--json"],
        env=cli_env(),
    )

    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert route.calls[0].request.url.params["startDate"] == "2026-06-30"
    assert doc["date_filter"] == "2026-06-30"
    assert [row["id"] for row in doc["reservations"]] == [5002]


# Booking dates in the shapes a reservation can carry, against SINCE's day, 1 July 2026 in
# UTC. Each is labelled by hand with what the output must do with it: KEPT on or after
# that day, BEFORE it, or UNDATED when no day can be read. MISSING drops the field.
KEPT, BEFORE, UNDATED = "kept", "before", "undated"
MISSING = object()
BOOKING_DATE_SHAPES: tuple[tuple[object, str], ...] = (
    ("2025-03-14 10:02:11", BEFORE),
    ("2026-06-30 23:59:59", BEFORE),
    ("2026-07-01 00:00:00", KEPT),
    ("2026-07-01 06:12:40", KEPT),
    ("2026-07-01T08:00:00+09:30", BEFORE),
    ("2026-06-30T20:00:00-05:00", KEPT),
    (MISSING, UNDATED),
    (None, UNDATED),
    ("", UNDATED),
)
MOST_RESERVATIONS = 3


def _returned(shapes: tuple[tuple[object, str], ...]) -> list[dict[str, Any]]:
    rows = []
    for offset, (value, _label) in enumerate(shapes):
        row = reservation(5001 + offset)
        if value is MISSING:
            del row["reservationDate"]
        else:
            row["reservationDate"] = value
        rows.append(row)
    return rows


def test_created_output_holds_exactly_the_reservations_booked_since_for_every_short_page() -> None:
    """Rule: whatever Hostaway returns, the output holds exactly the reservations booked on or
    after the UTC day of --since, each with its booking date, in Hostaway's order; it says
    Hostaway ignored its creation filter exactly when Hostaway returned one booked earlier,
    and counts the reservations with no booking date exactly when there were some.

    Bounded check: every ordered list of up to MOST_RESERVATIONS reservations drawn from
    BOOKING_DATE_SHAPES, repeats included, as one page.
    """
    cases = 0
    for size in range(MOST_RESERVATIONS + 1):
        for shapes in itertools.product(BOOKING_DATE_SHAPES, repeat=size):
            labels = [label for _value, label in shapes]
            with respx.mock(assert_all_called=False) as router:
                mock_access_tokens(router)
                mock_endpoint(router, "GET", "/reservations", steps=[ok(_returned(shapes)), ok([])])
                result = runner.invoke(
                    app, ["reservations-created", *SINCE, "--json"], env=cli_env()
                )
            assert result.exit_code == 0, (shapes, result.output)
            doc = json.loads(result.stdout)
            assert [(row["id"], row["reservationDate"]) for row in doc["reservations"]] == [
                (5001 + offset, value)
                for offset, (value, label) in enumerate(shapes)
                if label == KEPT
            ], shapes
            before = labels.count(BEFORE)
            undated = labels.count(UNDATED)
            expected_notes = [
                "Hostaway filters by date only; results can precede the supplied time."
            ]
            if before:
                expected_notes.append(
                    f"Hostaway ignored the creation filter; hsctl left out {before} of the "
                    f"{size} reservations it returned as booked before 2026-07-01."
                )
            if undated:
                expected_notes.append(
                    f"hsctl left out {undated} of the {size} reservations Hostaway returned "
                    "as carrying no readable booking date."
                )
            expected_notes.append(
                "Reservations can move between pages while the search runs; "
                "results may be incomplete."
            )
            assert doc["notices"] == expected_notes, shapes
            cases += 1
    assert cases == sum(len(BOOKING_DATE_SHAPES) ** size for size in range(MOST_RESERVATIONS + 1))
