"""``hsctl listings`` and ``hsctl get``, driven through the CLI test runner.

Seam 1: the command is invoked exactly as an operator invokes it, credentials
arrive through the environment, and only the HTTP layer is mocked.  Assertions
are on what the operator sees — the rendered table, the JSON, the banner on
stderr — never on how the command reaches Hostaway.
"""

from __future__ import annotations

import json

import respx
from typer.testing import CliRunner

from hostaway_cli.cli import app
from hostaway_mocks import (
    cli_env,
    hints,
    mock_access_tokens,
    mock_endpoint,
    ok,
    toon,
    villa,
    villas,
)

runner = CliRunner()


def test_listings_renders_a_table_of_id_name_internal_name_and_channel_status(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok(villas(), count=5)])

    result = runner.invoke(app, ["listings"], env=cli_env())

    assert result.exit_code == 0, result.output
    data = toon(result.stdout)
    assert data["count"] == 5
    assert data["listings"][0] == {
        "id": 1001,
        "name": "Villa Saka",
        "internalListingName": "Villa Saka (internal)",
        "airbnbExportStatus": "exported",
    }
    assert data["listings"][4] == {
        "id": 1005,
        "name": "Villa Padma",
        "internalListingName": "Villa Padma (internal)",
        "airbnbExportStatus": "not exported",
    }


def test_listings_says_how_many_of_the_total_it_is_showing(
    respx_mock: respx.MockRouter,
) -> None:
    """A page smaller than the account is a fact the operator has to be told."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok(villas(), count=41)])

    result = runner.invoke(app, ["listings"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert toon(result.stdout)["count"] == "5 of 41 total"
    assert "Run `hsctl listings --offset 5 --limit 200` for the next 36 of 36 more" in hints(
        result.stdout
    )


def test_listings_prints_a_placeholder_where_a_listing_carries_no_value(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(
        respx_mock,
        "GET",
        "/listings",
        steps=[ok([villa(1001, name="Villa Saka", internalListingName=None)], count=1)],
    )

    result = runner.invoke(app, ["listings"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert toon(result.stdout)["listings"][0]["internalListingName"] is None


def test_get_prints_the_whole_listing_as_json(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    listing = villa(1001, name="Villa Saka", price=275, currencyCode="AUD")
    route = mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(listing)])

    result = runner.invoke(app, ["get", "1001", "--json"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == listing
    assert route.calls[0].request.url.path == "/v1/listings/1001"


def test_listings_counts_what_it_prints_when_hostaway_sends_no_usable_total(
    respx_mock: respx.MockRouter,
) -> None:
    """A total the session could not read is zero, and zero is not what is shown."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok(villas(), count="unreadable")])

    result = runner.invoke(app, ["listings"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert toon(result.stdout)["count"] == 5


def test_listings_never_truncates_an_id(respx_mock: respx.MockRouter) -> None:
    """A shortened ID is the wrong listing, and a reader cannot tell which."""
    long_name = "Villa Saka with an Unreasonably Long Marketing Name By The Sea"
    mock_access_tokens(respx_mock)
    mock_endpoint(
        respx_mock,
        "GET",
        "/listings",
        steps=[ok([villa(123456789012, name=long_name)], count=1)],
    )

    result = runner.invoke(app, ["listings"], env=cli_env())

    assert result.exit_code == 0, result.output
    row = toon(result.stdout)["listings"][0]
    assert (row["id"], row["name"]) == (123456789012, long_name)


def test_listings_will_not_print_a_secret_for_every_listing_at_once(
    respx_mock: respx.MockRouter,
) -> None:
    """A door code is read one listing at a time, never as a column of the account."""
    mock_access_tokens(respx_mock)
    route = mock_endpoint(
        respx_mock,
        "GET",
        "/listings",
        steps=[ok([villa(1001, doorSecurityCode="4821"), villa(1002, doorSecurityCode="7350")])],
    )

    result = runner.invoke(app, ["listings", "--fields", "city,doorSecurityCode"], env=cli_env())

    assert result.exit_code == 2, result.output
    assert toon(result.stdout)["code"] == "usage"
    assert "4821" not in result.output
    assert "7350" not in result.output
    assert not route.called
