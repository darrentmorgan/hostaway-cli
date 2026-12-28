"""Fix em dashes (U+2014) where agents write them, and fail on agent attribution (~/.agents/AGENTS.md).

An em dash is rewritten to a plain hyphen, never failed: in added lines of staged files
and in commit messages (git hooks), and in a PR title, description and Conversation
comments (the GitHub job). Attribution still fails: no Co-Authored-By trailer and no
"Generated with" line in a commit message, PR title or body, or PR comment. An agent
commit author can also become a co-author trailer on squash merge. A Claude-Session
trailer or bare session URL is fine.

With no command this reads the GitHub event named by GITHUB_EVENT_PATH. This one file is
what `install` copies into another repo, so it uses the standard library only.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from fnmatch import fnmatch
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
from typing import cast
from urllib.error import HTTPError
from urllib.request import Request, urlopen

EM_DASH = "\u2014"
EM_BYTES = EM_DASH.encode()
PAD = "[ \\t\u00a0\u2009\u200a\u202f]"
DASH_RUN = re.compile(f"({PAD}*){EM_DASH}(?:{PAD}*{EM_DASH})*({PAD}*)")
ATTRIBUTION = re.compile(r"\W*(?:co-authored-by:|generated with\b)", re.IGNORECASE)
ATTRIBUTION_FIX = 'delete this agent attribution line (Co-Authored-By or "Generated with"); a Claude-Session trailer is fine'

# Infinitary writes one of these lines into every story, and refuses to republish a story
# whose text, or whose change's title, someone else has edited.
STORY_LINES = ("Risk above low:", "Risk: low in every dimension.")

STATE = ".text-rules"
GENERATED_HEADER = re.compile(rb"@generated|auto-?generated|automatically generated|do not edit", re.IGNORECASE)
GENERATED_HEADER_LINES = 5

COMMIT_HOW = ("reword the commit (git commit --amend for the last one; for older ones, "
              'git reset --soft "$(git merge-base origin/main HEAD)" and commit again), then git push --force-with-lease')
PR_HOW = "edit it with gh pr edit --title or --body-file; the edit starts a new check"
COMMENT_HOW = "edit the PR comment to start a new Actions run"
AUTHOR_HOW = ('on the PR branch, use your own Git identity and run git commit --amend --no-edit --reset-author '
              '(for older commits, mark them for edit with git rebase -i "$(git merge-base origin/main HEAD)" '
              'and git rebase --continue after each amend), then git push --force-with-lease')

# Observed on the source commits of PRs #842 and #860. Match the email, not a display name.
AGENT_AUTHOR_EMAILS = {"noreply@anthropic.com"}
# A sandboxed worker (pstack-sandbox@localhost) has no real identity, so GitHub squash merges add it as a co-author.
LOCAL_AUTHOR = re.compile(r".+@localhost", re.IGNORECASE)


@dataclass(frozen=True)
class Text:
    where: str
    body: str
    how: str = ""


def _dash(match: re.Match[str]) -> str:
    text = match.string
    starts = match.start() == 0 or text[match.start() - 1] in "\r\n"
    ends = match.end() == len(text) or text[match.end()] in "\r\n"
    lead = match[1] if starts else " "
    # At a line end the original trailing spaces stay: two of them are a Markdown line break.
    tail = match[2] if ends else " "
    return f"{lead}-{tail}"


def fix_text(text: str) -> str:
    """Each run of em dashes becomes one plain hyphen with a space each side; nothing else changes."""
    return DASH_RUN.sub(_dash, text)


def holds_story(text: str) -> bool:
    return any(line in text for line in STORY_LINES)


# Git


def git_bytes(root: Path, *args: str, stdin: bytes | None = None, env: dict[str, str] | None = None) -> bytes:
    return subprocess.run(["git", "--literal-pathspecs", "-C", str(root), *args], input=stdin, capture_output=True,
                          check=True, env=env).stdout


def git(root: Path, *args: str) -> str:
    return git_bytes(root, *args).decode("utf-8", errors="replace")


def git_value(root: Path, *args: str) -> str:
    """The output of a git command that exits non-zero when there is nothing to say."""
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


# What the fixer never touches


def exempt_globs(root: Path) -> list[str]:
    path = root / STATE / "exempt"
    if not path.is_file():
        return []
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


class Skips:
    """Changelogs, vendored and generated files, and the repo's own exempt globs."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.globs = exempt_globs(root)
        listed = git_value(root, "ls-files", "-z", "--", "*VENDORED.md").split("\0")
        self.vendored = tuple(f"{PurePosixPath(name).parent}/" for name in listed
                              if name and PurePosixPath(name).name == "VENDORED.md" and "/" in name)

    def path(self, name: str) -> bool:
        if PurePosixPath(name).name == "CHANGELOG.md" or name.startswith(self.vendored):
            return True
        if any(fnmatch(name, glob) or (glob.endswith("/") and name.startswith(glob)) for glob in self.globs):
            return True
        marks = git_value(self.root, "check-attr", "linguist-generated", "linguist-vendored", "--", name)
        return any(line.endswith((": set", ": true")) for line in marks.splitlines())


