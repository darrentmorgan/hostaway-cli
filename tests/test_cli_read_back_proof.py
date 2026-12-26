"""``applied`` is only ever said with proof, for every command that writes (seam 1).

A read-back proves a write by showing the value that was sent, on the thing it was sent
to. These tests take each write command through the awkward read-backs Hostaway or a
proxy in front of it can give: nothing, only part of it, the wrong JSON type, and an
error. None of them shows the change, so none may end in ``outcome: applied``, and the
write is reported as sent and not verified rather than as something Hostaway threw away.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from typer.testing import CliRunner, Result

from hostaway_cli.cli import app
from hostaway_mocks import (
    FIRST_TOKEN,
    amenity_catalog,
    calendar_day,
    cli_env,
    hints,
    mock_access_tokens,
    mock_catalogs,
    mock_endpoint,
    mock_handler,
    ok,
    photo,
    readback,
    sent_body,
    token_response,
    toon,
    villa,
    villas,
)

runner = CliRunner()

FIXTURES = Path(__file__).parent / "fixtures"
CONFIG = str(FIXTURES / "full-config.yaml")
DRAFT = str(FIXTURES / "villa-nira-draft.yaml")
NEW_LISTING_ID = 1006

LISTING = "/listings/1001"
CAPTIONS = ("caption", "airbnbCaption", "vrboCaption", "bookingEngineCaption")
CALENDAR = "/listings/1001/calendar"
RANGE = ["--start", "2027-02-01", "--end", "2027-02-03"]
DAYS = ["2027-02-01", "2027-02-02", "2027-02-03"]
BLOCK = ["calendar-set", "1001", *RANGE, "--blocked", "--apply", "--allow-protected"]


def assert_sent_not_verified(result: Result) -> None:
    """The write is said to have gone, and not to have landed or been thrown away."""
    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    stopped = toon(result.stdout)
    assert stopped["code"] == "sent_unverified"
    assert stopped["error"].startswith("Sent, not verified: ")
    assert "outcome" not in stopped
    assert "dropped" not in readback(result.stdout).values()
    assert hints(result.stdout), "nothing says how to look before sending it again"


def block_the_range(router: respx.MockRouter, read_back: httpx.Response) -> Result:
    """Block three days, with ``read_back`` as the calendar's answer after the write."""
    mock_access_tokens(router)
    before = ok([calendar_day(day) for day in DAYS])
    mock_endpoint(router, "GET", CALENDAR, steps=[before, read_back])
    put = mock_endpoint(router, "PUT", CALENDAR, steps=[ok({})])
    result = runner.invoke(app, BLOCK, env=cli_env())
    assert put.call_count == 1
    return result


# --- calendar-set: every day asked for has to be shown -----------------------


def test_a_calendar_read_back_with_no_days_proves_nothing(respx_mock: respx.MockRouter) -> None:
    result = block_the_range(respx_mock, ok([]))

    assert_sent_not_verified(result)
    assert readback(result.stdout) == {"availability": "unverified"}
    assert "shows 0 of the 3 days" in toon(result.stdout)["error"]
    assert "hsctl calendar 1001 --start 2027-02-01 --end 2027-02-03" in hints(result.stdout)[0]


def test_a_calendar_read_back_of_part_of_the_range_is_not_proof_of_the_rest(
    respx_mock: respx.MockRouter,
) -> None:
    result = block_the_range(respx_mock, ok([calendar_day(DAYS[0], is_available=0)]))

    assert_sent_not_verified(result)
    assert "shows 1 of the 3 days" in toon(result.stdout)["error"]


def test_days_outside_the_range_do_not_stand_in_for_the_ones_asked_for(
    respx_mock: respx.MockRouter,
) -> None:
    """Three days came back, and only one of them is a day the write was about."""
    days = [DAYS[0], "2027-03-01", "2027-03-02"]
    result = block_the_range(respx_mock, ok([calendar_day(day, is_available=0) for day in days]))

    assert_sent_not_verified(result)
    assert "shows 1 of the 3 days" in toon(result.stdout)["error"]


