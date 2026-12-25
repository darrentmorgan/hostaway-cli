"""Hostaway may answer an ID as text: the same value under another JSON type.

Each test here takes an answer the suite already covers with numeric IDs and serves
it with every ID as text, through the CLI (seam 1), the session (seam 2) or the
pure comparison (seam 3). What must not change is what is sent, what is matched and
what the read-back says.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from typer.testing import CliRunner

from hostaway_cli import (
    HostawayCreateError,
    HostawayReadbackError,
    HostawaySession,
    export_listing_to_airbnb,
)
from hostaway_cli.cli import app
from hostaway_cli.config import load_config
from hostaway_cli.payloads import amenity_payload
from hostaway_cli.writes import Change, dropped
from hostaway_mocks import (
    ACCOUNT_ID,
    BASE_URL,
    SECRET_KEY,
    amenity_catalog,
    bed_type_catalog,
    cli_env,
    custom_field_catalog,
    diff,
    mock_access_tokens,
    mock_endpoint,
    ok,
    photo,
    property_type_catalog,
    readback,
    reservation,
    sent_bodies,
    sent_body,
    toon,
    villa,
    villas,
)

runner = CliRunner()

FULL_CONFIG = Path(__file__).parent / "fixtures" / "full-config.yaml"
DRAFT_PATH = Path(__file__).parent / "fixtures" / "villa-nira-draft.yaml"

# The first whole number a double cannot hold, and its neighbour that it can: read
# through a float, the two are one number.
BEYOND_DOUBLE = 2**53 + 1
NEIGHBOUR = 2**53


def as_text(value: Any, key: str = "") -> Any:
    """An answer with every ID in it as text, and nothing else about it changed."""
    if isinstance(value, dict):
        return {name: as_text(item, name) for name, item in value.items()}
    if isinstance(value, list):
        return [as_text(item, key) for item in value]
    if type(value) is int and (key == "id" or key.endswith("Id")):
        return str(value)
    return value


def session() -> HostawaySession:
    return HostawaySession(account_id=ACCOUNT_ID, secret_key=SECRET_KEY, base_url=BASE_URL)


def configured_env(**overrides: str | None) -> dict[str, str | None]:
    return cli_env(HSCTL_CONFIG=str(FULL_CONFIG), **overrides)


def plan_file(tmp_path: Path, rows: list[dict[str, object]]) -> str:
    path = tmp_path / "captions.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    return str(path)


# --- amenities: a write replaces the whole set ------------------------------


@pytest.mark.parametrize("catalog", [amenity_catalog(), as_text(amenity_catalog())])
def test_adding_an_amenity_keeps_the_ones_whose_ids_are_text(
    respx_mock: respx.MockRouter, catalog: list[dict[str, Any]]
) -> None:
    """Read as no amenities at all, these would be deleted by the write.

    Endpoints change one at a time, so the catalog may still answer in numbers.
    """
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(catalog)])
    mock_endpoint(
        respx_mock,
        "GET",
        "/listings/1001",
        steps=[ok(as_text(villa())), ok(as_text(villa(amenity_ids=(1, 2, 3, 4))))],
    )
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": "1001"})])

    result = runner.invoke(
        app, ["amenities-set", "1001", "--add", "Pool towels", "--apply"], env=cli_env()
    )

    assert result.exit_code == 0, result.output
    assert [row["amenityId"] for row in sent_body(put)["listingAmenities"]] == [1, 2, 3, 4]
    assert readback(result.stdout) == {"amenities": "stored"}


@pytest.mark.parametrize(
    "row", [{"id": 9002}, {"id": 9002, "amenityId": "02"}, {"id": 9002, "amenityId": None}, "2"]
)
def test_an_amenity_row_that_cannot_be_read_stops_the_merge(
    respx_mock: respx.MockRouter, row: object
) -> None:
    """Left out of the set that is sent, the amenity would be deleted unmentioned."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(amenity_catalog())])
    listing = villa(listingAmenities=[{"id": 9001, "amenityId": 1}, row])
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(listing)])
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])

    result = runner.invoke(app, ["amenities-set", "1001", "--add", "4", "--apply"], env=cli_env())

    assert result.exit_code == 1, result.output
    assert toon(result.stdout)["code"] == "protocol"
    assert not put.called


