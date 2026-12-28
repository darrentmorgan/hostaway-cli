"""``scripts/live/run_reservations_read.py`` hands a real key to hsctl on stdin and nowhere else.

The runner exists so that a key a secret store delivers is only ever handled by reviewed
code at a known commit. These tests run it as a secret store would: a private copy of
the runner, started from a folder of its own, against the demo kit's fake Hostaway
server on loopback, with a plan naming a scratch git checkout that holds a copy of this
repository's ``src`` and the runner, so each test can commit, change or leave that
checkout as it needs. The scratch ``.venv`` python writes down, as it exits, how it
was started and which ``hostaway_cli.cli`` it ran; its ``bin/hsctl`` is a script the
runner must never start, since only the python it checked may touch a key.
"""

from __future__ import annotations

import copy
import json
import shlex
import shutil
import site
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import pytest

import fake_hostaway

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER = Path("scripts") / "live" / "run_reservations_read.py"
ACCOUNT_ID = "424242"
SECRET_KEY = "demo-secret-not-real-5f2c9e"
KEYS = {"HOSTAWAY_ACCOUNT_ID": ACCOUNT_ID, "HOSTAWAY_SECRET_KEY": SECRET_KEY}
# A .pth line runs at every start of the scratch python, -I included: at exit it adds
# one line saying how that python was started and which hostaway_cli.cli it ran. site can
# read the same .pth twice, so the line registers once; and it runs in a namespace a
# lambda cannot see, so the lambda takes the modules it uses as defaults.
RECORD_START = (
    "import atexit, json, os, sys; getattr(sys, 'record_start', None) or atexit.register("
    "lambda env=dict(os.environ), json=json, sys=sys: "
    "open({starts!r}, 'a', encoding='utf-8').write(json.dumps({{"
    "'argv': sys.orig_argv, 'executable': sys.executable, 'args': sys.argv[1:], "
    "'isolated': sys.flags.isolated, "
    "'env': env, 'cli': getattr(sys.modules.get('hostaway_cli.cli'), '__file__', None)"
    "}}) + chr(10))); sys.record_start = True\n"
)
READ_ARGS = ["--credentials-stdin", "reservations-created", "--since", "2026-12-01", "--json"]


@pytest.fixture(scope="module")
def demo_server() -> Iterator[fake_hostaway.DemoServer]:
    """The demo server running on a free port."""
    server = fake_hostaway.make_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(scope="module")
def sandbox(demo_server: fake_hostaway.DemoServer) -> str:
    """The demo server's base URL."""
    return fake_hostaway.base_url(demo_server)


@contextmanager
def _also_booked(
    server: fake_hostaway.DemoServer, reference: str, booking_id: int = 7003
) -> Iterator[None]:
    """The demo account with one more Airbnb booking, made after 2026-12-01, for a while.

    ``reference`` is its reservationId and channelReservationId, which Hostaway gives
    the same value for an Airbnb booking.
    """
    booking = copy.deepcopy(server.account.reservations[-1])
    booking.update(
        id=booking_id,
        reservationId=reference,
        channelReservationId=reference,
        channelName="airbnbOfficial",
        reservationDate="2026-12-04 09:12:30",
    )
    server.account.reservations.append(booking)
    try:
        yield
    finally:
        server.account.reservations.remove(booking)