def test_one_day_returned_three_times_is_one_day(respx_mock: respx.MockRouter) -> None:
    result = block_the_range(respx_mock, ok([calendar_day(DAYS[0], is_available=0)] * 3))

    assert_sent_not_verified(result)


def test_a_day_still_open_is_reported_dropped_even_when_another_day_is_missing(
    respx_mock: respx.MockRouter,
) -> None:
    """Proof that the write did not land outranks having no proof that it did."""
    days = [calendar_day(DAYS[0], is_available=0), calendar_day(DAYS[1], is_available=1)]
    result = block_the_range(respx_mock, ok(days))

    assert result.exit_code == 1, result.output
    assert readback(result.stdout) == {"availability": "dropped"}
    assert toon(result.stdout)["code"] == "dropped"


@pytest.mark.parametrize(
    "answered",
    [None, "0", "blocked", {}, []],
    ids=["null", "text zero", "a word", "object", "list"],
)
def test_an_availability_that_cannot_be_read_is_not_an_answer(
    respx_mock: respx.MockRouter, answered: Any
) -> None:
    """hsctl calendar calls these days unreadable, so a read-back may not judge them."""
    days = [calendar_day(day, isAvailable=answered) for day in DAYS]
    result = block_the_range(respx_mock, ok(days))

    assert_sent_not_verified(result)


def test_a_day_without_the_field_does_not_show_it(respx_mock: respx.MockRouter) -> None:
    result = block_the_range(respx_mock, ok([{"date": day} for day in DAYS]))

    assert_sent_not_verified(result)


def test_every_day_of_the_range_shown_as_sent_is_applied(respx_mock: respx.MockRouter) -> None:
    result = block_the_range(respx_mock, ok([calendar_day(day, is_available=0) for day in DAYS]))

    assert result.exit_code == 0, result.output
    assert readback(result.stdout) == {"availability": "stored"}
    assert toon(result.stdout)["outcome"] == "applied"


