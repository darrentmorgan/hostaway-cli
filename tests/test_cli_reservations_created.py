"""Created-reservation reads use only safe fields and bounded Hostaway requests."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from typer.testing import CliRunner

from hostaway_cli.cli import app
from hostaway_cli.reservations import SAFE_RESERVATION_FIELDS
from hostaway_mocks import cli_env, mock_access_tokens, mock_endpoint, ok, reservation, toon

runner = CliRunner()
SINCE = ["--since", "2026-07-01T09:30:00"]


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
    assert "ignore" in doc["notices"][1]
    assert "incomplete" in doc["notices"][2]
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


def test_created_reservations_has_a_hard_page_limit(respx_mock: respx.MockRouter) -> None:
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
    respx_mock: respx.MockRouter, page_count: int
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