def _git(checkout: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture(scope="module")
def checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A committed scratch checkout with the runner, ``src`` and a recording ``.venv``."""
    root = tmp_path_factory.mktemp("checkout")
    venv_site = _copy_project(REPO_ROOT, root)
    shutil.copy2(REPO_ROOT / ".gitignore", root / ".gitignore")
    venv = root / ".venv"
    (venv_site / "record.pth").write_text(
        RECORD_START.format(starts=str(_starts_file(root))), encoding="utf-8"
    )
    hsctl = venv / "bin" / "hsctl"
    hsctl.write_text(f"#!/bin/sh\ntouch '{_script_ran_file(root)}'\nexit 3\n", encoding="utf-8")
    hsctl.chmod(0o755)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(
        root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "x"
    )
    return root


def _copy_project(source: Path, root: Path) -> Path:
    """Copy ``src`` and the runner into ``root`` with a ``.venv`` that imports that ``src``.

    Answers the ``.venv``'s site-packages folder.
    """
    shutil.copytree(source / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__"))
    (root / RUNNER).parent.mkdir(parents=True)
    shutil.copy2(source / RUNNER, root / RUNNER)
    venv = root / ".venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    venv_site = subprocess.run(
        [
            str(venv / "bin" / "python"),
            "-c",
            "import sysconfig; print(sysconfig.get_path('purelib'))",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    # The copied src first, then this environment's packages for hsctl's dependencies.
    (Path(venv_site) / "scratch.pth").write_text(
        "\n".join([str(root / "src"), *site.getsitepackages()]) + "\n", encoding="utf-8"
    )
    return Path(venv_site)


def _starts_file(checkout: Path) -> Path:
    return checkout.parent / f"{checkout.name}-starts.jsonl"


def _script_ran_file(checkout: Path) -> Path:
    return checkout.parent / f"{checkout.name}-hsctl-script-ran"


@pytest.fixture
def output_dir(tmp_path: Path, checkout: Path) -> Iterator[Path]:
    records = (_starts_file(checkout), _script_ran_file(checkout))
    for record in records:
        record.unlink(missing_ok=True)
    folder = tmp_path / "output"
    folder.mkdir()
    yield folder
    for record in records:
        record.unlink(missing_ok=True)


def _plan(checkout: Path, output_dir: Path, sandbox: str) -> dict[str, Any]:
    return {
        "checkout": str(checkout),
        "commit": _git(checkout, "rev-parse", "HEAD"),
        "output_dir": str(output_dir),
        "base_url": sandbox,
        "runs": [{"name": "since-2026-12-01", "since": "2026-12-01"}],
    }


def _plan_file(output_dir: Path) -> Path:
    return output_dir.parent / "plan.json"


def _runner_copy(checkout: Path, output_dir: Path) -> Path:
    """The runner as a secret store starts it: a private copy outside the checkout."""
    copy = output_dir.parent / "secret-run" / RUNNER.name
    if not copy.exists():
        copy.parent.mkdir()
        shutil.copy2(checkout / RUNNER, copy)
    return copy


def _run(
    checkout: Path, plan: dict[str, Any] | None, output_dir: Path, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    if plan is not None:
        _plan_file(output_dir).write_text(json.dumps(plan), encoding="utf-8")
    runner = _runner_copy(checkout, output_dir)
    return subprocess.run(
        [sys.executable, "-I", str(runner), str(_plan_file(output_dir))],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **KEYS},
        cwd=cwd,
        timeout=120,
    )


def _cli_starts(checkout: Path) -> list[dict[str, Any]]:
    """Each start of the scratch python that was handed hsctl's read arguments."""
    starts = _starts_file(checkout)
    if not starts.exists():
        return []
    lines = starts.read_text(encoding="utf-8").splitlines()
    records: list[dict[str, Any]] = [json.loads(line) for line in lines]
    return [record for record in records if "--credentials-stdin" in record["args"]]


def _nothing_started(checkout: Path, output_dir: Path) -> bool:
    return (
        not _cli_starts(checkout)
        and not _script_ran_file(checkout).exists()
        and not list(output_dir.iterdir())
    )


def test_the_runner_reads_reservations_with_the_keys_on_stdin_alone(
    sandbox: str, checkout: Path, output_dir: Path
) -> None:
    done = _run(checkout, _plan(checkout, output_dir, sandbox), output_dir)

    assert done.returncode == 0, done.stderr
    doc = json.loads((output_dir / "since-2026-12-01.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in doc["reservations"]] == [7002]
    receipt = json.loads((output_dir / "receipt.json").read_text(encoding="utf-8"))
    assert [(run["name"], run["exit"], run["withheld"]) for run in receipt["runs"]] == [
        ("since-2026-12-01", 0, False)
    ]
    [started] = _cli_starts(checkout)
    # The python check_checkout verified, under -I, running the checkout's own CLI.
    # macOS Homebrew Python rewrites orig_argv[0] to its framework binary, so check sys.executable.
    assert started["executable"] == str(checkout.resolve() / ".venv" / "bin" / "python")
    assert started["argv"][1:3] == ["-I", "-c"]
    assert started["isolated"] == 1
    assert started["cli"] == str(checkout.resolve() / "src" / "hostaway_cli" / "cli.py")
    assert started["args"] == READ_ARGS
    assert not _script_ran_file(checkout).exists()
    assert not set(KEYS) & set(started["env"])
    assert not [value for value in started["env"].values() if ACCOUNT_ID in value]
    assert not [value for value in started["env"].values() if SECRET_KEY in value]
    for written in output_dir.iterdir():
        text = written.read_text(encoding="utf-8")
        assert ACCOUNT_ID not in text, written.name
        assert SECRET_KEY not in text, written.name


def test_the_runner_writes_the_account_id_masked(
    demo_server: fake_hostaway.DemoServer, sandbox: str, checkout: Path, output_dir: Path
) -> None:
    # Hostaway's documented Airbnb reservation ID begins with the account ID, such as
    # 10450-40160-thread313906227-9586017324 on account 10450. A booking's own number
    # can hold the account ID's digits too, and must stay readable as JSON when masked.
    reference = f"{ACCOUNT_ID}-1004-thread313906227-9586017324"
    with _also_booked(demo_server, reference, booking_id=14242420):
        done = _run(checkout, _plan(checkout, output_dir, sandbox), output_dir)

    assert done.returncode == 0, done.stderr
    doc = json.loads((output_dir / "since-2026-12-01.json").read_text(encoding="utf-8"))
    assert [
        (row["id"], row["reservationId"], row["channelReservationId"])
        for row in doc["reservations"]
    ] == [
        (7002, "HA-7002", "DEMOBOOKING02"),
        (
            "1(account)0",
            "(account)-1004-thread313906227-9586017324",
            "(account)-1004-thread313906227-9586017324",
        ),
    ]
    receipt = json.loads((output_dir / "receipt.json").read_text(encoding="utf-8"))
    assert [(run["withheld"], run["account_id_masked"]) for run in receipt["runs"]] == [(False, 3)]
    for written in output_dir.iterdir():
        assert ACCOUNT_ID not in written.read_text(encoding="utf-8"), written.name


def test_the_runner_writes_nothing_of_a_run_that_printed_the_secret_key(
    demo_server: fake_hostaway.DemoServer, sandbox: str, checkout: Path, output_dir: Path
) -> None:
    with _also_booked(demo_server, SECRET_KEY):
        done = _run(checkout, _plan(checkout, output_dir, sandbox), output_dir)

    assert done.returncode == 1
    assert sorted(written.name for written in output_dir.iterdir()) == ["receipt.json"]
    receipt = json.loads((output_dir / "receipt.json").read_text(encoding="utf-8"))
    assert [(run["exit"], run["withheld"]) for run in receipt["runs"]] == [(0, True)]
    assert SECRET_KEY not in (output_dir / "receipt.json").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"base_url": "https://example.invalid/v1"}, "loopback"),
        ({"checkout": "."}, "checkout must be"),
        ({"args": ["set", "1001", "--apply"]}, "the plan is"),
        ({"runs": [{"name": "since", "since": "2026-12-01", "args": "--apply"}]}, "each run"),
        ({"commit": "0" * 40}, "planned commit"),
        # Two runs of one name would write one file twice, and receipt.json is the receipt.
        (
            {
                "runs": [
                    {"name": "since-2026-12-01", "since": "2026-12-01"},
                    {"name": "since-2026-12-01", "since": "2000-01-01"},
                ]
            },
            "unique",
        ),
        ({"runs": [{"name": "receipt", "since": "2026-12-01"}]}, "unique"),
    ],
)
def test_the_runner_starts_nothing_for_a_plan_it_refuses(
    sandbox: str, checkout: Path, output_dir: Path, change: dict[str, Any], reason: str
) -> None:
    done = _run(checkout, _plan(checkout, output_dir, sandbox) | change, output_dir)

    assert done.returncode == 2
    assert reason in done.stderr
    assert _nothing_started(checkout, output_dir)