def test_a_cleared_note_that_comes_back_null_is_stored(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(
        respx_mock,
        "GET",
        CALENDAR,
        steps=[
            ok([calendar_day(day, note="Owner stay") for day in DAYS]),
            ok([calendar_day(day) | {"note": None} for day in DAYS]),
        ],
    )
    mock_endpoint(respx_mock, "PUT", CALENDAR, steps=[ok({})])

    result = runner.invoke(
        app, ["calendar-set", "1001", *RANGE, "--note", "", "--apply"], env=cli_env()
    )

    assert result.exit_code == 0, result.output
    assert readback(result.stdout) == {"note": "stored"}


# --- every write command, through the same awkward read-backs ----------------

WRITES = ("set", "backfill", "captions", "amenities-set", "calendar-set", "create")

# What each command's read-back is missing when only part of it comes back: the listing
# without the fields the write was about, the photo set without the photo, one day of three.
SHORT: dict[str, Any] = {
    "set": {"id": 1001},
    "backfill": {"id": 1001},
    "captions": villa(listingImages=[photo(502, 2, "Kitchen")]),
    "amenities-set": {"id": 1001, "name": "Villa Saka"},
    "calendar-set": [calendar_day(DAYS[0], is_available=0)],
    "create": {"id": NEW_LISTING_ID},
}


def awkward(answer: str) -> Callable[[str], httpx.Response]:
    """One awkward read-back, given the command it answers."""
    answers: dict[str, Callable[[str], httpx.Response]] = {
        "empty": lambda command: ok([] if command == "calendar-set" else {}),
        "short": lambda command: ok(SHORT[command]),
        "text": lambda _: ok("maintenance"),
        "null": lambda _: ok(None),
        "no result": lambda _: httpx.Response(200, json={"status": "success"}),
        "the other shape": lambda command: ok({"0": {}} if command == "calendar-set" else [{}]),
        "a list of nulls": lambda _: ok([None, None, None]),
        "an error": lambda _: httpx.Response(403, json={"status": "fail"}),
        "not JSON": lambda _: httpx.Response(200, text="<html>Bad gateway</html>"),
    }
    return answers[answer]


def arrange(
    router: respx.MockRouter, command: str, after: httpx.Response, tmp_path: Path
) -> tuple[list[str], respx.Route]:
    """Mock one write whose read-back is ``after``; the arguments to run, and its write."""
    mock_access_tokens(router)
    if command == "create":
        mock_catalogs(router)
        mock_endpoint(router, "GET", "/listings", steps=[ok(villas(), count=5)])
        mock_endpoint(router, "GET", f"/listings/{NEW_LISTING_ID}", steps=[after])
        sent = mock_endpoint(router, "POST", "/listings", steps=[ok({"id": NEW_LISTING_ID})])
        return ["create", DRAFT, "--apply", "--allow-protected"], sent
    if command == "calendar-set":
        before = ok([calendar_day(day) for day in DAYS])
        mock_endpoint(router, "GET", CALENDAR, steps=[before, after])
        return BLOCK, mock_endpoint(router, "PUT", CALENDAR, steps=[ok({})])
    images = [photo(501, 1, "Pool"), photo(502, 2, "Kitchen")]
    carried = villa(1001, language="fr", contactName="", listingImages=images)
    mock_endpoint(router, "GET", LISTING, steps=[ok(carried), after])
    sent = mock_endpoint(router, "PUT", LISTING, steps=[ok({"id": 1001})])
    if command == "set":
        return ["set", "1001", "--name", "Villa Saka Retreat", "--apply"], sent
    if command == "amenities-set":
        mock_endpoint(router, "GET", "/amenities", steps=[ok(amenity_catalog())])
        return ["amenities-set", "1001", "--add", "4", "--apply"], sent
    if command == "captions":
        plan = tmp_path / "captions.json"
        plan.write_text(
            json.dumps([{"id": 501, "caption": "Pool at dusk"}, {"id": 502, "caption": "Kitchen"}]),
            encoding="utf-8",
        )
        return ["captions", "1001", str(plan), "--apply"], sent
    config = tmp_path / "config.yaml"
    config.write_text("house_defaults:\n  language: en\n", encoding="utf-8")
    return ["backfill", "1001", "--apply"], sent


@pytest.mark.parametrize("command", WRITES)
@pytest.mark.parametrize(
    "answer",
    [
        "empty",
        "short",
        "text",
        "null",
        "no result",
        "the other shape",
        "a list of nulls",
        "an error",
        "not JSON",
    ],
)
def test_no_write_is_called_applied_or_dropped_on_a_read_back_that_does_not_show_it(
    respx_mock: respx.MockRouter, tmp_path: Path, command: str, answer: str
) -> None:
    args, sent = arrange(respx_mock, command, awkward(answer)(command), tmp_path)
    config = str(tmp_path / "config.yaml") if command == "backfill" else CONFIG

    result = runner.invoke(app, args, env=cli_env(HSCTL_CONFIG=config))

    assert sent.call_count == 1, result.output
    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    stopped = toon(result.stdout)
    assert stopped["code"] == "sent_unverified", result.output
    assert stopped["error"].startswith("Sent, not verified: ")
    assert "outcome" not in stopped
    assert "dropped" not in readback(result.stdout).values()
    assert hints(result.stdout), "nothing says how to look before sending it again"


@pytest.mark.parametrize("command", ["set", "backfill"])
def test_a_short_listing_is_no_proof_that_a_field_it_never_carried_was_dropped(
    respx_mock: respx.MockRouter, tmp_path: Path, command: str
) -> None:
    """Filling a gap is the usual backfill, so the field was not there before the write."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", LISTING, steps=[ok(villa(1001)), ok({"id": 1001})])
    mock_endpoint(respx_mock, "PUT", LISTING, steps=[ok({"id": 1001})])
    config = tmp_path / "config.yaml"
    config.write_text("house_defaults:\n  language: en\n", encoding="utf-8")
    args = {
        "set": ["set", "1001", "--field", "language=en", "--apply"],
        "backfill": ["backfill", "1001", "--apply"],
    }[command]

    result = runner.invoke(app, args, env=cli_env(HSCTL_CONFIG=str(config)))

    assert_sent_not_verified(result)
    assert readback(result.stdout) == {"language": "unverified"}


def caption_read_back(
    router: respx.MockRouter, tmp_path: Path, row: dict[str, Any]
) -> tuple[Result, dict[str, str]]:
    """Caption one photo, with ``row`` as what the listing shows for it afterwards."""
    mock_access_tokens(router)
    live = villa(1001, listingImages=[photo(501, 1, "Pool")])
    after = villa(1001, listingImages=[row])
    mock_endpoint(router, "GET", LISTING, steps=[ok(live), ok(after)])
    mock_endpoint(router, "PUT", LISTING, steps=[ok({"id": 1001})])
    plan = tmp_path / "captions.json"
    plan.write_text('[{"id": 501, "caption": "Pool at dusk"}]', encoding="utf-8")
    result = runner.invoke(app, ["captions", "1001", str(plan), "--apply"], env=cli_env())
    return result, readback(result.stdout)


@pytest.mark.parametrize(
    "row",
    [
        {"id": 501},
        {"id": 501, "caption": "Pool at dusk"},
        photo(501, 1) | {key: {} for key in CAPTIONS},
        photo(501, 1, "Pool at dusk") | {"vrboCaption": []},
    ],
)
def test_a_photo_that_comes_back_without_its_captions_is_not_called_dropped(
    respx_mock: respx.MockRouter, tmp_path: Path, row: dict[str, Any]
) -> None:
    result, fields = caption_read_back(respx_mock, tmp_path, row)

    assert_sent_not_verified(result)
    assert fields == {"photo 1": "unverified"}


def test_a_photo_showing_its_old_caption_was_dropped_whatever_else_is_missing(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    result, fields = caption_read_back(respx_mock, tmp_path, {"id": 501, "caption": "Pool"})

    assert result.exit_code == 1, result.output
    assert fields == {"photo 1": "dropped"}


@pytest.mark.parametrize(
    ("beds", "verdict"),
    [
        (lambda sent: [{"id": 9100 + n} for n, _ in enumerate(sent)], "unverified"),
        (lambda sent: [None for _ in sent], "unverified"),
        (lambda sent: [{"id": 9100, "quantity": 7} for _ in sent], "dropped"),
        (lambda sent: [{"id": 9100, **row} for row in sent], "stored"),
        (lambda sent: [{"id": 9100, **row} for row in reversed(sent)], "stored"),
        (lambda sent: [{"id": 9100, **sent[0]} for _ in sent], "dropped"),
        (lambda sent: sent[1:], "dropped"),
        (lambda sent: [{"bedTypeId": row["bedTypeId"]} for row in reversed(sent)], "unverified"),
        (lambda sent: [{"id": 9100}], "unverified"),
        (lambda sent: [None], "unverified"),
        (lambda sent: [{"id": 9100}, {"quantity": 7}], "dropped"),
    ],
    ids=[
        "rows without their values",
        "null rows",
        "another value",
        "as sent",
        "in another order",
        "one row repeated",
        "a row short",
        "part of each row in another order",
        "one row without its values",
        "one null row",
        "a short set with another value",
    ],
)
def test_a_new_listing_is_judged_by_what_its_rows_show(
    respx_mock: respx.MockRouter,
    beds: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    verdict: str,
) -> None:
    mock_access_tokens(respx_mock)
    mock_catalogs(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok(villas(), count=5)])
    post = mock_endpoint(respx_mock, "POST", "/listings", steps=[ok({"id": NEW_LISTING_ID})])

    def stored(_: httpx.Request) -> httpx.Response:
        sent = sent_body(post)
        return ok(sent | {"listingBedTypes": beds(sent["listingBedTypes"])})

    mock_handler(respx_mock, "GET", f"/listings/{NEW_LISTING_ID}", stored)

    result = runner.invoke(
        app, ["create", DRAFT, "--apply", "--allow-protected"], env=cli_env(HSCTL_CONFIG=CONFIG)
    )

    assert result.exit_code == (0 if verdict == "stored" else 1), result.output
    assert readback(result.stdout)["listingBedTypes"] == verdict
    assert readback(result.stdout)["name"] == "stored"


# --- the answer to the write itself ------------------------------------------

UPDATES = tuple(command for command in WRITES if command != "create")


def answer_the_write(
    router: respx.MockRouter, command: str, answer: httpx.Response | Exception, tmp_path: Path
) -> tuple[Result, respx.Route]:
    """Run one update whose own request is answered with ``answer``; its read-back is short."""
    args, sent = arrange(router, command, awkward("short")(command), tmp_path)
    sent.mock(side_effect=[answer] * 3)
    env = cli_env(HSCTL_CONFIG=str(tmp_path / "config.yaml"))
    return runner.invoke(app, args, env=env), sent


@pytest.mark.parametrize("command", UPDATES)
@pytest.mark.parametrize("body", ["", "<html>OK</html>", "[]"], ids=["nothing", "HTML", "a list"])
def test_a_write_answered_in_an_unreadable_body_is_still_read_back(
    respx_mock: respx.MockRouter, tmp_path: Path, command: str, body: str
) -> None:
    """Hostaway said yes, in words nobody can read. The calendar knows what came of it."""
    result, sent = answer_the_write(respx_mock, command, httpx.Response(200, text=body), tmp_path)

    assert sent.call_count == 1
    assert_sent_not_verified(result)
    assert "Re-run the same command" not in result.stdout


def test_a_write_answered_in_an_unreadable_body_is_applied_once_the_days_show_it(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    steps = [ok([calendar_day(day, is_available=free) for day in DAYS]) for free in (1, 0)]
    mock_endpoint(respx_mock, "GET", CALENDAR, steps=steps)
    mock_endpoint(respx_mock, "PUT", CALENDAR, steps=[httpx.Response(200, text="")])

    result = runner.invoke(app, BLOCK, env=cli_env())

    assert result.exit_code == 0, result.output
    assert toon(result.stdout)["outcome"] == "applied"


@pytest.mark.parametrize("command", UPDATES)
@pytest.mark.parametrize(
    "answer", [httpx.ReadTimeout("too slow"), httpx.Response(503)], ids=["timeout", "503"]
)
def test_a_write_that_may_have_landed_is_not_handed_back_to_be_sent_again(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: str,
    answer: httpx.Response | Exception,
) -> None:
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda *_, **__: real_sleep(0))

    result, sent = answer_the_write(respx_mock, command, answer, tmp_path)

    assert sent.call_count == 3
    assert_sent_not_verified(result)
    assert "before re-running" in hints(result.stdout)[0]


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ([httpx.ReadTimeout("slow"), httpx.Response(503), httpx.Response(429)], "sent_unverified"),
        ([httpx.Response(503), httpx.Response(422, json={})], "sent_unverified"),
        ([httpx.ReadTimeout("slow"), httpx.Response(401)], "sent_unverified"),
        ([httpx.ReadTimeout("slow"), httpx.ConnectError("no route")], "sent_unverified"),
        ([httpx.ConnectError("no route")], "unreachable"),
        ([httpx.ConnectTimeout("no route")], "unreachable"),
        ([httpx.Response(429)], "rate_limited"),
        ([httpx.Response(429), httpx.Response(422, json={})], "rejected"),
        ([httpx.Response(401)], "auth"),
        ([httpx.Response(408)], "sent_unverified"),
    ],
)
def test_an_early_attempt_that_may_have_landed_is_not_forgotten(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    answers: list[httpx.Response | Exception],
    code: str,
) -> None:
    """Only the last answer comes back, and an earlier attempt may have blocked the days."""
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda *_, **__: real_sleep(0))
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", CALENDAR, steps=[ok([calendar_day(day) for day in DAYS])])
    mock_endpoint(respx_mock, "PUT", CALENDAR, steps=answers)

    result = runner.invoke(app, BLOCK, env=cli_env())

    assert result.exit_code == 1, result.output
    assert toon(result.stdout)["code"] == code


def test_a_token_answer_that_cannot_be_read_is_not_a_write_that_was_accepted(
    respx_mock: respx.MockRouter,
) -> None:
    """The write got a 401, and the new token never came: Hostaway accepted nothing."""
    mock_endpoint(
        respx_mock,
        "POST",
        "/accessTokens",
        steps=[token_response(FIRST_TOKEN), httpx.Response(200, json={})],
    )
    days = mock_endpoint(
        respx_mock, "GET", CALENDAR, steps=[ok([calendar_day(day) for day in DAYS])]
    )
    mock_endpoint(respx_mock, "PUT", CALENDAR, steps=[httpx.Response(401)])

    result = runner.invoke(app, BLOCK, env=cli_env())

    assert result.exit_code == 1, result.output
    assert toon(result.stdout)["code"] == "protocol"
    assert days.call_count == 1


def test_a_refused_write_whose_new_token_times_out_was_not_sent(
    respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda *_, **__: real_sleep(0))
    mock_endpoint(
        respx_mock,
        "POST",
        "/accessTokens",
        steps=[token_response(FIRST_TOKEN), httpx.ReadTimeout("slow")],
    )
    mock_endpoint(respx_mock, "GET", CALENDAR, steps=[ok([calendar_day(day) for day in DAYS])])
    mock_endpoint(respx_mock, "PUT", CALENDAR, steps=[httpx.Response(401)])

    result = runner.invoke(app, BLOCK, env=cli_env())

    assert toon(result.stdout)["code"] == "unreachable", result.output


@pytest.mark.parametrize("command", ["set", "backfill"])
def test_clearing_a_field_the_listing_does_not_have_is_not_applied(
    respx_mock: respx.MockRouter, tmp_path: Path, command: str
) -> None:
    """Nothing shows a misspelled key was cleared, and nothing shows what became of it."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", LISTING, steps=[ok(villa(1001))])
    mock_endpoint(respx_mock, "PUT", LISTING, steps=[ok({"id": 1001})])
    config = tmp_path / "config.yaml"
    config.write_text("house_defaults:\n  externalListngName: ''\n", encoding="utf-8")
    args = {
        "set": ["set", "1001", "--field", "externalListngName=", "--apply"],
        "backfill": ["backfill", "1001", "--apply"],
    }[command]

    result = runner.invoke(app, args, env=cli_env(HSCTL_CONFIG=str(config)))

    assert_sent_not_verified(result)
    assert readback(result.stdout) == {"externalListngName": "unverified"}
    # get --fields refuses a key the listing does not carry.
    assert "hsctl get 1001 --full" in hints(result.stdout)[0]


