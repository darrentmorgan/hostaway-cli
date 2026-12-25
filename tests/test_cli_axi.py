"""The agent-facing contract of ``hsctl``'s output, driven through the CLI test runner.

Seam 1. These are the AXI conventions ``docs/adr/0005`` adopts: a bare ``hsctl`` that
says where it is pointed, a bare version, usage mistakes answered on stdout with what
the command does accept, help that lists each flag's type and default, a default view
that is short and says how to see the rest, and an error that names its kind. The
safety model's own promises (``docs/adr/0001``) are held here where the new output could
have weakened them: no hint hands over ``--allow-protected`` ready to run, and a write
whose read-back fails is never reported as applied.
"""

from __future__ import annotations

import re
from importlib.metadata import version
from typing import Any, get_type_hints

import httpx
import pytest
import respx
import typer.main
from typer.core import TyperArgument, TyperGroup, TyperOption
from typer.testing import CliRunner

from hostaway_cli.cli import app
from hostaway_cli.export import Channel
from hostaway_mocks import (
    ACCOUNT_ID,
    cli_env,
    diff,
    hints,
    mock_access_tokens,
    mock_endpoint,
    ok,
    reservation,
    toon,
    villa,
)

runner = CliRunner()

WINDOW = ["--departure-start", "2026-07-01", "--departure-end", "2026-07-31"]

# A villa description in the length operators write them: longer than the 500
# characters the default view keeps.
LONG_DESCRIPTION = (
    "A three-bedroom villa above the rice terraces, ten minutes from the centre of Ubud. "
    "Each bedroom opens onto the pool deck and has its own bathroom, and the living "
    "pavilion faces the valley. Breakfast is cooked in the villa each morning by the "
    "house team, who also arrange drivers, massages and day trips to the temples and "
    "waterfalls nearby. The kitchen is fully equipped for guests who would rather cook. "
    "Wifi reaches every room and the garden, and there is a quiet desk in the library "
    "for anyone working while they stay. Children are welcome; the pool has no fence."
)


def published_commands() -> list[str]:
    group = typer.main.get_command(app)
    assert isinstance(group, TyperGroup)
    return list(group.commands)


def runnable_protected_commands(lines: list[str]) -> list[str]:
    """Every backtick-quoted command in ``lines`` that carries ``--allow-protected``."""
    return [
        command
        for line in lines
        for command in re.findall(r"`([^`]*)`", line)
        if "--allow-protected" in command
    ]


def test_bare_hsctl_says_where_it_is_pointed_without_calling_hostaway(
    respx_mock: respx.MockRouter,
) -> None:
    """An agent's first call finds its bearings; no route is mocked, so a request fails it."""
    result = runner.invoke(app, [], env=cli_env())

    assert result.exit_code == 0, result.output
    home = toon(result.stdout)
    assert home["surface"] == "SANDBOX"
    assert home["account"] == ACCOUNT_ID
    assert home["base_url"] == "https://api.hostaway.test/v1"
    assert home["commands"] == published_commands()
    assert home["setup"] == "3 pass, 1 warn, 0 fail"
    assert "Run `hsctl doctor` to see what each setup check found and how to fix it" in hints(
        result.stdout
    )
    assert not respx_mock.calls


@pytest.mark.parametrize("flag", ["-v", "-V", "--version"])
def test_each_version_flag_prints_the_bare_version(flag: str) -> None:
    result = runner.invoke(app, [flag])

    assert result.exit_code == 0, result.output
    assert result.stdout == f"{version('hostaway-cli')}\n"


def test_an_unknown_flag_is_refused_on_stdout_with_the_flags_the_command_has() -> None:
    result = runner.invoke(app, ["listings", "--stat", "x"], env=cli_env())

    assert result.exit_code == 2, result.output
    refusal = toon(result.stdout)
    assert refusal == {"error": "unknown flag --stat for `hsctl listings`", "code": "usage"}
    assert hints(result.stdout)[0] == (
        "valid flags for `hsctl listings`: --limit, --offset, --fields, --help"
    )
    assert result.stderr == ""


def test_a_missing_argument_is_answered_with_the_usage_and_an_example() -> None:
    result = runner.invoke(app, ["get"], env=cli_env())

    assert result.exit_code == 2, result.output
    assert toon(result.stdout)["code"] == "usage"
    assert hints(result.stdout)[:2] == [
        "usage: hsctl get <listing_id> [flags]",
        "example: hsctl get 1001",
    ]