def test_listing_amenities_names_amenities_whose_ids_are_text(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(as_text(amenity_catalog()))])
    mock_endpoint(
        respx_mock, "GET", "/listings/1001", steps=[ok(as_text(villa(amenity_ids=(1, 2))))]
    )

    result = runner.invoke(app, ["listing-amenities", "1001"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert toon(result.stdout)["amenities"] == [
        {"id": 1, "name": "Wifi"},
        {"id": 2, "name": "Private pool"},
    ]


async def test_a_session_merge_reads_and_verifies_text_ids(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(
        respx_mock,
        "GET",
        "/listings/1001",
        steps=[
            ok(as_text(villa(amenity_ids=(1, 2)))),
            ok(as_text(villa(amenity_ids=(1, 2, BEYOND_DOUBLE)))),
        ],
    )
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": "1001"})])

    # A caller passing on the text ID Hostaway gave it asks for the same amenity.
    await session().merge_listing_amenities(1001, ["2", str(BEYOND_DOUBLE)])  # type: ignore[list-item]

    assert [row["amenityId"] for row in sent_body(put)["listingAmenities"]] == [1, 2, BEYOND_DOUBLE]


async def test_a_session_merge_refuses_an_id_with_a_leading_zero(
    respx_mock: respx.MockRouter,
) -> None:
    """``"02"`` is not a number written as text, so it is never read as 2."""
    mock_access_tokens(respx_mock)
    listing = villa(listingAmenities=[{"id": "9002", "amenityId": "02"}])
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(listing)])
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])

    with pytest.raises(HostawayReadbackError) as caught:
        await session().merge_listing_amenities(1001, [7])

    assert caught.value.code == "amenity_readback_invalid"
    assert not put.called


@pytest.mark.parametrize("amenity_id", ["02", 2.5, True, 0])
def test_an_amenity_body_never_alters_an_id(amenity_id: Any) -> None:
    with pytest.raises(ValueError, match="positive integers"):
        amenity_payload([amenity_id])


# --- photos ----------------------------------------------------------------


@pytest.mark.parametrize("plan_ids", [(501, BEYOND_DOUBLE), ("501", str(BEYOND_DOUBLE))])
def test_captions_match_photos_whose_ids_are_text(
    respx_mock: respx.MockRouter, tmp_path: Path, plan_ids: tuple[object, object]
) -> None:
    mock_access_tokens(respx_mock)
    live = [photo(501, 1, "Pool at dusk"), photo(BEYOND_DOUBLE, 2, "Kitchen")]
    stored = [photo(501, 1, "Pool at sunset"), photo(BEYOND_DOUBLE, 2, "Kitchen")]
    mock_endpoint(
        respx_mock,
        "GET",
        "/listings/1001",
        steps=[
            ok(as_text(villa(listingImages=live))),
            ok(as_text(villa(listingImages=stored))),
        ],
    )
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": "1001"})])
    plan = plan_file(
        tmp_path,
        [
            {"id": plan_ids[0], "caption": "Pool at sunset"},
            {"id": plan_ids[1], "caption": "Kitchen"},
        ],
    )

    result = runner.invoke(app, ["captions", "1001", plan, "--apply"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert [row["id"] for row in sent_body(put)["listingImages"]] == [501, BEYOND_DOUBLE]
    assert readback(result.stdout) == {"photo 1": "stored", "photo 2": "stored"}


@pytest.mark.parametrize("plan_id", ["0501", 501.7, float(NEIGHBOUR), True, None])
def test_a_plan_id_that_would_have_to_be_altered_is_refused(tmp_path: Path, plan_id: Any) -> None:
    plan = plan_file(tmp_path, [{"id": plan_id, "caption": "Pool"}])

    result = runner.invoke(app, ["captions", "1001", plan, "--apply"], env=cli_env())

    assert result.exit_code == 2, result.output
    assert "Every caption plan row needs id and caption" in toon(result.stdout)["error"]


def test_a_photo_id_that_cannot_be_read_stops_the_write(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    mock_access_tokens(respx_mock)
    live = [photo(501, 1, "Pool"), photo(502, 2, "Kitchen") | {"id": "0502"}]
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(villa(listingImages=live))])
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])
    plan = plan_file(tmp_path, [{"id": 501, "caption": "Pool at sunset"}])

    result = runner.invoke(
        app, ["captions", "1001", plan, "--apply", "--allow-protected"], env=cli_env()
    )

    assert result.exit_code == 1, result.output
    assert toon(result.stdout)["code"] == "protocol"
    assert not put.called


