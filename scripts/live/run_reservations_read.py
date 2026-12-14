"""Run ``hsctl reservations-created`` against a real account with keys handed in by a secret store.

    /usr/bin/python3 -I scripts/live/run_reservations_read.py PLAN.json

For a secret store that can start one program with a secret in that program's own
environment, so a real key never sits in a shell. The account ID and secret arrive in
this process's environment as ``HOSTAWAY_ACCOUNT_ID`` and ``HOSTAWAY_SECRET_KEY``. They
leave it only on hsctl's standard input, through ``--credentials-stdin``: never in its
arguments or environment, never printed, never written to a file.

What runs is fixed here, not in the plan. The plan is data, a JSON object:

    {"checkout": "<absolute path of a hostaway-cli checkout>",
     "commit": "<full commit id it must be at>",
     "output_dir": "<existing folder outside that checkout>",
     "runs": [{"name": "since-2027-01-01", "since": "2027-01-01"}]}

with an optional ``"base_url"`` that may only name a loopback stand-in such as
``scripts/demo/fake_hostaway.py``. Run names are unique and never ``receipt``. Each run is
``hsctl --credentials-stdin reservations-created --since SINCE --json``, a read; nothing
else can be asked for.

Before any key is used, the planned checkout must be at the planned commit with nothing
changed or added, this file must be byte for byte that checkout's own
``scripts/live/run_reservations_read.py``, and its ``.venv`` (built with ``uv sync
--locked``) must import ``hostaway_cli`` from its ``src`` under ``python -I``. Each run
starts the CLI through that same interpreter and flag, never a script in ``.venv/bin``,
so the code that touches a key is the code that was reviewed at that commit. The
checkout comes from the plan, not from where this file is, because a secret store may
start a private copy of it from a folder of its own.

Each run's standard output, which holds safe reservation fields only, is written to
``OUTPUT_DIR/NAME.json`` and its standard error to ``NAME.stderr.txt``, with the account
ID replaced by ``(account)`` wherever it appears: Hostaway's Airbnb reservation IDs
begin with it. Neither is written when either holds the secret key. ``receipt.json``
records every run, with how many times the account ID was replaced.

Exit status: 0 when every run exited 0, 1 when one did not or printed the secret key, 2
when the plan or the checkout was refused and nothing ran. Runs under the system Python
3.9.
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
RUNNER = Path("scripts") / "live" / "run_reservations_read.py"
VENV_PYTHON = Path(".venv") / "bin" / "python"
PLAN_KEYS = {"checkout", "commit", "output_dir", "runs", "base_url"}
COMMIT = re.compile(r"[0-9a-f]{40}")
RUN_NAME = re.compile(r"[a-z0-9-]{1,40}")
LOOPBACK = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}/v1")
MOST_RUNS = 4
RUN_TIMEOUT_SECONDS = 300
# The receipt's own name, which a run's output files must never take.
RECEIPT = "receipt"
ACCOUNT_MASK = "(account)"
# hsctl's entry point, run as ``python -I -c HSCTL ARGS``: the interpreter check_checkout
# verified imports hostaway_cli from the checkout, and -I keeps the environment, the
# user's site folder and the working directory off its import path.
HSCTL = "import sys; from hostaway_cli.cli import app; sys.exit(app(prog_name='hsctl'))"


def refuse(reason: str) -> NoReturn:
    sys.stderr.write(f"refused: {reason}\n")
    sys.exit(2)


def git(checkout: Path, *args: str) -> str:
    # git gets no variable of this process, so neither git nor a program the checkout's
    # own git config makes it start, such as an fsmonitor hook, is handed a key.
    try:
        return subprocess.run(
            [GIT, "-C", str(checkout), *args],
            capture_output=True,
            text=True,
            check=True,
            env={"PATH": "/usr/bin:/bin"},
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        refuse(f"git could not read the checkout ({args[0]})")


def checked_plan(path: Path) -> dict[str, Any]:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        refuse("the plan file is missing or is not JSON")
    if not isinstance(plan, dict) or not PLAN_KEYS - {"base_url"} <= set(plan) <= PLAN_KEYS:
        refuse("the plan is checkout, commit, output_dir, runs and an optional base_url")
    checkout = Path(str(plan["checkout"]))
    if not checkout.is_absolute() or not checkout.is_dir():
        refuse("checkout must be an existing absolute folder")
    if not isinstance(plan["commit"], str) or not COMMIT.fullmatch(plan["commit"]):
        refuse("commit must be a full commit id")
    output_dir = Path(str(plan["output_dir"]))
    if not output_dir.is_absolute() or not output_dir.is_dir():
        refuse("output_dir must be an existing absolute folder")
    if (
        output_dir.resolve() == checkout.resolve()
        or checkout.resolve() in output_dir.resolve().parents
    ):
        refuse("output_dir must be outside the checkout")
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


def check_checkout(checkout: Path, commit: str) -> None:
    # A folder git ignores, such as build/, inside a clean checkout passes the commit and
    # status checks while holding files no commit has.
    top = git(checkout, "rev-parse", "--show-toplevel")
    if not top or Path(top).resolve() != checkout:
        refuse("checkout must be the top folder of a git checkout")
    if git(checkout, "rev-parse", "HEAD") != commit:
        refuse("the checkout is not at the planned commit")
    if git(checkout, "status", "--porcelain", "--untracked-files=all"):
        refuse("the checkout has changed or added files")
    try:
        same_runner = Path(__file__).read_bytes() == (checkout / RUNNER).read_bytes()
    except OSError:
        same_runner = False
    if not same_runner:
        refuse(f"this runner is not the checkout's own {RUNNER}")
    try:
        imported = subprocess.run(
            [
                str(checkout / VENV_PYTHON),
                "-I",
                "-c",
                "import hostaway_cli; print(hostaway_cli.__file__)",
            ],
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin"},
        )
    except OSError:
        refuse("the checkout has no .venv python")
    where = imported.stdout.strip()
    if (
        imported.returncode != 0
        or not where
        or (checkout / "src") not in Path(where).resolve().parents
    ):
        refuse("the .venv does not import hostaway_cli from the checkout")


def masked(text: str, account_id: str) -> str:
    """``text`` with ``account_id`` replaced by ACCOUNT_MASK, still JSON if it was JSON.

    A plain replacement inside a JSON number would leave text no JSON reader takes, so
    JSON output is masked value by value, a number that holds the ID becoming a string.
    """
    if account_id not in text:
        return text
    try:
        document = json.loads(text)
    except ValueError:
        return text.replace(account_id, ACCOUNT_MASK)
    return json.dumps(_masked_value(document, account_id), ensure_ascii=False, indent=2) + "\n"


def _masked_value(value: Any, account_id: str) -> Any:
    if isinstance(value, dict):
        return {
            _masked_value(key, account_id): _masked_value(item, account_id)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_masked_value(item, account_id) for item in value]
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return value
    return str(value).replace(account_id, ACCOUNT_MASK) if account_id in str(value) else value


def main() -> None:
    if len(sys.argv) != 2:
        refuse("usage: run_reservations_read.py PLAN.json")
    plan = checked_plan(Path(sys.argv[1]))
    checkout = Path(plan["checkout"]).resolve()
    check_checkout(checkout, plan["commit"])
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
                str(checkout / VENV_PYTHON),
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
        withheld = secret_key in done.stdout or secret_key in done.stderr
        entry: dict[str, Any] = {
            "name": run["name"],
            "since": run["since"],
            "exit": done.returncode,
            "withheld": withheld,
            "account_id_masked": done.stdout.count(account_id) + done.stderr.count(account_id),
        }
        if not withheld:
            stdout = masked(done.stdout, account_id)
            stderr = masked(done.stderr, account_id)
            (output_dir / f"{run['name']}.json").write_text(stdout, encoding="utf-8")
            (output_dir / f"{run['name']}.stderr.txt").write_text(stderr, encoding="utf-8")
            entry["stdout_sha256"] = hashlib.sha256(stdout.encode()).hexdigest()
        receipt["runs"].append(entry)
    (output_dir / f"{RECEIPT}.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    failed = [entry for entry in receipt["runs"] if entry["exit"] != 0 or entry["withheld"]]
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