def test_every_command_describes_its_own_parameters(respx_mock: respx.MockRouter) -> None:
    group = typer.main.get_command(app)
    assert isinstance(group, TyperGroup)
    # Callback annotations are independent of Typer's two parameter type representations.
    values: dict[Any, str] = {
        bool: "",
        str: "str",
        int: "int",
        int | None: "int",
        float: "float",
        list[str]: "repeatable str",
        Channel: "airbnb",
    }
    for name, command in group.commands.items():
        result = runner.invoke(app, [name, "--help"])
        assert result.exit_code == 0, (name, result.exception)
        assert result.stderr == "", name
        doc = toon(result.stdout)
        path = f"hsctl {name}"
        assert doc["command"] == path
        assert command.callback is not None
        annotations = get_type_hints(command.callback)
        params = command.get_params(typer.Context(command))
        args = [p for p in params if isinstance(p, TyperArgument)]
        options = [p for p in params if isinstance(p, TyperOption) and not p.hidden]
        usage = [f"<{p.name}>" if p.required else f"[<{p.name}>]" for p in args]
        assert doc["usage"] == " ".join([path, *usage, "[flags]"])
        assert doc.get("arguments", []) == [
            {"name": p.name, "required": p.required, "help": p.help} for p in args
        ], name
        for row, option in zip(doc["flags"], options, strict=True):
            flag = "/".join([*option.opts, *option.secondary_opts])
            assert row["flag"] == flag, name
            assert row["help"] == option.help, (name, flag)
            assert option.name is not None
            value = "" if flag == "--help" else values[annotations[option.name]]
            assert row["value"] == value, (name, flag)
            default = "required" if option.required else option.default
            if default in ("", []):
                default = None
            if isinstance(default, Channel):
                default = default.value
            assert row["default"] == default, (name, flag)
            assert type(row["default"]) is type(default), (name, flag)
    assert not respx_mock.calls


def test_root_help_lists_global_flags_and_version_aliases() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert toon(result.stdout)["flags"] == "--credentials-stdin, --version/-v/-V, --help"


def test_command_help_lists_each_flag_with_its_type_and_default() -> None:
    result = runner.invoke(app, ["listings", "--help"])

    assert result.exit_code == 0, result.output
    help_document = toon(result.stdout)
    assert help_document["usage"] == "hsctl listings [flags]"
    flags = {row["flag"]: row for row in help_document["flags"]}
    assert flags["--limit"]["value"] == "int"
    assert flags["--limit"]["default"] == 200
    assert flags["--offset"]["default"] == 0
    assert flags["--fields"]["default"] is None
    assert "hsctl listings --limit 50 --offset 50" in hints(result.stdout, block="examples")


def test_get_shows_the_key_fields_and_cuts_a_long_description(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    listing = villa(1001, description=LONG_DESCRIPTION, price=275, currencyCode="AUD")
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(listing)])

    result = runner.invoke(app, ["get", "1001"], env=cli_env())

    assert result.exit_code == 0, result.output
    summary = toon(result.stdout)
    assert summary["name"] == "Villa Saka"
    assert summary["price"] == 275
    assert summary["amenities"] == 3
    assert "listingAmenities" not in summary
    assert summary["description"] == LONG_DESCRIPTION[:500] + "..."
    assert summary["description_length"] == len(LONG_DESCRIPTION)
    assert (
        f"Run `hsctl get 1001 --fields description` for the whole "
        f"{len(LONG_DESCRIPTION)}-character description"
    ) in hints(result.stdout)


