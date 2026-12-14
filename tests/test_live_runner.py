"""``scripts/live/run_reservations_read.py`` hands a real key to hsctl on stdin and nowhere else.

The runner exists so that a key a secret store delivers is only ever handled by reviewed
code at a known commit. These tests run it as a secret store would, against the demo
kit's fake Hostaway server on loopback, from a scratch git checkout holding a copy of
this repository's ``src`` and the runner, so each test can commit, change or leave
that checkout as it needs. The ``hsctl`` in the scratch ``.venv`` is the real CLI, with a
first step that writes down the arguments and environment it was started with.
"""

from __future__ import annotations

import json
import shutil
import site
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import fake_hostaway

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER = Path("scripts") / "live" / "run_reservations_read.py"
ACCOUNT_ID = "424242"
SECRET_KEY = "demo-secret-not-real-5f2c9e"
KEYS = {"HOSTAWAY_ACCOUNT_ID": ACCOUNT_ID, "HOSTAWAY_SECRET_KEY": SECRET_KEY}
# A first step in front of the real CLI: it writes down how hsctl was started.
HSCTL = """#!{python}
import json, os, sys
with open({started!r}, "w") as record:
    json.dump({{"argv": sys.argv[1:], "env": dict(os.environ)}}, record)
from hostaway_cli.cli import app
sys.exit(app())
"""


@pytest.fixture(scope="module")
def sandbox() -> Iterator[str]:
    """The demo server running on a free port, as its base URL."""
    server = fake_hostaway.make_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield fake_hostaway.base_url(server)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _git(checkout: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture(scope="module")
def checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A committed scratch checkout with the runner, ``src`` and a ``.venv`` hsctl."""
    root = tmp_path_factory.mktemp("checkout")
    shutil.copytree(REPO_ROOT / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__"))
    (root / RUNNER).parent.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / RUNNER, root / RUNNER)
    (root / ".gitignore").write_text(".venv/\n__pycache__/\n", encoding="utf-8")
    venv = root / ".venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    python = venv / "bin" / "python"
    venv_site = subprocess.run(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    # The scratch src first, then this environment's packages for hsctl's dependencies.
    (Path(venv_site) / "scratch.pth").write_text(
        "\n".join([str(root / "src"), *site.getsitepackages()]) + "\n", encoding="utf-8"
    )
    hsctl = venv / "bin" / "hsctl"
    hsctl.write_text(
        HSCTL.format(python=python, started=str(root.parent / "hsctl-started.json")),
        encoding="utf-8",
    )
    hsctl.chmod(0o755)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(
        root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "x"
    )
    return root


@pytest.fixture
def output_dir(tmp_path: Path, checkout: Path) -> Iterator[Path]:
    started = checkout.parent / "hsctl-started.json"
    started.unlink(missing_ok=True)
    yield tmp_path
    started.unlink(missing_ok=True)


def _run(checkout: Path, plan: dict[str, Any], folder: Path) -> subprocess.CompletedProcess[str]:
    plan_file = folder.parent / f"{folder.name}-plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-I", str(checkout / RUNNER), str(plan_file)],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **KEYS},
        timeout=120,
    )


def _started(checkout: Path) -> dict[str, Any] | None:
    record = checkout.parent / "hsctl-started.json"
    if not record.exists():
        return None
    started: dict[str, Any] = json.loads(record.read_text(encoding="utf-8"))
    return started


def test_the_runner_reads_reservations_with_the_keys_on_stdin_alone(
    sandbox: str, checkout: Path, output_dir: Path
) -> None:
    plan = {
        "commit": _git(checkout, "rev-parse", "HEAD"),
        "output_dir": str(output_dir),
        "base_url": sandbox,
        "runs": [{"name": "since-2026-12-01", "since": "2026-12-01"}],
    }

    done = _run(checkout, plan, output_dir)

    assert done.returncode == 0, done.stderr
    doc = json.loads((output_dir / "since-2026-12-01.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in doc["reservations"]] == [7002]
    receipt = json.loads((output_dir / "receipt.json").read_text(encoding="utf-8"))
    assert [(run["name"], run["exit"], run["printed_key"]) for run in receipt["runs"]] == [
        ("since-2026-12-01", 0, False)
    ]
    started = _started(checkout)
    assert started is not None
    assert started["argv"] == [
        "--credentials-stdin",
        "reservations-created",
        "--since",
        "2026-12-01",
        "--json",
    ]
    assert not set(KEYS) & set(started["env"])
    assert not [value for value in started["env"].values() if ACCOUNT_ID in value]
    assert not [value for value in started["env"].values() if SECRET_KEY in value]
    for written in output_dir.iterdir():
        text = written.read_text(encoding="utf-8")
        assert ACCOUNT_ID not in text, written.name
        assert SECRET_KEY not in text, written.name


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"base_url": "https://example.invalid/v1"}, "loopback"),
        ({"args": ["set", "1001", "--apply"]}, "the plan is"),
        ({"runs": [{"name": "since", "since": "2026-12-01", "args": "--apply"}]}, "each run"),
        ({"commit": "0" * 40}, "planned commit"),
    ],
)
def test_the_runner_starts_nothing_for_a_plan_it_refuses(
    sandbox: str, checkout: Path, output_dir: Path, change: dict[str, Any], reason: str
) -> None:
    plan = {
        "commit": _git(checkout, "rev-parse", "HEAD"),
        "output_dir": str(output_dir),
        "base_url": sandbox,
        "runs": [{"name": "since-2026-12-01", "since": "2026-12-01"}],
    } | change

    done = _run(checkout, plan, output_dir)

    assert done.returncode == 2
    assert reason in done.stderr
    assert _started(checkout) is None
    assert not list(output_dir.iterdir())


def test_the_runner_starts_nothing_when_the_checkout_has_an_added_file(
    sandbox: str, checkout: Path, output_dir: Path
) -> None:
    added = checkout / "src" / "hostaway_cli" / "sitecustomize.py"
    added.write_text("", encoding="utf-8")
    plan = {
        "commit": _git(checkout, "rev-parse", "HEAD"),
        "output_dir": str(output_dir),
        "base_url": sandbox,
        "runs": [{"name": "since-2026-12-01", "since": "2026-12-01"}],
    }
    try:
        done = _run(checkout, plan, output_dir)
    finally:
        added.unlink()

    assert done.returncode == 2
    assert "changed or added" in done.stderr
    assert _started(checkout) is None