def test_a_photo_id_that_cannot_be_read_back_leaves_the_write_unverified(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    mock_access_tokens(respx_mock)
    live = [photo(501, 1, "Pool")]
    after = [photo(501, 1, "Pool at sunset") | {"id": "0501"}]
    mock_endpoint(
        respx_mock,
        "GET",
        "/listings/1001",
        steps=[ok(villa(listingImages=live)), ok(villa(listingImages=after))],
    )
    mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])
    plan = plan_file(tmp_path, [{"id": 501, "caption": "Pool at sunset"}])

    result = runner.invoke(app, ["captions", "1001", plan, "--apply"], env=cli_env())

    assert result.exit_code == 1, result.output
    assert toon(result.stdout)["code"] == "sent_unverified"


# --- create and backfill ----------------------------------------------------


def test_a_create_answered_in_text_ids_is_verified(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    for endpoint, rows in (
        ("/amenities", amenity_catalog()),
        ("/bedTypes", bed_type_catalog()),
        ("/propertyTypes", property_type_catalog()),
        ("/customFields", custom_field_catalog()),
    ):
        mock_endpoint(respx_mock, "GET", endpoint, steps=[ok(as_text(rows))])
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok(as_text(villas()), count=5)])
    post = mock_endpoint(respx_mock, "POST", "/listings", steps=[ok({"id": str(BEYOND_DOUBLE)})])

    def stored(_: httpx.Request) -> httpx.Response:
        return ok(as_text(sent_body(post) | {"id": BEYOND_DOUBLE}))

    respx_mock.get(f"{BASE_URL}/listings/{BEYOND_DOUBLE}").mock(side_effect=stored)

    result = runner.invoke(
        app, ["create", str(DRAFT_PATH), "--apply", "--allow-protected"], env=configured_env()
    )

    assert result.exit_code == 0, result.output
    assert toon(result.stdout)["created"] == BEYOND_DOUBLE
    assert set(readback(result.stdout).values()) == {"stored"}
    # What is sent keeps the numeric form, whichever form the catalogs answered in.
    sent = sent_body(post)
    assert sent["propertyTypeId"] == 42
    assert [row["bedTypeId"] for row in sent["listingBedTypes"]] == [1101, 1101, 1103]
    assert [row["amenityId"] for row in sent["listingAmenities"]] == [1, 3, 2, 4]


@pytest.mark.parametrize("listing_id", ["01006", "0", "-1006", "1006.0", " 1006", "", "٣"])
async def test_a_create_without_a_readable_text_id_is_still_refused(
    respx_mock: respx.MockRouter, listing_id: str
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "POST", "/listings", steps=[ok({"id": listing_id})])

    with pytest.raises(HostawayCreateError) as caught:
        await session().create_listing({"name": "Villa Nira"})

    assert caught.value.code == "create_no_positive_id"


def test_a_backfill_sees_a_settled_listing_through_text_ids(respx_mock: respx.MockRouter) -> None:
    """The same policy under another JSON type is not a change to send."""
    mock_access_tokens(respx_mock)
    settled = as_text(villa() | dict(load_config(FULL_CONFIG).house_defaults))
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(settled)])
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])

    result = runner.invoke(app, ["backfill", "1001", "--apply"], env=configured_env())

    assert result.exit_code == 0, result.output
    assert diff(result.stdout) == {}
    assert not put.called


def test_set_verifies_an_id_field_stored_as_text(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(
        respx_mock,
        "GET",
        "/listings/1001",
        steps=[ok(villa(propertyTypeId="41")), ok(villa(propertyTypeId=str(BEYOND_DOUBLE)))],
    )
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])

    result = runner.invoke(
        app,
        ["set", "1001", "--field", f"propertyTypeId={BEYOND_DOUBLE}", "--apply"],
        env=cli_env(),
    )

    assert result.exit_code == 0, result.output
    assert sent_bodies(put) == [{"propertyTypeId": BEYOND_DOUBLE}]
    assert readback(result.stdout) == {"propertyTypeId": "stored"}


# --- the comparison itself --------------------------------------------------


def change(field: str, after: object) -> Change:
    return Change(field=field, before=None, after=after)


@pytest.mark.parametrize(
    ("field", "sent", "observed"),
    [
        ("propertyTypeId", 42, "42"),
        ("propertyTypeId", "42", 42),
        ("propertyTypeId", BEYOND_DOUBLE, str(BEYOND_DOUBLE)),
        ("customFieldValues", [{"customFieldId": 7}], [{"customFieldId": "7"}]),
    ],
)
def test_an_id_stored_under_the_other_type_is_not_dropped(
    field: str, sent: object, observed: object
) -> None:
    assert dropped([(change(field, sent), observed)]) == []