def test_get_fields_prints_exactly_the_named_fields_whole(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    listing = villa(1001, description=LONG_DESCRIPTION)
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(listing)])

    result = runner.invoke(app, ["get", "1001", "--fields", "name,description"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert toon(result.stdout) == {"name": "Villa Saka", "description": LONG_DESCRIPTION}


def test_get_refuses_a_field_the_listing_does_not_carry(respx_mock: respx.MockRouter) -> None:
    """A mistyped key printed as nothing reads as a listing with nothing there."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(villa(1001))])

    result = runner.invoke(app, ["get", "1001", "--fields", "name,nmae"], env=cli_env())

    assert result.exit_code == 2, result.output
    assert toon(result.stdout)["error"] == "Listing 1001 carries no field named nmae."


def test_get_refuses_fields_and_full_together_before_calling_hostaway(
    respx_mock: respx.MockRouter,
) -> None:
    result = runner.invoke(app, ["get", "1001", "--fields", "name", "--full"], env=cli_env())

    assert result.exit_code == 2, result.output
    assert toon(result.stdout)["code"] == "usage"
    assert not respx_mock.calls


def test_reservation_lookup_will_not_print_a_guest_field_even_when_asked(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    route = mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([reservation()])])

    result = runner.invoke(
        app, ["reservation-lookup", *WINDOW, "--fields", "id,guestName"], env=cli_env()
    )

    assert result.exit_code == 2, result.output
    refusal = toon(result.stdout)
    assert refusal["code"] == "usage"
    assert refusal["error"].startswith("guestName is not among the safe reservation fields")
    assert "Jamie Invented" not in result.stdout
    assert not route.called


def test_reservation_lookup_totals_each_currency_and_says_what_it_could_not_sum(
    respx_mock: respx.MockRouter,
) -> None:
    """A reconciliation reads the total; a price that is not a number is counted, not summed."""
    mock_access_tokens(respx_mock)
    bookings: list[dict[str, Any]] = [
        reservation(5001, totalPrice=1375.0),
        reservation(5002, totalPrice=980.5),
        reservation(5003, totalPrice=None, currency="USD", currencyCode="USD"),
    ]
    mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok(bookings)])

    result = runner.invoke(app, ["reservation-lookup", *WINDOW], env=cli_env())

    assert result.exit_code == 0, result.output
    found = toon(result.stdout)
    assert found["count"] == 3
    assert found["totals"] == [
        {
            "currency": "AUD",
            "stays": "not cancelled",
            "reservations": 2,
            "priced": 2,
            "totalPrice": 2355.5,
        },
        {
            "currency": "USD",
            "stays": "not cancelled",
            "reservations": 1,
            "priced": 0,
            "totalPrice": 0,
        },
    ]
    for planted in ("Jamie Invented", "jamie@example.invalid", "+15550000001"):
        assert planted not in result.stdout


def test_an_empty_listing_page_says_so_in_words(respx_mock: respx.MockRouter) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok([], count=0)])

    result = runner.invoke(app, ["listings"], env=cli_env())

    assert result.exit_code == 0, result.output
    assert toon(result.stdout) == {"listings": f"0 listings on account {ACCOUNT_ID}"}


@pytest.mark.parametrize("apply", [[], ["--apply"]], ids=["dry run", "apply"])
def test_no_hint_hands_over_a_protected_write_ready_to_run(
    respx_mock: respx.MockRouter, apply: list[str]
) -> None:
    """``--allow-protected`` is typed by somebody who decided to (``docs/adr/0001``)."""
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(villa(1001, price=275))])
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])

    result = runner.invoke(app, ["set", "1001", "--field", "price=575", *apply], env=cli_env())

    assert toon(result.stdout)["protected"] == ["price"]
    assert hints(result.stdout), "the command offered no next step at all"
    assert runnable_protected_commands(hints(result.stdout)) == []
    assert not put.called


def test_a_protected_write_sent_without_the_flag_stops_with_its_own_code(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(villa(1001, price=275))])
    mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])

    result = runner.invoke(app, ["set", "1001", "--field", "price=575", "--apply"], env=cli_env())

    assert result.exit_code == 3, result.output
    assert toon(result.stdout)["code"] == "protected"
    assert diff(result.stdout)["price"] == (275, 575)


def test_a_write_whose_read_back_fails_is_reported_sent_and_unverified(
    respx_mock: respx.MockRouter,
) -> None:
    """The PUT went; a read that fails afterwards proves nothing either way."""
    mock_access_tokens(respx_mock)
    mock_endpoint(
        respx_mock,
        "GET",
        "/listings/1001",
        steps=[
            ok(villa(1001, name="Villa Saka")),
            # The listing was deleted in another session between the write and the read.
            httpx.Response(404, json={"status": "fail", "message": "Listing not found"}),
        ],
    )
    put = mock_endpoint(respx_mock, "PUT", "/listings/1001", steps=[ok({"id": 1001})])

    result = runner.invoke(
        app, ["set", "1001", "--name", "Villa Saka Retreat", "--apply"], env=cli_env()
    )

    assert result.exit_code == 1, result.output
    stopped = toon(result.stdout)
    assert stopped["code"] == "sent_unverified"
    assert "outcome" not in stopped
    assert diff(result.stdout)["name"] == ("Villa Saka", "Villa Saka Retreat")
    assert put.call_count == 1
    look = "Run `hsctl get 1001 --fields name` to see what it carries before re-running"
    assert look in hints(result.stdout)
