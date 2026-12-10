"""The explicit stdin path keeps credentials out of output and command arguments."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import pytest
import respx
from typer.testing import CliRunner

from hostaway_cli.cli import app
from hostaway_mocks import (
    ACCOUNT_ID,
    SECRET_KEY,
    cli_env,
    mock_access_tokens,
    mock_endpoint,
    ok,
    reservation,
    toon,
    villa,
    write_token_cache,
)

runner = CliRunner()
INPUT = json.dumps({"account_id": ACCOUNT_ID, "secret_key": SECRET_KEY})
ARGS = ["--credentials-stdin", "reservations-created", "--since", "2026-07-01", "--json"]


def test_stdin_credentials_are_used_for_reservations_without_being_echoed(
    respx_mock: respx.MockRouter,
) -> None:
    token = mock_access_tokens(respx_mock)
    read = mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([reservation()]), ok([])])
    result = runner.invoke(
        app,
        ARGS,
        input=INPUT,
        env=cli_env(HOSTAWAY_ACCOUNT_ID="other-account", HOSTAWAY_SECRET_KEY="other-key"),
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["reservations"][0]["id"] == 5001
    form = parse_qs(token.calls[0].request.content.decode())
    assert form["client_id"] == [ACCOUNT_ID]
    assert form["client_secret"] == [SECRET_KEY]
    assert len(read.calls) == 2
    assert ACCOUNT_ID not in result.output
    assert SECRET_KEY not in result.output
    assert "account (redacted)" in result.stderr


@pytest.mark.parametrize(
    "document",
    [
        "",
        "not json",
        "[]",
        "{}",
        '{"account_id":"424242"}',
        '{"account_id":"424242","secret_key":""}',
        '{"account_id":false,"secret_key":"fake"}',
        '{"account_id":"424242","account_id":"424242","secret_key":"fake"}',
        '{"account_id":"424242","secret_key":"fake","extra":"x"}',
        " " * 16385,
        "[" * 2000 + "]" * 2000,
    ],
    ids=[
        "empty",
        "not-json",
        "array",
        "missing-both",
        "missing-secret",
        "empty-secret",
        "bad-type",
        "duplicate",
        "extra-key",
        "too-large",
        "too-deep",
    ],
)
def test_invalid_stdin_never_falls_back_to_environment_credentials(
    respx_mock: respx.MockRouter, document: str
) -> None:
    result = runner.invoke(app, ARGS, input=document, env=cli_env())
    assert result.exit_code == 2, result.output
    assert toon(result.stdout)["code"] == "setup"
    assert not respx_mock.calls
    assert ACCOUNT_ID not in result.output
    assert SECRET_KEY not in result.output
    if document:
        assert document not in result.output


def test_stdin_account_is_redacted_in_empty_listings_and_write_dry_run(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok([], count=0)])
    mock_endpoint(respx_mock, "GET", "/listings/1001", steps=[ok(villa())])
    for args in (["listings"], ["set", "1001", "--name", "Villa Nira"]):
        result = runner.invoke(app, ["--credentials-stdin", *args], input=INPUT, env=cli_env())
        assert result.exit_code == 0, result.output
        assert ACCOUNT_ID not in result.output
        assert SECRET_KEY not in result.output
        assert "(redacted)" in result.output
    assert all(
        call.request.method == "GET" or call.request.url.path.endswith("/accessTokens")
        for call in respx_mock.calls
    )


def test_stdin_cache_mismatch_does_not_echo_either_account(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    cache = write_token_cache(tmp_path / "token.json", account_id="another-account")
    result = runner.invoke(app, ARGS, input=INPUT, env=cli_env(HSCTL_TOKEN_CACHE=str(cache)))
    assert result.exit_code == 2, result.output
    assert ACCOUNT_ID not in result.output
    assert SECRET_KEY not in result.output
    assert "another-account" not in result.output
    assert not respx_mock.calls


def test_environment_path_remains_available(respx_mock: respx.MockRouter) -> None:
    token = mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/listings", steps=[ok([], count=0)])
    result = runner.invoke(app, ["listings"], env=cli_env())
    assert result.exit_code == 0, result.output
    assert ACCOUNT_ID in result.output
    assert parse_qs(token.calls[0].request.content.decode())["client_secret"] == [SECRET_KEY]
    assert SECRET_KEY not in result.output


def test_terminal_stdin_is_refused_before_reading() -> None:
    master, slave = os.openpty()
    try:
        result = subprocess.run(
            [sys.executable, "-c", "from hostaway_cli.cli import app; app()", *ARGS],
            stdin=slave,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    finally:
        os.close(master)
        os.close(slave)
    assert result.returncode == 2
    assert toon(result.stdout)["error"] == (
        "Credential JSON must be supplied through non-terminal stdin."
    ), result.stdout


@pytest.mark.parametrize("args", [[], ["doctor"]])
def test_stdin_flag_rejects_commands_that_only_inspect_environment(
    respx_mock: respx.MockRouter, args: list[str]
) -> None:
    result = runner.invoke(app, ["--credentials-stdin", *args], input=INPUT, env=cli_env())
    assert result.exit_code == 2
    assert ACCOUNT_ID not in result.output
    assert SECRET_KEY not in result.output
    assert not respx_mock.calls


def test_stdin_credentials_do_not_load_dotenv(
    respx_mock: respx.MockRouter,
) -> None:
    mock_access_tokens(respx_mock)
    mock_endpoint(respx_mock, "GET", "/reservations", steps=[ok([])])
    with patch("hostaway_cli.credentials.load_dotenv", side_effect=RuntimeError("dotenv loaded")):
        result = runner.invoke(app, ARGS, input=INPUT, env=cli_env())
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["reservations"] == []
    assert SECRET_KEY not in result.output
