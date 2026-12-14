"""Run ``hsctl reservations-created`` against a real account with keys handed in by a secret store.

    /usr/bin/python3 -I scripts/live/run_reservations_read.py PLAN.json

For a secret store that can start one program with a secret in that program's own
environment, so a real key never sits in a shell. The account ID and secret arrive in
this process's environment as ``HOSTAWAY_ACCOUNT_ID`` and ``HOSTAWAY_SECRET_KEY``. They
leave it only on hsctl's standard input, through ``--credentials-stdin``: never in its
arguments or environment, never printed, never written to a file.

What runs is fixed here, not in the plan. The plan is data, a JSON object:

    {"commit": "<full commit id of this checkout>",
     "output_dir": "<existing folder outside this checkout>",
     "runs": [{"name": "since-2027-01-01", "since": "2027-01-01"}]}

with an optional ``"base_url"`` that may only name a loopback stand-in such as
``scripts/demo/fake_hostaway.py``. Run names are unique and never ``receipt``. Each run is
``hsctl --credentials-stdin reservations-created --since SINCE --json``, a read; nothing
else can be asked for.

Before any key is used, the checkout this file sits in must be at the planned commit
with nothing changed or added, and its ``.venv`` (built with ``uv sync --locked``) must
import ``hostaway_cli`` from this checkout's ``src`` under ``python -I``. Each run starts
the CLI through that same interpreter and flag, never a script in ``.venv/bin``, so the
code that touches a key is the code that was reviewed at that commit.

Each run's standard output, which holds safe reservation fields only, is written to
``OUTPUT_DIR/NAME.json`` and its standard error to ``NAME.stderr.txt``, unless either
holds a key; ``receipt.json`` records every run.

Exit status: 0 when every run exited 0, 1 when one did not or printed a key, 2 when the
plan or the checkout was refused and nothing ran. Runs under the system Python 3.9.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, NoReturn

GIT = "/usr/bin/git"
CHECKOUT = Path(__file__).resolve().parents[2]
VENV_PYTHON = CHECKOUT / ".venv" / "bin" / "python"
PLAN_KEYS = {"commit", "output_dir", "runs", "base_url"}
COMMIT = re.compile(r"[0-9a-f]{40}")
RUN_NAME = re.compile(r"[a-z0-9-]{1,40}")
LOOPBACK = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}/v1")
MOST_RUNS = 4
RUN_TIMEOUT_SECONDS = 300
# The receipt's own name, which a run's output files must never take.
RECEIPT = "receipt"
# hsctl's entry point, run as ``python -I -c HSCTL ARGS``: the interpreter check_checkout
# verified imports hostaway_cli from this checkout, and -I keeps the environment, the
# user's site folder and the working directory off its import path.
HSCTL = "import sys; from hostaway_cli.cli import app; sys.exit(app(prog_name='hsctl'))"


def refuse(reason: str) -> NoReturn:
    sys.stderr.write(f"refused: {reason}\n")
    sys.exit(2)


def git(*args: str) -> str:
    try:
        return subprocess.run(
            [GIT, "-C", str(CHECKOUT), *args], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        refuse(f"git could not read this checkout ({args[0]})")


def checked_plan(path: Path) -> dict[str, Any]:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        refuse("the plan file is missing or is not JSON")
    if not isinstance(plan, dict) or not {"commit", "output_dir", "runs"} <= set(plan) <= PLAN_KEYS:
        refuse("the plan is commit, output_dir, runs and an optional base_url")
    if not isinstance(plan["commit"], str) or not COMMIT.fullmatch(plan["commit"]):
        refuse("commit must be a full commit id")
    output_dir = Path(str(plan["output_dir"]))
    if not output_dir.is_absolute() or not output_dir.is_dir():
        refuse("output_dir must be an existing absolute folder")
    if output_dir.resolve() == CHECKOUT or CHECKOUT in output_dir.resolve().parents:
        refuse("output_dir must be outside this checkout")
    base_url = plan.get("base_url")
    if base_url is not None and not (isinstance(base_url, str) and LOOPBACK.fullmatch(base_url)):
        refuse("base_url may only name a loopback stand-in")
    runs = plan["runs"]
    if not isinstance(runs, list) or not 1 <= len(runs) <= MOST_RUNS:
        refuse(f"runs must list one to {MOST_RUNS} runs")
    names: set[str] = set()
    for run in runs:
        if not isinstance(run, dict) or set(run) != {"name", "since"}:
            refuse("each run is a name and a since")
        if not isinstance(run["name"], str) or not RUN_NAME.fullmatch(run["name"]):
            refuse("a run name is lowercase letters, digits and hyphens")
        if run["name"] in names or run["name"] == RECEIPT:
            refuse(f"run names must be unique and never {RECEIPT}")
        names.add(run["name"])
        try:
            datetime.datetime.fromisoformat(run["since"])
        except (TypeError, ValueError):
            refuse("since must be an ISO date or date-time")
    return plan


def check_checkout(commit: str) -> None:
    if git("rev-parse", "HEAD") != commit:
        refuse("this checkout is not at the planned commit")
    if git("status", "--porcelain", "--untracked-files=all"):
        refuse("this checkout has changed or added files")
    try:
        imported = subprocess.run(
            [str(VENV_PYTHON), "-I", "-c", "import hostaway_cli; print(hostaway_cli.__file__)"],
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin"},
        )
    except OSError:
        refuse("this checkout has no .venv python")
    where = imported.stdout.strip()
    if (
        imported.returncode != 0
        or not where
        or (CHECKOUT / "src") not in Path(where).resolve().parents
    ):
        refuse("the .venv does not import hostaway_cli from this checkout")


def main() -> None:
    if len(sys.argv) != 2:
        refuse("usage: run_reservations_read.py PLAN.json")
    plan = checked_plan(Path(sys.argv[1]))
    check_checkout(plan["commit"])
    account_id = os.environ.get("HOSTAWAY_ACCOUNT_ID", "")
    secret_key = os.environ.get("HOSTAWAY_SECRET_KEY", "")
    if not account_id or not secret_key:
        refuse("HOSTAWAY_ACCOUNT_ID and HOSTAWAY_SECRET_KEY were not handed in")
    keys = json.dumps({"account_id": account_id, "secret_key": secret_key})
    output_dir = Path(plan["output_dir"])
    # hsctl gets no variable of this process: its keys come on stdin, and without
    # HOSTAWAY_API_BASE_URL it can only reach Hostaway itself.
    child_env = {"PATH": "/usr/bin:/bin", "HOME": str(output_dir), "PYTHONIOENCODING": "utf-8"}
    if plan.get("base_url") is not None:
        child_env["HOSTAWAY_API_BASE_URL"] = plan["base_url"]

    receipt: dict[str, Any] = {"commit": plan["commit"], "runs": []}
    for run in plan["runs"]:
        done = subprocess.run(
            [
                str(VENV_PYTHON),
                "-I",
                "-c",
                HSCTL,
                "--credentials-stdin",
                "reservations-created",
                "--since",
                run["since"],
                "--json",
            ],
            input=keys,
            capture_output=True,
            encoding="utf-8",
            env=child_env,
            cwd=str(output_dir),
            timeout=RUN_TIMEOUT_SECONDS,
        )
        printed_key = any(
            key in done.stdout or key in done.stderr for key in (account_id, secret_key)
        )
        entry: dict[str, Any] = {
            "name": run["name"],
            "since": run["since"],
            "exit": done.returncode,
            "printed_key": printed_key,
        }
        if not printed_key:
            (output_dir / f"{run['name']}.json").write_text(done.stdout, encoding="utf-8")
            (output_dir / f"{run['name']}.stderr.txt").write_text(done.stderr, encoding="utf-8")
            entry["stdout_sha256"] = hashlib.sha256(done.stdout.encode()).hexdigest()
        receipt["runs"].append(entry)
    (output_dir / f"{RECEIPT}.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    failed = [entry for entry in receipt["runs"] if entry["exit"] != 0 or entry["printed_key"]]
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
