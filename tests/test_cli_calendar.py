"""``hsctl calendar``, driven through the CLI test runner (seam 1).

A calendar day carries availability, price, the stay bounds, the two closures
and a note, and every one of them is something an operator later writes back
with ``calendar-set``.  So the read prints all of them, and prints nothing it
cannot actually read: a blank is a blank, never a guessed ``no``.
"""

from __future__ import annotations

import respx
from typer.testing import CliRunner

from hostaway_cli.cli import app
from hostaway_mocks import calendar_day, cli_env, mock_access_tokens, mock_endpoint, ok, toon

runner = CliRunner()


def test_calendar_renders_one_row_for_every_day_hostaway_returns(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    days = [
        calendar_day("2026-07-01"),
        calendar_day("2026-07-02", is_available=0, note="Owner stay"),
    ]
    route = mock_endpoint(respx_mock, "GET", "/listings/1001/calendar", steps=[ok(days)])

    result = runner.invoke(
        app,
        ["calendar", "1001", "--start", "2026-07-01", "--end", "2026-07-02"],
        env=cli_env(),
    )

    assert result.exit_code == 0, result.output
    data = toon(result.stdout)
    assert data["range"] == "2026-07-01..2026-07-02"
    assert data["summary"] == "2 days, 1 available, 1 blocked"
    assert data["days"] == days
    assert dict(route.calls[0].request.url.params) == {
        "startDate": "2026-07-01",
        "endDate": "2026-07-02",
    }


def test_calendar_says_which_end_of_a_stay_each_day_is_closed_on(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    days = [
        calendar_day("2026-07-01", closed_on_arrival=1),
        calendar_day("2026-07-02", closed_on_departure=1),
        calendar_day("2026-07-03", closed_on_arrival=1, closed_on_departure=1),
    ]
    mock_endpoint(respx_mock, "GET", "/listings/1001/calendar", steps=[ok(days)])

    result = runner.invoke(
        app,
        ["calendar", "1001", "--start", "2026-07-01", "--end", "2026-07-03"],
        env=cli_env(),
    )

    assert result.exit_code == 0, result.output
    closures = [
        (day["closedOnArrival"], day["closedOnDeparture"]) for day in toon(result.stdout)["days"]
    ]
    assert closures == [(1, 0), (0, 1), (1, 1)]


def test_calendar_leaves_blank_what_hostaway_did_not_send(
    respx_mock: respx.MockRouter,
) -> None:
    """An availability this command cannot read is not a day that is closed."""
    mock_access_tokens(respx_mock)
    day = calendar_day("2026-07-01", isAvailable=None, price=None, maximumStay=None)
    mock_endpoint(respx_mock, "GET", "/listings/1001/calendar", steps=[ok([day])])

    result = runner.invoke(
        app,
        ["calendar", "1001", "--start", "2026-07-01", "--end", "2026-07-01"],
        env=cli_env(),
    )

    assert result.exit_code == 0, result.output
    data = toon(result.stdout)
    assert data["summary"] == "1 day, 0 available, 0 blocked, 1 unreadable"
    assert data["days"] == [day]