@pytest.mark.parametrize(
    ("field", "sent", "observed"),
    [
        ("propertyTypeId", 42, "43"),
        ("propertyTypeId", 42, "042"),
        ("propertyTypeId", 42, None),
        ("propertyTypeId", BEYOND_DOUBLE, NEIGHBOUR),
        ("propertyTypeId", BEYOND_DOUBLE, str(NEIGHBOUR)),
        ("customFieldValues", [{"value": 5}], [{"value": "5"}]),
        # Only an ID may change type: a price that comes back as text is still news.
        ("price", 410, "410"),
    ],
)
def test_a_different_value_is_still_dropped(field: str, sent: object, observed: object) -> None:
    assert dropped([(change(field, sent), observed)]) == [field]


# --- reservations -----------------------------------------------------------


def test_created_reservations_page_past_a_text_cursor(respx_mock: respx.MockRouter) -> None:
    """Refused as a cursor, a text ID would end the listing at its first page."""
    mock_access_tokens(respx_mock)
    pages = [[reservation(5001)], [reservation(BEYOND_DOUBLE)], []]
    route = mock_endpoint(
        respx_mock, "GET", "/reservations", steps=[ok(as_text(page)) for page in pages]
    )

    result = runner.invoke(
        app, ["reservations-created", "--since", "2026-07-01", "--json"], env=cli_env()
    )

    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["pagination"] == "end"
    # Printed as Hostaway sent it: hsctl does not retype a value it only shows.
    assert [row["id"] for row in doc["reservations"]] == ["5001", str(BEYOND_DOUBLE)]
    assert [call.request.url.params.get("afterId") for call in route.calls] == [
        None,
        "5001",
        str(BEYOND_DOUBLE),
    ]


def test_a_cursor_repeated_under_the_other_type_still_stops(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    pages = [ok([reservation()]), ok([as_text(reservation())])]
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=pages)

    result = runner.invoke(
        app, ["reservations-created", "--since", "2026-07-01", "--json"], env=cli_env()
    )

    assert json.loads(result.stdout)["pagination"] == "repeated_cursor"
    assert len(route.calls) == 2


@pytest.mark.parametrize("named", [str(BEYOND_DOUBLE), "0042"])
@pytest.mark.parametrize("text", [False, True], ids=["numeric", "text"])
def test_a_reservation_is_found_by_either_id_form(
    respx_mock: respx.MockRouter, named: str, text: bool
) -> None:
    """A channel's own ID may open with a zero, and is matched and printed whole."""
    mock_access_tokens(respx_mock)
    booking = reservation(BEYOND_DOUBLE, channelReservationId="0042")
    decoy = reservation(NEIGHBOUR, channelReservationId="42")
    page = [decoy, booking]
    mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok(as_text(page) if text else page)])

    result = runner.invoke(
        app,
        [
            "reservation-lookup",
            "--departure-start",
            "2026-07-01",
            "--departure-end",
            "2026-07-31",
            "--reservation-id",
            named,
            "--json",
        ],
        env=cli_env(),
    )

    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert [(str(row["id"]), row["channelReservationId"]) for row in rows] == [
        (str(BEYOND_DOUBLE), "0042")
    ]


# --- session reads ----------------------------------------------------------


async def test_a_listing_page_with_text_ids_proves_the_scan(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    rows = as_text([villa(1001), villa(BEYOND_DOUBLE)])
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok(rows, count=2)])

    page = await session().list_listings_page(limit=2, offset=0)

    assert page.listing_ids == (1001, BEYOND_DOUBLE)
    assert list(page.result) == rows


async def test_a_catalog_hands_back_the_same_ids_whichever_form_arrived(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    rows = [*amenity_catalog(), {"id": BEYOND_DOUBLE, "name": "Sauna"}]
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(as_text(rows))])

    assert await session().get_amenities() == rows


async def test_an_export_of_a_text_listing_id_is_sent_and_logged(
    respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    mock_access_tokens(respx_mock)
    route = mock_endpoint(
        respx_mock, "POST", "/listings/1001/export/airbnb", steps=[httpx.Response(200)]
    )

    with caplog.at_level("INFO", logger="hostaway_cli.export"):
        assert await export_listing_to_airbnb(session(), "1001")  # type: ignore[arg-type]

    assert route.called
    assert [record.getMessage() for record in caplog.records] == [
        "Triggered Airbnb export for listing 1001"
    ]


@pytest.mark.parametrize("token", ["02", "²"])
def test_a_typed_id_is_not_altered_to_find_a_catalog_row(
    respx_mock: respx.MockRouter, token: str
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(amenity_catalog())])

    result = runner.invoke(app, ["amenities-set", "1001", "--add", token], env=cli_env())

    assert result.exit_code == 2, result.output
    assert "Unknown amenity" in toon(result.stdout)["error"]
