"""What hsctl does with a date, a number or an answer it cannot trust (seam 1).

An answer hsctl cannot read is not an answer of nothing, a total has to say what is in
it, and a value typed wrong is refused before anything is sent.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import yaml
from typer.testing import CliRunner

from hostaway_cli.cli import app
from hostaway_mocks import (
    calendar_day,
    cli_env,
    diff,
    hints,
    mock_access_tokens,
    mock_catalogs,
    mock_endpoint,
    ok,
    readback,
    reservation,
    sent_body,
    toon,
    villa,
    villas,
)

runner = CliRunner()

FIXTURES = Path(__file__).parent / "fixtures"
WINDOW = ["--departure-start", "2027-01-01", "--departure-end", "2027-01-31"]
LOOKUP = ["reservation-lookup", *WINDOW]

READS = {
    "listings": (["listings"], "/listings"),
    "reservation-lookup": (LOOKUP, "/reservations"),
    "calendar": (
        ["calendar", "1001", "--start", "2027-02-01", "--end", "2027-02-03"],
        "/listings/1001/calendar",
    ),
}

# --- an answer that cannot be read is not nothing ----------------------------


@pytest.mark.parametrize("command", READS)
@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"result": None}, id="null"),
        pytest.param({"result": "maintenance"}, id="text"),
        pytest.param({"result": {"rows": []}}, id="object"),
        pytest.param({}, id="no result"),
        pytest.param({"result": [None]}, id="a row that is not an object"),
        pytest.param({"status": "fail", "message": "Try again later"}, id="a failure sent as 200"),
    ],
)
def test_an_answer_that_is_not_a_list_of_rows_is_refused_not_counted_as_zero(
    respx_mock: respx.MockRouter, command: str, answer: dict[str, Any]
) -> None:
    args, endpoint = READS[command]
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", endpoint, steps=[httpx.Response(200, json=answer)])

    result = runner.invoke(app, args, env=cli_env())

    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert toon(result.stdout)["code"] == "protocol"
    assert not {"listings", "reservations", "days"} & set(toon(result.stdout))
    assert "hsctl create" not in result.stdout


@pytest.mark.parametrize("command", READS)
def test_an_empty_list_is_still_an_answer_of_nothing(
    respx_mock: respx.MockRouter, command: str
) -> None:
    args, endpoint = READS[command]
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", endpoint, steps=[ok([], count=0)])

    result = runner.invoke(app, args, env=cli_env())

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("answer", [None, [], "maintenance", {}])
def test_a_listing_that_cannot_be_read_is_not_shown_as_a_blank_one(
    respx_mock: respx.MockRouter, answer: Any
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(answer)])

    result = runner.invoke(app, ["get", "1001"], env=cli_env())

    assert result.exit_code == 1, result.output
    assert toon(result.stdout)["code"] == "protocol"


@pytest.mark.parametrize(
    "answer",
    [None, "none", {}, [None], [{"id": 9001}], [{"amenityId": 1}, {"id": 9002, "amenityId": "02"}]],
)
def test_an_amenity_set_that_cannot_be_read_is_not_zero_amenities(
    respx_mock: respx.MockRouter, answer: Any
) -> None:
    mock_access_tokens(respx_mock)
    mock_catalogs(respx_mock)
    mock_endpoint(
        respx_mock, "GET", "/listings/1001", steps=[ok(villa(1001, listingAmenities=answer))]
    )

    result = runner.invoke(app, ["listing-amenities", "1001"], env=cli_env())

    assert result.exit_code == 1, result.output
    assert toon(result.stdout)["code"] == "protocol"


# --- a date goes out as YYYY-MM-DD or not at all -----------------------------


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("20270201", "2027-02-03"),
        ("2027-02-01", "2027-W05-3"),
        ("2027W051", "2027W053"),
        ("2027-02-01", "\u0662\u0660\u0662\u0667-02-03"),
        ("2027-02-01", "2027-02-30"),
        ("2027-02-01\n", "2027-02-03"),
        (" 2027-02-01", "2027-02-03"),
    ],
)
@pytest.mark.parametrize("command", ["calendar", "calendar-set", "reservation-lookup"])
def test_a_date_in_any_other_form_is_refused_with_nothing_sent(
    respx_mock: respx.MockRouter, command: str, start: str, end: str
) -> None:
    tokens = mock_access_tokens(respx_mock)
    args = {
        "calendar": ["calendar", "1001", "--start", start, "--end", end],
        "calendar-set": [
            *("calendar-set", "1001", "--start", start, "--end", end),
            *("--min-stay", "3", "--apply"),
        ],
        "reservation-lookup": [
            *("reservation-lookup", "--departure-start", start, "--departure-end", end),
        ],
    }[command]

    result = runner.invoke(app, args, env=cli_env())

    assert result.exit_code == 2, result.output
    assert "YYYY-MM-DD" in toon(result.stdout)["error"]
    assert not tokens.called


# --- a number that is not one is refused before the diff ----------------------


@pytest.mark.parametrize(
    "typed",
    [
        ["--bathrooms", "NaN"],
        ["--bathrooms", "inf"],
        ["--lat", "nan"],
        ["--lng", "-inf"],
        ["--field", "price=NaN"],
        ["--field", "price=Infinity"],
        ["--field", "price=-Infinity"],
        ["--field", "price=1e999"],
    ],
    ids=" ".join,
)
@pytest.mark.parametrize("apply", [[], ["--apply", "--allow-protected"]], ids=["dry", "apply"])
def test_set_refuses_a_number_that_cannot_be_sent(
    respx_mock: respx.MockRouter, typed: list[str], apply: list[str]
) -> None:
    tokens = mock_access_tokens(respx_mock)

    result = runner.invoke(app, ["set", "1001", *typed, *apply], env=cli_env())

    assert result.exit_code == 2, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert typed[-1].partition("=")[0] in toon(result.stdout)["error"] or typed[0] in result.stdout
    assert not diff(result.stdout)
    assert not tokens.called


@pytest.mark.parametrize("command", ["create", "backfill"])
@pytest.mark.parametrize("number", [float("nan"), float("inf")])
def test_a_draft_number_that_cannot_be_sent_is_refused(
    respx_mock: respx.MockRouter, tmp_path: Path, command: str, number: float
) -> None:
    """YAML writes these as ``.nan`` and ``.inf``, and JSON has no way to carry either."""
    mock_access_tokens(respx_mock)
    mock_catalogs(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok(villas(), count=5)])
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(villa(1001))])
    post = mock_endpoint(respx_mock, "POST", "/listings", steps=[ok({"id": 1006})])
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])
    draft = yaml.safe_load((FIXTURES / "villa-nira-draft.yaml").read_text(encoding="utf-8"))
    draft["square_meters"] = draft["bathroom_count"] = number
    path = tmp_path / "draft.yaml"
    path.write_text(yaml.safe_dump(draft), encoding="utf-8")
    target = [str(path)] if command == "create" else ["1001", str(path)]

    result = runner.invoke(
        app,
        [command, *target, "--apply", "--allow-protected"],
        env=cli_env(
            HSCTL_CONFIG=str(FIXTURES / "full-config.yaml"), HSCTL_WIFI_PASSWORD="invented-pass"
        ),
    )

    assert result.exit_code == 2, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "cannot be sent" in toon(result.stdout)["error"]
    assert not post.called
    assert not put.called


@pytest.mark.parametrize("command", ["create", "backfill"])
def test_an_infinite_bed_count_is_refused_rather_than_raised(
    respx_mock: respx.MockRouter, tmp_path: Path, command: str
) -> None:
    mock_access_tokens(respx_mock)
    mock_catalogs(respx_mock)
    draft = yaml.safe_load((FIXTURES / "villa-nira-draft.yaml").read_text(encoding="utf-8"))
    draft["bed_config"][0]["quantity"] = float("inf")
    path = tmp_path / "draft.yaml"
    path.write_text(yaml.safe_dump(draft), encoding="utf-8")
    target = [str(path)] if command == "create" else ["1001", str(path)]

    result = runner.invoke(
        app, [command, *target], env=cli_env(HSCTL_CONFIG=str(FIXTURES / "full-config.yaml"))
    )

    assert result.exit_code == 2, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert str(path) in toon(result.stdout)["error"].replace("\n", "")


# --- text that looks like a number --------------------------------------------


def set_field(
    router: respx.MockRouter, assignment: str, *, before: Any, after: Any
) -> tuple[Any, Any]:
    """Apply one ``--field``; the value sent, and the run."""
    key = assignment.partition("=")[0]
    mock_access_tokens(router)
    mock_endpoint(
        router,
        "GET",
        "/listings/1001",
        steps=[ok(villa(1001) | {key: before}), ok(villa(1001) | {key: after})],
    )
    put = mock_endpoint(router, "PUT", "/listings/1001", steps=[ok({"id": 1001})])
    result = runner.invoke(
        app,
        ["set", "1001", "--field", assignment, "--apply", "--allow-protected"],
        env=cli_env(),
    )
    return sent_body(put)[key], result


@pytest.mark.parametrize("before", ["Villa Saka", "", "1000", None])
def test_a_text_field_given_a_number_reads_back_as_stored(
    respx_mock: respx.MockRouter, before: str | None
) -> None:
    """A villa may be called 1001, and Hostaway hands the name back as text."""
    _, result = set_field(respx_mock, "externalListingName=1001", before=before, after="1001")

    assert result.exit_code == 0, result.output
    assert readback(result.stdout) == {"externalListingName": "stored"}


@pytest.mark.parametrize(("before", "after"), [("Unset", 0.9), ("", 0.9), (None, "0.9")])
def test_a_decimal_is_stored_whichever_type_it_comes_back_in(
    respx_mock: respx.MockRouter, before: str | None, after: float | str
) -> None:
    _, result = set_field(respx_mock, "weeklyDiscount=0.9", before=before, after=after)

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("assignment", "after"), [("weeklyDiscount=0.90", "0.9"), ("instantBookable=true", "1")]
)
def test_the_value_that_was_sent_is_stored_however_it_was_typed(
    respx_mock: respx.MockRouter, assignment: str, after: str
) -> None:
    _, result = set_field(respx_mock, assignment, before=None, after=after)

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("typed", "field", "after", "verdict"),
    [
        (["--max-guests", "8"], "personCapacity", "8", "stored"),
        (["--max-guests", "8"], "personCapacity", "6", "dropped"),
        (["--bathrooms", "2"], "bathroomsNumber", "2", "stored"),
        (["--bathrooms", "2.5"], "bathroomsNumber", "2", "dropped"),
        (["--lat", "-8"], "lat", "-8", "stored"),
        (["--description", ""], "description", None, "stored"),
        (["--description", "Pool villa"], "description", None, "dropped"),
        (["--bedrooms", "4"], "bedroomsNumber", None, "dropped"),
    ],
)
def test_a_named_option_is_judged_by_its_value_and_not_its_type(
    respx_mock: respx.MockRouter, typed: list[str], field: str, after: Any, verdict: str
) -> None:
    mock_access_tokens(respx_mock)
    steps = [ok(villa(1001) | {field: "as it was"}), ok(villa(1001) | {field: after})]
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=steps)
    mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])

    result = runner.invoke(app, ["set", "1001", *typed, "--apply"], env=cli_env())

    assert list(readback(result.stdout).values()) == [verdict]
    assert result.exit_code == (0 if verdict == "stored" else 1), result.output


def test_money_that_comes_back_as_text_is_still_reported(respx_mock: respx.MockRouter) -> None:
    _, result = set_field(respx_mock, "price=575", before=275, after="575")

    assert result.exit_code == 1, result.output
    assert readback(result.stdout) == {"price": "dropped"}


@pytest.mark.parametrize(("after", "verdict"), [(80999, "stored"), (8099, "dropped")])
def test_a_postal_code_that_comes_back_as_a_number_is_judged_by_its_digits(
    respx_mock: respx.MockRouter, after: int, verdict: str
) -> None:
    mock_access_tokens(respx_mock)
    steps = [ok(villa(1001, zipcode="")), ok(villa(1001, zipcode=after))]
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=steps)
    mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])

    result = runner.invoke(app, ["set", "1001", "--zip", "80999", "--apply"], env=cli_env())

    assert readback(result.stdout) == {"zip_code": verdict}


@pytest.mark.parametrize("typed", ["1001", "1.10", "1e3", "true"])
def test_a_field_the_listing_holds_as_text_is_sent_as_it_was_typed(
    respx_mock: respx.MockRouter, typed: str
) -> None:
    sent, result = set_field(
        respx_mock, f"externalListingName={typed}", before="Villa Saka", after=typed
    )

    assert sent == typed
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("assignment", "before", "sent"),
    [
        ("propertyTypeId=42", "41", 42),
        ("price=575", "275", 575),
        ("price=575", "", 575),
        ("guestsIncluded=6", "", 6),
        ("instantBookable=true", 0, 1),
        ("personCapacity=8", None, 8),
    ],
)
def test_a_number_field_is_still_sent_as_a_number(
    respx_mock: respx.MockRouter, assignment: str, before: Any, sent: int
) -> None:
    value, result = set_field(respx_mock, assignment, before=before, after=sent)

    assert value == sent
    assert type(value) is int
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("after", ["1002", "01001", "1001.0", 1002, None, True])
def test_a_text_field_that_reads_back_as_something_else_is_still_dropped(
    respx_mock: respx.MockRouter, after: Any
) -> None:
    _, result = set_field(respx_mock, "externalListingName=1001", before=None, after=after)

    assert result.exit_code == 1, result.output
    assert readback(result.stdout) == {"externalListingName": "dropped"}


# --- a total says what is in it -----------------------------------------------


def look_up(router: respx.MockRouter, bookings: list[dict[str, Any]], *args: str) -> Any:
    mock_access_tokens(router)
    mock_endpoint(router, "GET", "/reservations", steps=[ok(bookings)])
    result = runner.invoke(app, [*LOOKUP, *args], env=cli_env())
    assert result.exit_code == 0, result.output
    return result


def test_a_booking_returned_twice_counts_once_and_a_cancelled_one_is_on_its_own_line(
    respx_mock: respx.MockRouter,
) -> None:
    live = reservation(5001, totalPrice=100.0)
    cancelled = reservation(5002, totalPrice=900.0, status="cancelled")

    result = look_up(respx_mock, [live, cancelled, live])

    found = toon(result.stdout)
    assert found["count"] == 2
    assert [row["id"] for row in found["reservations"]] == [5001, 5002]
    assert found["totals"] == [
        {
            "currency": "AUD",
            "stays": "not cancelled",
            "reservations": 1,
            "priced": 1,
            "totalPrice": 100,
        },
        {
            "currency": "AUD",
            "stays": "cancelled",
            "reservations": 1,
            "priced": 1,
            "totalPrice": 900,
        },
    ]
    notices = " ".join(hints(result.stdout, "notices"))
    assert "Cancelled reservations have their own totals line" in notices
    assert "1 repeated row" in notices


def test_a_repeat_with_its_id_as_text_is_the_same_booking_and_the_later_copy_wins(
    respx_mock: respx.MockRouter,
) -> None:
    """A stay cancelled between two pages comes back a second time, with its new status."""
    first = reservation(5001, totalPrice=100.0)
    later = reservation(5001, totalPrice=100.0, status="cancelled") | {"id": "5001"}

    found = toon(look_up(respx_mock, [first, later]).stdout)

    assert found["count"] == 1
    assert [row["stays"] for row in found["totals"]] == ["cancelled"]


def test_one_booking_named_by_two_of_its_ids_is_counted_once(respx_mock: respx.MockRouter) -> None:
    result = look_up(
        respx_mock,
        [reservation(5001, totalPrice=100.0)],
        *("--reservation-id", "5001", "--reservation-id", "CH-5001"),
    )

    assert toon(result.stdout)["count"] == 1
    assert toon(result.stdout)["totals"][0]["totalPrice"] == 100


def test_json_carries_a_repeated_booking_once(respx_mock: respx.MockRouter) -> None:
    result = look_up(respx_mock, [reservation(5001), reservation(5001)], "--json")

    assert [row["id"] for row in json.loads(result.stdout)] == [5001]


def test_two_bookings_with_no_readable_id_are_not_taken_for_one(
    respx_mock: respx.MockRouter,
) -> None:
    result = look_up(respx_mock, [reservation(5001) | {"id": None}] * 2)

    assert toon(result.stdout)["count"] == 2


def test_a_calendar_with_days_reads_as_before(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    args, endpoint = READS["calendar"]
    mock_endpoint(respx_mock, "GET", endpoint, steps=[ok([calendar_day("2027-02-01")])])

    result = runner.invoke(app, args, env=cli_env())

    assert toon(result.stdout)["summary"] == "1 day, 1 available, 0 blocked"