@pytest.mark.parametrize("command", ["set", "backfill"])
@pytest.mark.parametrize("shown", [{}, [], ["en"], {"value": "en"}])
def test_one_field_in_a_shape_it_cannot_have_is_not_called_dropped(
    respx_mock: respx.MockRouter, tmp_path: Path, command: str, shown: Any
) -> None:
    field = {"set": "name", "backfill": "language"}[command]
    carried = {"id": 1001, "name": "Villa Saka", "language": "fr"}
    args, _ = arrange(
        respx_mock,
        command,
        ok(villa(1001, contactName="", listingImages=[]) | carried | {field: shown}),
        tmp_path,
    )

    result = runner.invoke(app, args, env=cli_env(HSCTL_CONFIG=str(tmp_path / "config.yaml")))

    assert_sent_not_verified(result)
    assert readback(result.stdout) == {field: "unverified"}


@pytest.mark.parametrize("shown", [None, "maintenance", {}])
def test_a_new_listing_whose_amenity_set_is_no_set_is_not_called_dropped(
    respx_mock: respx.MockRouter, shown: Any
) -> None:
    mock_access_tokens(respx_mock)
    mock_catalogs(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok(villas(), count=5)])
    post = mock_endpoint(respx_mock, "POST", "/listings", steps=[ok({"id": NEW_LISTING_ID})])
    mock_handler(
        respx_mock,
        "GET",
        f"/listings/{NEW_LISTING_ID}",
        lambda _: ok(sent_body(post) | {"listingAmenities": shown}),
    )

    result = runner.invoke(
        app, ["create", DRAFT, "--apply", "--allow-protected"], env=cli_env(HSCTL_CONFIG=CONFIG)
    )

    assert_sent_not_verified(result)
    assert readback(result.stdout)["listingAmenities"] == "unverified"


