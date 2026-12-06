"""``hsctl amenities`` and ``hsctl listing-amenities`` through the CLI runner (seam 1).

Both commands exist to plan an amenity change, and an amenity write replaces the
listing's whole set, so what an operator needs first is the truth about two
lists: what the account's catalog publishes, and what this listing already has.
"""

from __future__ import annotations

import respx
from typer.testing import CliRunner

from hostaway_cli.cli import app
from hostaway_mocks import (
    amenity_catalog,
    cli_env,
    mock_access_tokens,
    mock_endpoint,
    ok,
    toon,
    villa,
)

runner = CliRunner()


def test_amenities_lists_the_account_catalog(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(amenity_catalog())])

    result = runner.invoke(app, ["amenities"], env=cli_env())

    assert result.exit_code == 0, result.output
    data = toon(result.stdout)
    assert data["count"] == 5
    assert data["amenities"][0] == {"id": 1, "name": "Wifi"}
    assert data["amenities"][4] == {"id": 5, "name": "Kitchen"}


def test_amenities_searches_the_catalog_by_name(respx_mock: respx.MockRouter) -> None:
    """The search is a substring, whatever its case, and says what it left out."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(amenity_catalog())])

    result = runner.invoke(app, ["amenities", "--search", "POOL"], env=cli_env())

    assert result.exit_code == 0, result.output
    data = toon(result.stdout)
    assert data["count"] == '2 of 5 match "POOL"'
    assert [row["name"] for row in data["amenities"]] == ["Private pool", "Pool towels"]


def test_listing_amenities_resolves_a_listing_set_to_catalog_names(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(amenity_catalog())])
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(villa(1001, amenity_ids=(3, 1)))])

    result = runner.invoke(app, ["listing-amenities", "1001"], env=cli_env())

    assert result.exit_code == 0, result.output
    data = toon(result.stdout)
    assert (data["listing"], data["count"]) == (1001, 2)
    assert data["amenities"] == [{"id": 1, "name": "Wifi"}, {"id": 3, "name": "Air conditioning"}]


def test_listing_amenities_says_so_when_the_catalog_does_not_publish_one(
    respx_mock: respx.MockRouter,
) -> None:
    """An unnamed ID is still shown: it is the one the operator has to ask about."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(amenity_catalog())])
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(villa(1001, amenity_ids=(1, 87)))])

    result = runner.invoke(app, ["listing-amenities", "1001"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert toon(result.stdout)["amenities"][1] == {"id": 87, "name": "(unknown)"}