@pytest.mark.parametrize("content", [None, b'{"commit": ', b'{"commit": "\xff"}'])
def test_the_runner_refuses_a_plan_file_it_cannot_read(
    checkout: Path, output_dir: Path, content: bytes | None
) -> None:
    if content is not None:
        _plan_file(output_dir).write_bytes(content)

    done = _run(checkout, None, output_dir)

    assert done.returncode == 2
    assert "missing or is not JSON" in done.stderr
    assert _nothing_started(checkout, output_dir)


def test_the_runner_starts_nothing_when_the_checkout_has_an_added_file(
    sandbox: str, checkout: Path, output_dir: Path
) -> None:
    added = checkout / "src" / "hostaway_cli" / "sitecustomize.py"
    added.write_text("", encoding="utf-8")
    try:
        done = _run(checkout, _plan(checkout, output_dir, sandbox), output_dir)
    finally:
        added.unlink()

    assert done.returncode == 2
    assert "changed or added" in done.stderr
    assert _nothing_started(checkout, output_dir)


def test_the_runner_starts_nothing_for_an_ignored_folder_inside_a_clean_checkout(
    sandbox: str, checkout: Path, output_dir: Path
) -> None:
    # build/ is in the project's .gitignore, so git status shows nothing it holds.
    inner = checkout / "build" / "checkout"
    _copy_project(checkout, inner)
    plan = _plan(checkout, output_dir, sandbox) | {"checkout": str(inner)}
    try:
        done = _run(checkout, plan, output_dir)
    finally:
        shutil.rmtree(checkout / "build")

    assert done.returncode == 2
    assert "top folder" in done.stderr
    assert _nothing_started(checkout, output_dir)