def test_a_write_hostaway_refuses_is_a_refusal(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", LISTING, steps=[ok(villa(1001))])
    mock_endpoint(respx_mock, "PUT", LISTING, steps=[httpx.Response(422, json={})])

    result = runner.invoke(app, ["set", "1001", "--name", "Villa", "--apply"], env=cli_env())

    assert result.exit_code == 1, result.output
    assert toon(result.stdout)["code"] == "rejected"


@pytest.mark.parametrize("answer", ["empty", "short", "null", "an error"])
def test_a_write_that_is_not_verified_is_never_exported(
    respx_mock: respx.MockRouter, tmp_path: Path, answer: str
) -> None:
    args, _ = arrange(respx_mock, "set", awkward(answer)("set"), tmp_path)
    export = mock_endpoint(
        respx_mock, "POST", f"{LISTING}/export/airbnb", steps=[httpx.Response(204)]
    )

    result = runner.invoke(app, [*args, "--export"], env=cli_env())

    assert_sent_not_verified(result)
    assert not export.called


@pytest.mark.parametrize(
    "after",
    [
        pytest.param(villa(1001), id="no photo set"),
        pytest.param(villa(1001, listingImages=None), id="null"),
        pytest.param(villa(1001, listingImages="none"), id="text"),
        pytest.param(villa(1001, listingImages=[None]), id="a null photo"),
    ],
)
def test_a_photo_set_that_cannot_be_read_is_not_proof_the_photos_were_deleted(
    respx_mock: respx.MockRouter, tmp_path: Path, after: dict[str, Any]
) -> None:
    """A deletion is proved by a photo's absence, so an unreadable set must not count."""
    mock_access_tokens(respx_mock)
    live = villa(1001, listingImages=[photo(501, 1, "Pool")])
    mock_endpoint(respx_mock, "GET", LISTING, steps=[ok(live), ok(after)])
    put = mock_endpoint(respx_mock, "PUT", LISTING, steps=[ok({"id": 1001})])
    plan = tmp_path / "captions.json"
    plan.write_text("[]", encoding="utf-8")

    result = runner.invoke(
        app, ["captions", "1001", str(plan), "--apply", "--allow-protected"], env=cli_env()
    )

    assert put.call_count == 1
    assert_sent_not_verified(result)


def test_a_photo_set_missing_a_kept_photo_does_not_prove_another_was_deleted(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    mock_access_tokens(respx_mock)
    live = villa(1001, listingImages=[photo(501, 1, "Pool"), photo(502, 2, "Kitchen")])
    after = villa(1001, listingImages=[])
    mock_endpoint(respx_mock, "GET", LISTING, steps=[ok(live), ok(after)])
    mock_endpoint(respx_mock, "PUT", LISTING, steps=[ok({"id": 1001})])
    plan = tmp_path / "captions.json"
    plan.write_text('[{"id": 501, "caption": "Pool at dusk"}]', encoding="utf-8")

    result = runner.invoke(
        app, ["captions", "1001", str(plan), "--apply", "--allow-protected"], env=cli_env()
    )

    assert_sent_not_verified(result)
    assert readback(result.stdout) == {"photo 1": "unverified", "photo 2": "unverified"}


def test_an_unreadable_amenity_row_after_the_write_is_not_called_a_refused_merge(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """The merge has gone by then: saying hsctl refused it would hide a sent write."""
    after = villa(1001, listingAmenities=[{"id": 9001}])
    args, sent = arrange(respx_mock, "amenities-set", ok(after), tmp_path)

    result = runner.invoke(app, args, env=cli_env())

    assert sent.call_count == 1
    assert_sent_not_verified(result)
    assert readback(result.stdout) == {"amenities": "unverified"}
    # listing-amenities refuses this set, so the hint may not send anybody there.
    assert "hsctl get 1001 --fields listingAmenities" in hints(result.stdout)[0]


@pytest.mark.parametrize(
    ("command", "look"),
    [
        ("set", "hsctl get 1001 --f"),
        ("backfill", "hsctl get 1001 --f"),
        ("captions", "hsctl get 1001 --fields listingImages"),
        ("amenities-set", "hsctl listing-amenities 1001"),
    ],
)
def test_a_failed_read_back_points_at_the_fields_that_were_written(
    respx_mock: respx.MockRouter, tmp_path: Path, command: str, look: str
) -> None:
    args, _ = arrange(respx_mock, command, httpx.Response(404), tmp_path)

    result = runner.invoke(app, args, env=cli_env(HSCTL_CONFIG=str(tmp_path / "config.yaml")))

    assert_sent_not_verified(result)
    assert look in hints(result.stdout)[0]


@pytest.mark.parametrize("command", ["set", "backfill"])
def test_an_unverified_secret_write_points_to_hostaway(
    respx_mock: respx.MockRouter, command: str
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", LISTING, steps=[ok(villa(1001)), ok({"id": 1001})])
    put = mock_endpoint(respx_mock, "PUT", LISTING, steps=[ok({})])
    if command == "backfill":
        mock_catalogs(respx_mock)
        args = ["backfill", "1001", DRAFT, "--apply", "--allow-protected"]
        field = "wifiPassword"
    else:
        args = ["set", "1001", "--door-code", "--apply"]
        field = "doorSecurityCode"
    env = cli_env(HSCTL_CONFIG=CONFIG, HSCTL_WIFI_PASSWORD="example", HSCTL_DOOR_CODE="8341")

    result = runner.invoke(app, args, env=env)

    assert field in sent_body(put)
    assert_sent_not_verified(result)
    hint = hints(result.stdout)[0]
    assert "Hostaway" in hint
    assert "hsctl get" not in hint


@pytest.mark.parametrize("answer", ["short", "an error"])
def test_an_unverified_create_warns_of_a_duplicate_listing(
    respx_mock: respx.MockRouter, tmp_path: Path, answer: str
) -> None:
    args, _ = arrange(respx_mock, "create", awkward(answer)("create"), tmp_path)

    result = runner.invoke(app, args, env=cli_env(HSCTL_CONFIG=CONFIG))

    assert_sent_not_verified(result)
    hint = hints(result.stdout)[0]
    assert str(NEW_LISTING_ID) in hint
    assert "duplicate" in hint
    assert "before re-running" not in hint


def test_an_unreadable_write_answer_does_not_imply_success(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    args, sent = arrange(respx_mock, "set", ok(villa(1001)), tmp_path)
    sent.mock(return_value=httpx.Response(200, text="not JSON"))

    result = runner.invoke(app, args, env=cli_env())

    assert toon(result.stdout)["code"] == "dropped"
    assert "success" not in toon(result.stdout)["error"]


def test_missing_amenities_hint_runs_on_the_same_listing(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/amenities", steps=[ok(amenity_catalog())])
    listing = {"id": 1001, "doorSecurityCode": "door-secret", "wifiPassword": "wifi-secret"}
    mock_endpoint(respx_mock, "GET", LISTING, steps=[ok(listing)])

    result = runner.invoke(app, ["amenities-set", "1001", "--add", "4"], env=cli_env())

    assert toon(result.stdout)["code"] == "protocol"
    command = hints(result.stdout)[0].split("`")[1].split()
    assert command[:3] == ["hsctl", "get", "1001"]
    follow_up = runner.invoke(app, command[1:], env=cli_env())
    assert follow_up.exit_code == 0, follow_up.output
    assert "door-secret" not in follow_up.stdout
    assert "wifi-secret" not in follow_up.stdout