def untouchable(data: bytes) -> bool:
    """Binary, not UTF-8, or marked generated in its first lines."""
    if b"\0" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    head = b"\n".join(data.split(b"\n", GENERATED_HEADER_LINES)[:GENERATED_HEADER_LINES])
    return bool(GENERATED_HEADER.search(head))


# Hooks


def fix_line(line: bytes) -> bytes:
    return fix_text(line.decode("utf-8", errors="surrogateescape")).encode("utf-8", errors="surrogateescape")


def added_lines(root: Path, paths: tuple[str, ...], against: str | None = None) -> set[int]:
    """The line numbers, in the staged file, of the lines the index adds."""
    diff = git_bytes(root, "diff", "--cached", "-U0", "-M", "--no-ext-diff", "--no-textconv", "--no-color",
                     *([against] if against else []), "--", *paths)
    found: set[int] = set()
    for line in diff.split(b"\n"):
        if match := re.match(rb"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line):
            start, count = int(match[1]), int(match[2] or 1)
            found.update(range(start, start + count))
    return found


def staged(root: Path) -> Iterator[tuple[str, ...]]:
    """(path,) of each added or changed staged file, or (old, new) of a renamed one."""
    fields = iter(git(root, "diff", "--cached", "--name-status", "-z", "-M", "--diff-filter=AMR").split("\0"))
    for status in fields:
        if status:
            yield (next(fields), next(fields)) if status.startswith("R") else (next(fields),)


def index_entry(root: Path, name: str, env: dict[str, str] | None = None) -> tuple[str, str] | None:
    entry = git_bytes(root, "ls-files", "-s", "-z", "--", name, env=env).decode("utf-8", errors="replace")
    fields = entry.split("\t", 1)[0].split()
    return (fields[0], fields[1]) if len(fields) == 3 and fields[2] == "0" else None


def fix_worktree(path: Path, staged_lines: list[bytes], numbers: list[int]) -> None:
    """Fix the same lines in the work tree. A line with an unstaged edit is not the same line, so it stays."""
    if path.is_symlink() or not path.is_file():
        return
    lines = path.read_bytes().split(b"\n")
    matcher = SequenceMatcher(None, [line.rstrip(b"\r") for line in staged_lines],
                              [line.rstrip(b"\r") for line in lines], autojunk=False)
    where = {block.a + step: block.b + step for block in matcher.get_matching_blocks() for step in range(block.size)}
    changed = False
    for number in numbers:
        if (at := where.get(number - 1)) is not None:
            fixed = fix_line(lines[at])
            changed |= fixed != lines[at]
            lines[at] = fixed
    if changed:
        path.write_bytes(b"\n".join(lines))


def fix_staged(root: Path) -> list[str]:
    """Rewrite the em dashes on added lines of staged text files, in the index and the work tree."""
    skips = Skips(root)
    merging = git_value(root, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    # `git commit <paths>` runs the hook on a temporary index and keeps the real one in index.lock.
    index = os.environ.get("GIT_INDEX_FILE", "")
    real = None
    if Path(index).name.startswith("next-index-"):
        real = {**os.environ, "GIT_INDEX_FILE": str(Path(index).with_name("index.lock"))}
    done: list[str] = []
    for paths in staged(root):
        name = paths[-1]
        entry = index_entry(root, name)
        if not entry or not entry[0].startswith("100"):
            continue
        mode, sha = entry
        data = git_bytes(root, "cat-file", "blob", sha)
        if EM_BYTES not in data or untouchable(data) or skips.path(name):
            continue
        added = added_lines(root, paths)
        if merging:
            # A line the other side already holds is not one this change adds.
            added &= added_lines(root, paths, merging)
        lines = data.split(b"\n")
        numbers = [number for number in sorted(added) if EM_BYTES in lines[number - 1]]
        if not numbers:
            continue
        fixed = list(lines)
        for number in numbers:
            fixed[number - 1] = fix_line(lines[number - 1])
        new = git_bytes(root, "hash-object", "-w", "--no-filters", "--stdin", stdin=b"\n".join(fixed)).decode().strip()
        fix_worktree(root / name, lines, numbers)
        git_bytes(root, "update-index", "--cacheinfo", f"{mode},{new},{name}")
        if real and index_entry(root, name, real) == entry:
            git_bytes(root, "update-index", "--cacheinfo", f"{mode},{new},{name}", env=real)
        done.append(f"{name}: {len(numbers)} line(s)")
    return done


def fix_message(path: Path) -> bool:
    data = path.read_bytes()
    fixed = fix_line(data)
    if fixed != data:
        path.write_bytes(fixed)
    return fixed != data


# Attribution, for the repo's own check


def commit_problems(root: Path, base: str) -> Iterator[str]:
    # A PR's base SHA can predate main's tip; commits already on main are not the PR's to fix.
    on_main = bool(git_value(root, "rev-parse", "-q", "--verify", "refs/remotes/origin/main"))
    log = git(root, "log", "-z", "--format=%H%n%ae%n%B", f"{base}..HEAD", *(["--not", "origin/main"] if on_main else []))
    for entry in filter(None, log.split("\0")):
        sha, email, message = entry.split("\n", 2)
        subject = message.partition("\n")[0]
        where = f"commit {sha[:12]} ({subject})"
        if email.lower() in AGENT_AUTHOR_EMAILS or LOCAL_AUTHOR.fullmatch(email):
            yield f"{where}: agent author {email}; squash merge can add a co-author trailer; {AUTHOR_HOW}."
        yield from breaks(Text(where, message, COMMIT_HOW))


def breaks(text: Text) -> Iterator[str]:
    how = f"; {text.how}." if text.how else "."
    for number, line in enumerate(text.body.splitlines(), 1):
        if ATTRIBUTION.match(line):
            yield f"{text.where}:{number}: {ATTRIBUTION_FIX}{how}"


def github_object(value: object) -> dict[str, object]:
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def read_event(path: str | Path) -> dict[str, object]:
    event = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(event, dict):
        raise ValueError("expected a GitHub event object")
    return cast("dict[str, object]", event)


def pull_request(event: dict[str, object]) -> Iterator[Text]:
    pr = github_object(event.get("pull_request"))
    for field in ("title", "body"):
        body = pr.get(field)
        if isinstance(body, str) and body:
            yield Text(f"PR {field}", body, PR_HOW)


def pr_problems(event: dict[str, object]) -> list[str]:
    return [line for text in pull_request(event) for line in breaks(text)]


def problems(root: Path, base: str, event_path: str | Path | None = None) -> list[str]:
    event = read_event(event_path) if event_path else {}
    return [*commit_problems(root, base), *pr_problems(event)]


# The GitHub job


class CannotError(Exception):
    """Why the job could not do its work."""


def api(method: str, path: str, payload: dict[str, str] | None = None) -> object:
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    if not base.startswith(("https://", "http://")):
        raise CannotError(f"GITHUB_API_URL is not a web address: {base}")
    request = Request(base + path, method=method,  # noqa: S310 - the scheme is checked above
                      data=json.dumps(payload).encode() if payload is not None else None,
                      headers={"Accept": "application/vnd.github+json",
                               "Authorization": f"Bearer {os.environ.get('GITHUB_TOKEN', '')}",
                               "X-GitHub-Api-Version": "2022-11-28"})
    # A disconnected PATCH may already have applied the edit.
    retry = method == "GET"
    try:
        while True:
            try:
                with urlopen(request, timeout=30) as response:  # noqa: S310
                    return json.load(response)
            except ConnectionResetError:
                if not retry:
                    raise
                retry = False
    except HTTPError as exc:
        try:
            message = str(github_object(json.load(exc)).get("message", ""))
        except (OSError, HTTPException, ValueError):
            message = ""
        raise CannotError(f"GitHub answered {exc.code} {message}".strip()) from exc
    except (OSError, HTTPException, ValueError) as exc:
        raise CannotError(f"GitHub could not be reached: {exc}") from exc


def write(path: str, changes: dict[str, str], what: str) -> None:
    try:
        api("PATCH", path, changes)
    except CannotError as exc:
        raise CannotError(
            f"could not rewrite the em dashes in {what}: {exc}. The job's token needs 'pull-requests: write'.",
        ) from exc
    print(f"text-rules: rewrote em dashes in {what}.")


def left_alone(what: str) -> None:
    print(f"::notice::text-rules left {what} alone: it holds an Infinitary story, which only the app may edit.")


def writable_pr(event: dict[str, object], pr: dict[str, object]) -> bool:
    base = github_object(event.get("repository")).get("full_name")
    head = github_object(pr.get("head"))
    # GITHUB_REPOSITORY can locate the PR for reads, but cannot establish its origin.
    if not isinstance(base, str) or not base or github_object(head.get("repo")).get("full_name") != base:
        return False
    sender = github_object(event.get("sender")).get("login")
    author = github_object(pr.get("user")).get("login")
    return "dependabot[bot]" not in (os.environ.get("GITHUB_ACTOR"), sender, author)


def fix_pull_request(repo: str, number: int, *, writable: bool) -> list[str]:
    # Read it now, not from the event: a rerun or a later edit makes the payload old.
    pr = github_object(api("GET", f"/repos/{repo}/pulls/{number}"))
    texts = {field: value for field in ("title", "body") if isinstance(value := pr.get(field), str)}
    changes = {field: fix_text(value) for field, value in texts.items() if fix_text(value) != value}
    if changes and holds_story(texts.get("body", "")):
        left_alone("the PR title and description")
    elif changes and not writable:
        print("::notice::text-rules cannot rewrite this read-only PR. Replace em dashes in the title or description.")
    elif changes:
        write(f"/repos/{repo}/pulls/{number}", changes, "the PR " + " and ".join(
            "description" if field == "body" else field for field in changes))
    return [line for field, value in texts.items() for line in breaks(Text(f"PR {field}", value, PR_HOW))]


def fix_comment(repo: str, comment: int) -> list[str]:
    current = github_object(api("GET", f"/repos/{repo}/issues/comments/{comment}"))
    body = current.get("body")
    if not isinstance(body, str):
        raise CannotError(f"comment {comment} has no body to read")
    if fix_text(body) != body:
        if holds_story(body):
            left_alone(f"PR comment #{comment}")
        else:
            write(f"/repos/{repo}/issues/comments/{comment}", {"body": fix_text(body)}, f"PR comment #{comment}")
    return list(breaks(Text(f"PR comment #{comment}", body, COMMENT_HOW)))


def patch_dashes(patch: str) -> Iterator[int]:
    number = 0
    for line in patch.split("\n"):
        if hunk := re.match(r"@@ -\S+ \+(\d+)", line):
            number = int(hunk[1])
        elif not line.startswith(("-", "\\")):
            if line.startswith("+") and EM_DASH in line:
                yield number
            number += 1


def warn_files(repo: str, number: int, root: Path) -> None:
    """Annotate em dashes on the file lines the PR adds. The hooks fix these; the job never fails for one."""
    skips = Skips(root)
    try:
        for page in range(1, 31):  # GitHub lists at most 3,000 files.
            files = api("GET", f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}")
            if not isinstance(files, list):
                raise CannotError("the file list was not a list")
            for entry in map(github_object, cast("list[object]", files)):
                name, patch = entry.get("filename"), entry.get("patch")
                if not isinstance(name, str) or not isinstance(patch, str) or skips.path(name):
                    continue
                escaped = name.replace("%", "%25").replace(":", "%3A").replace(",", "%2C")
                for line in patch_dashes(patch):
                    print(f"::warning file={escaped},line={line}::Em dash on an added line; use a plain hyphen.")
            if len(cast("list[object]", files)) < 100:
                return
    except CannotError as exc:
        print(f"::warning::text-rules could not list the changed files: {exc}")


def run_event() -> int:
    name = os.environ.get("GITHUB_EVENT_NAME", "")
    path = os.environ.get("GITHUB_EVENT_PATH")
    if name not in ("pull_request", "pull_request_target", "issue_comment") or not path:
        print("Text rules needs a pull_request or issue_comment GitHub event file.", file=sys.stderr)
        return 2
    try:
        event = read_event(path)
    except (OSError, ValueError):
        print("Could not read the GitHub event file.", file=sys.stderr)
        return 2
    repo = github_object(event.get("repository")).get("full_name") or os.environ.get("GITHUB_REPOSITORY", "")
    issue = github_object(event.get("issue"))
    if name == "issue_comment" and "pull_request" not in issue:
        return 0
    key = github_object(event.get("comment" if name == "issue_comment" else "pull_request"))
    number = key.get("id" if name == "issue_comment" else "number")
    if not isinstance(repo, str) or not repo or not isinstance(number, int):
        print("The GitHub event names no repository or no pull request.", file=sys.stderr)
        return 2
    try:
        if name == "issue_comment":
            found = fix_comment(repo, number)
        else:
            warn_files(repo, number, Path.cwd())
            found = fix_pull_request(repo, number, writable=writable_pr(event, key))
    except CannotError as exc:
        print(f"::error::text-rules {exc}")
        return 1
    for problem in found:
        print(problem)
    return int(bool(found))


# Install into another repo

WORKFLOW = """\
# Written by text_rules.py install (darrentmorgan/personal-agent-skills); --update rewrites it.
# Em dashes in PR text are rewritten to plain hyphens. Only agent attribution fails.
name: Text rules

on:
  pull_request:
    types: [opened, synchronize, reopened, edited]
  issue_comment:
    types: [created, edited]

permissions:
  contents: read
  pull-requests: write

jobs:
  text-rules:
    if: ${{{{ github.event_name != 'issue_comment' || github.event.issue.pull_request }}}}
    runs-on: ${{{{ vars.CI_RUNNER_JSON && fromJSON(vars.CI_RUNNER_JSON) || 'ubuntu-latest' }}}}
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
{ref}          persist-credentials: false
      - run: python3 -I .text-rules/text_rules.py
        env:
          GITHUB_TOKEN: ${{{{ github.token }}}}
"""
# Qualify the branch so a tag of the same name cannot supply the public fixer.
DEFAULT_BRANCH_REF = "          ref: refs/heads/${{ github.event.repository.default_branch }}\n"
EXEMPT_HEADER = "# Paths the em dash fixer never changes, one glob per line, such as docs/captured/*.md\n"

HOOKS = {"pre-commit": "fix-staged", "commit-msg": 'fix-message "$1"'}
HOOK_MARK = "text_rules.py"
SHELL_SHEBANG = re.compile(r"#!\s*(?:\S*/)?(?:env\s+)?(?:ba|z|da)?sh\b")


def hook_lines(command: str) -> str:
    return ('text_rules="$(git rev-parse --show-toplevel)/.text-rules/text_rules.py"\n'
            f'if [ -f "$text_rules" ]; then python3 -I "$text_rules" {command} || '
            'echo "text-rules: could not fix; the commit goes on" >&2; fi\n')


def chain_hook(path: Path, command: str) -> None:
    """Write the hook, or run the fixer first in the one already there."""
    header = "# Written by text_rules.py install: rewrites em dashes, and never blocks a commit.\n"
    lines = hook_lines(command)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        path.write_text(f"#!/bin/sh\n{header}{lines}", encoding="utf-8")
    else:
        old = path.read_text(encoding="utf-8", errors="surrogateescape")
        if HOOK_MARK in old:
            return
        first, newline, rest = old.partition("\n")
        if not first.startswith("#!"):
            path.write_text(lines + old, encoding="utf-8", errors="surrogateescape")
        elif SHELL_SHEBANG.match(first):
            path.write_text(first + (newline or "\n") + lines + rest, encoding="utf-8", errors="surrogateescape")
        else:
            path.rename(path.with_name(f"{path.name}.local"))
            path.write_text(f'#!/bin/sh\n{header}{lines}exec "$(dirname "$0")/{path.name}.local" "$@"\n',
                            encoding="utf-8")
    path.chmod(0o755)


def install_hooks(repo: Path) -> None:
    configured = git_value(repo, "config", "--get", "core.hooksPath")
    local = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()) / "hooks"
    active = local.is_dir() and any(p.is_file() and not p.name.endswith(".sample") for p in local.iterdir())
    folder = repo / ".githooks"
    if (repo / ".husky").is_dir():
        folder = repo / ".husky"
    elif configured and (repo / configured).resolve().is_relative_to(repo.resolve()):
        folder = repo / configured
    for name, command in HOOKS.items():
        chain_hook(folder / name, command)
    print(f"text-rules: pre-commit and commit-msg in {folder} run the fixer.")
    if configured:
        print(f"text-rules: core.hooksPath is already {configured}; left as it is.")
        if folder.name != ".husky" and folder != repo / configured:
            print(f"text-rules: warning: {configured} is outside the repo, so these hooks do not run in this clone.")
    elif active:
        # Setting core.hooksPath would switch off the hooks already in .git/hooks.
        for name, command in HOOKS.items():
            chain_hook(local / name, command)
        print(f"text-rules: {local} holds hooks, so core.hooksPath is left unset and the fixer runs from there too.")
    else:
        # Husky, once its packages are installed, points git at .husky/_, which runs these same files.
        git(repo, "config", "core.hooksPath", folder.name)
        print(f"text-rules: set core.hooksPath to {folder.name}.")


def is_public(repo: Path) -> bool | None:
    if not shutil.which("gh"):
        return None
    done = subprocess.run(["gh", "repo", "view", "--json", "isPrivate"], cwd=repo, capture_output=True, text=True,
                          check=False)
    if done.returncode:
        return None
    return not json.loads(done.stdout)["isPrivate"]


def install(target: Path, *, update: bool, allow_dirty: bool, public: bool | None, hooks_only: bool) -> int:
    repo = Path(git(target, "rev-parse", "--show-toplevel").strip())
    if not allow_dirty and git(repo, "status", "--porcelain", "--untracked-files=no").strip():
        print(f"text-rules: {repo} has uncommitted changes. Commit or stash them, or pass --allow-dirty.")
        return 2
    copy = repo / STATE / "text_rules.py"
    if update and not copy.is_file():
        print(f"text-rules: {copy} is not there to update. Run install without --update.")
        return 2
    workflow = repo / ".github/workflows/text-rules.yml"
    # An update never adds the job: a repo without it was installed for the hooks alone.
    hooks_only = hooks_only or (update and not workflow.is_file())
    if not hooks_only and public is None:
        public = is_public(repo)
    if not hooks_only and public is None:
        print("text-rules: could not read whether the repo is public (gh repo view); pass --public or --private.")
        return 2
    copy.parent.mkdir(exist_ok=True)
    if Path(__file__).resolve() != copy.resolve():
        shutil.copyfile(Path(__file__), copy)
    if not (repo / STATE / "exempt").is_file():
        (repo / STATE / "exempt").write_text(EXEMPT_HEADER, encoding="utf-8")
    if hooks_only:
        print(f"text-rules: wrote {copy.relative_to(repo)}. Hooks only: no workflow written.")
    else:
        workflow.parent.mkdir(parents=True, exist_ok=True)
        workflow.write_text(WORKFLOW.format(ref=DEFAULT_BRANCH_REF if public else ""), encoding="utf-8")
        print(f"text-rules: wrote {copy.relative_to(repo)} and {workflow.relative_to(repo)}.")
    install_hooks(repo)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("fix-staged", help="pre-commit: fix added lines of staged text files, index and work tree")
    message = commands.add_parser("fix-message", help="commit-msg: rewrite the message file in place")
    message.add_argument("file", type=Path)
    setup = commands.add_parser("install", help="copy the fixer, hooks and workflow into a repo")
    setup.add_argument("target", type=Path)
    setup.add_argument("--update", action="store_true", help="refresh an install already there; adds no workflow where none is")
    setup.add_argument("--allow-dirty", action="store_true", help="run even with uncommitted changes")
    seen = setup.add_mutually_exclusive_group()
    seen.add_argument("--public", action="store_true", dest="public", default=None)
    seen.add_argument("--private", action="store_false", dest="public")
    seen.add_argument("--hooks-only", action="store_true", help="copy the fixer and hooks, and no workflow")
    args = parser.parse_args(argv)
    if args.command == "install":
        return install(args.target, update=args.update, allow_dirty=args.allow_dirty, public=args.public,
                       hooks_only=args.hooks_only)
    if args.command == "fix-message":
        fix_message(args.file)
        return 0
    if args.command == "fix-staged":
        for line in fix_staged(Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())):
            print(f"text-rules: rewrote em dashes in {line}", file=sys.stderr)
        return 0
    return run_event()


if __name__ == "__main__":
    sys.exit(main())