def test_the_runner_hands_git_no_key(sandbox: str, checkout: Path, output_dir: Path) -> None:
    # A checkout's own git config can make git status start a program, here an fsmonitor
    # hook, which is handed git's environment.
    seen = output_dir.parent / "fsmonitor-env.txt"
    hook = output_dir.parent / "fsmonitor.sh"
    hook.write_text(f"#!/bin/sh\nenv > {shlex.quote(str(seen))}\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    _git(checkout, "config", "core.fsmonitor", shlex.quote(str(hook)))
    try:
        done = _run(checkout, _plan(checkout, output_dir, sandbox), output_dir)
    finally:
        _git(checkout, "config", "--unset", "core.fsmonitor")

    assert done.returncode == 0, done.stderr
    handed = seen.read_text(encoding="utf-8")
    assert "HOSTAWAY_" not in handed
    assert ACCOUNT_ID not in handed
    assert SECRET_KEY not in handed


def test_the_runner_starts_nothing_when_it_is_not_the_checkouts_own(
    sandbox: str, checkout: Path, output_dir: Path
) -> None:
    runner = _runner_copy(checkout, output_dir)
    runner.write_text(runner.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    done = _run(checkout, _plan(checkout, output_dir, sandbox), output_dir)

    assert done.returncode == 2
    assert "not the checkout's own" in done.stderr
    assert _nothing_started(checkout, output_dir)


@contextmanager
def _moved_aside(path: Path) -> Iterator[Path]:
    aside = path.with_name(f"{path.name}-aside")
    path.rename(aside)
    try:
        yield path
    finally:
        if path.exists() or path.is_symlink():
            path.unlink()
        aside.rename(path)


@contextmanager
def _no_git(checkout: Path) -> Iterator[None]:
    with _moved_aside(checkout / ".git"):
        yield


@contextmanager
def _no_venv_python(checkout: Path) -> Iterator[None]:
    with _moved_aside(checkout / ".venv" / "bin" / "python"):
        yield


@contextmanager
def _silent_venv_python(checkout: Path) -> Iterator[None]:
    # Exits 0 and prints nothing. Read as a path, an empty answer is the working folder,
    # so a runner started inside the checkout's src would take it for the checkout's own.
    with _moved_aside(checkout / ".venv" / "bin" / "python") as python:
        python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        python.chmod(0o755)
        yield


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        (_no_git, "git could not read"),
        (_no_venv_python, "no .venv python"),
        (_silent_venv_python, "does not import hostaway_cli"),
    ],
)
def test_the_runner_refuses_a_checkout_it_cannot_check(
    sandbox: str,
    checkout: Path,
    output_dir: Path,
    broken: Callable[[Path], AbstractContextManager[None]],
    reason: str,
) -> None:
    plan = _plan(checkout, output_dir, sandbox)
    with broken(checkout):
        done = _run(checkout, plan, output_dir, cwd=checkout / "src" / "hostaway_cli")

    assert done.returncode == 2
    assert reason in done.stderr
    assert "Traceback" not in done.stderr
    assert _nothing_started(checkout, output_dir)
