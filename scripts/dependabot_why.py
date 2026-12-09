#!/usr/bin/env python3
"""Say on a Dependabot PR why it waits for the human (CHB-264). Stdlib only.

Human decision 2026-12-09: every Dependabot PR that needs the human carries a comment that says
why it could not be approved or merged without them.

Reasons, each read from live state on every run:
- code owner: a changed file has a code owner in the base branch's CODEOWNERS. The `main` ruleset
  requires the code owner's approval, and a GitHub App cannot give it (#252, `/.github/`);
- unknown update type: the guard of dependabot-auto-merge.yml and `update_risks` in
  check_supply_chain.py holds it (`dependencies:needs-human`);
- failing required check: a check the `main` ruleset requires failed on the head commit. With an
  unknown update type, `supply-chain` fails by design: the guard section already says so;
- auto-merge is off and no guard section says why: the App, the ruleset or the repository setting
  is missing, or a person turned it off. After the classify job, it is read from the PR itself.
The human's approval of the head ends the first two.

One comment per PR, found by MARKER and the author `github-actions[bot]`. A later run edits it.
When no reason is left, a run edits it to say so. A PR with no reason and no comment gets none.

Text from GitHub (file names, check names, dependency names) loses backticks, angle brackets and
control characters, so it cannot close a code span or forge the marker.

Two callers, both with the job token:
- dependabot-auto-merge.yml, after the classify job (`--classified`): GUARD_REASONS holds the
  guard's lines (empty when safe), SAFE and AUTO_MERGE what that job decided;
- dependabot-why.yml, after a required check's workflow finished (`--head-sha`): the guard's lines
  come from the hidden GUARD_DATA line of the last comment, if it was written for the same head,
  while the PR keeps `dependencies:needs-human`.
Both read CODEOWNERS from their checkout of main, the branch GitHub reads it from.

Usage: dependabot_why.py --repo OWNER/NAME --human LOGIN (--pr N --classified | --head-sha SHA) [--dry-run]
Environment: GH_TOKEN. Exit codes: 0 done, 1 GitHub call failed, 2 bad input.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

# The workflow runs this file with `python3 -I`, which leaves the script's folder off sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from check_supply_chain import DEPENDABOT, owner_approved_head  # noqa: E402
from codeowners import parse, rule_of  # noqa: E402

MARKER = "<!-- chb-dependabot-why -->"
GUARD_DATA = re.compile(r"<!-- chb-dependabot-guard ([0-9a-f]{40}|-) (\[.*?\]) -->")  # head SHA, guard lines
COMMENTER = "github-actions[bot]"
NEEDS_HUMAN = "dependencies:needs-human"
FAILED = {"failure", "timed_out", "action_required", "startup_failure"}
REPLACEABLE = {"cancelled", "stale"}  # failed, unless another run of the same name succeeded
MAX_TEXT = 200
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
SHA = re.compile(r"[0-9a-f]{40}")
CODEOWNERS = Path(__file__).resolve().parents[1] / ".github" / "CODEOWNERS"

Gh = Callable[[list[str]], Any]


class GhError(Exception):
    """A `gh` call failed. The message is its stderr."""


def clean(text: object) -> str:
    return " ".join(re.sub(r"[`<>\x00-\x1f\x7f]", " ", str(text)).split())[:MAX_TEXT]


@dataclass(frozen=True)
class Facts:
    files: Sequence[str] = ()
    codeowners: str = ""
    human_approved: bool = False
    guard: Sequence[str] = ()
    head: str = ""  # the head commit the guard lines belong to
    auto_merge_off: bool = False
    failing_checks: Sequence[tuple[str, str]] = ()  # (name, run URL)


def owned_files(files: Sequence[str], codeowners: str) -> list[tuple[str, str]]:
    """(file, CODEOWNERS line) for each file with a code owner."""
    rules = parse(codeowners)
    found = []
    for path in files:
        rule = rule_of(path, rules)
        if rule is not None and rule.owners:
            found.append((path, rule.line))
    return found


def sections(facts: Facts) -> list[str]:
    """One Markdown section per reason, each ending with what the human must do. Empty: nothing waits."""
    found = []
    owned = [] if facts.human_approved else owned_files(facts.files, facts.codeowners)
    if owned:
        lines = "\n".join(f"- `{clean(path)}`, CODEOWNERS line `{clean(line)}`" for path, line in owned)
        found.append(
            "**Code owner review.** The `main` ruleset requires the code owner's approval for these files, "
            "and the agent's GitHub App cannot give it:\n\n"
            f"{lines}\n\n"
            "You: read the diff and approve the pull request."
        )
    guard_shown = bool(facts.guard) and not facts.human_approved
    if guard_shown:
        lines = "\n".join(f"- `{clean(reason)}`" for reason in facts.guard)
        found.append(
            "**Unknown update type.** The guard of `dependabot-auto-merge.yml` and `update_risks` in "
            "`scripts/check_supply_chain.py` hold an update without a known update type, so `supply-chain` fails "
            "until you approve:\n\n"
            f"{lines}\n\n"
            "You: check the update and approve the head commit. `dependabot-approved-merge.yml` then turns "
            "auto-merge on (CHB-213)."
        )
    if facts.failing_checks:
        lines = "\n".join(f"- `{clean(name)}`: {clean(url)}" for name, url in facts.failing_checks)
        found.append(
            "**Failing required check.** Auto-merge waits until it passes:\n\n"
            f"{lines}\n\n"
            "You: nothing, unless the fix needs your decision. An agent fixes it and adds the test that was missing "
            "(human decision 2026-12-08). To speed it up, ask an agent to fix this pull request."
        )
    if facts.auto_merge_off and not guard_shown:
        found.append(
            "**Auto-merge is off.** Nothing merges this pull request on its own: the agent's GitHub App, the `main` "
            "ruleset's required checks or the repository's auto-merge setting is missing (the warning of the "
            "`Dependabot auto-merge` run names it), or a person turned auto-merge off. After your approval of a "
            "`dependencies:needs-human` update, `dependabot-approved-merge.yml` turns it on within minutes when the App exists.\n\n"
            "You: merge by hand once the checks pass."
        )
    return found


def comment_body(facts: Facts, human: str) -> str | None:
    """The comment for the facts; None when nothing waits."""
    found = sections(facts)
    if not found:
        return None
    guard = json.dumps([clean(reason) for reason in facts.guard])
    return (
        f"{MARKER}\n"
        f"@{human} this Dependabot pull request waits for you. Why:\n\n"
        + "\n\n".join(found)
        + "\n\nThis comment changes in place on each run (`scripts/dependabot_why.py`, CHB-264).\n"
        f"<!-- chb-dependabot-guard {facts.head if SHA.fullmatch(facts.head) else '-'} {guard} -->"
    )


def nothing_waits_body() -> str:
    return (
        f"{MARKER}\n"
        "Nothing on this pull request waits for you any more. It merges on its own when the checks pass.\n\n"
        "This comment changes in place on each run (`scripts/dependabot_why.py`, CHB-264)."
    )


def own_comment(comments: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The last comment with MARKER written by the job token's account."""
    for comment in reversed(comments):
        user = comment.get("user") or {}
        if MARKER in str(comment.get("body", "")) and user.get("login") == COMMENTER and user.get("type") == "Bot":
            return comment
    return None


def carried_guard(comment: dict[str, Any] | None, head: str) -> list[str]:
    """The guard lines the last comment stored for this head; none for another head."""
    match = GUARD_DATA.search(str((comment or {}).get("body", "")))
    if not match or match[1] != head:
        return []
    try:
        value = json.loads(match[2])
    except ValueError:
        return []
    return [clean(item) for item in value if isinstance(item, str)] if isinstance(value, list) else []


def failing_checks(runs: Sequence[dict[str, Any]], required: Sequence[str]) -> list[tuple[str, str]]:
    """The required checks that failed on the head, with a run URL, sorted by name."""
    results: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        if run.get("name") in required:
            results.setdefault(str(run["name"]), []).append(run)
    found = []
    for name, named in sorted(results.items()):
        # One rule for every outcome: a name fails when one of its runs failed and none succeeded
        # (a re-run that passed replaces a failed or cancelled run).
        conclusions = {str(run.get("conclusion")) for run in named}
        if conclusions & (FAILED | REPLACEABLE) and "success" not in conclusions:
            failed = next(run for run in named if str(run.get("conclusion")) in FAILED | REPLACEABLE)
            found.append((name, str(failed.get("html_url", ""))))
    return found


def required_checks(repo: str, gh: Gh) -> set[str]:
    """The checks the rules of `main` require, read live (infra/github/repository.tf sets them)."""
    rules = gh(["api", f"repos/{repo}/rules/branches/main"]) or []
    return {
        str(check.get("context"))
        for rule in rules
        if rule.get("type") == "required_status_checks"
        for check in (rule.get("parameters") or {}).get("required_status_checks") or []
    }


def _pages(gh: Gh, path: str) -> list[Any]:
    pages = gh(["api", "--paginate", "--slurp", path]) or []
    return [page for page in pages if page is not None]


def _list(gh: Gh, path: str) -> list[dict[str, Any]]:
    return [item for page in _pages(gh, path) for item in (page if isinstance(page, list) else [])]


def find_pr(repo: str, head_sha: str, gh: Gh) -> int | None:
    """The open Dependabot PR of this repository whose head is head_sha."""
    for pr in _list(gh, f"repos/{repo}/commits/{head_sha}/pulls?per_page=100"):
        if (
            pr.get("state") == "open"
            and (pr.get("user") or {}).get("login") == DEPENDABOT
            and (pr.get("head") or {}).get("sha") == head_sha
            and ((pr.get("head") or {}).get("repo") or {}).get("full_name") == repo
        ):
            return int(pr["number"])
    return None


@dataclass(frozen=True)
class Classified:
    """What the classify job of dependabot-auto-merge.yml decided."""

    guard: Sequence[str]
    auto_merge_off: bool


def _check_runs(gh: Gh, repo: str, head: str) -> list[dict[str, Any]]:
    return [run for page in _pages(gh, f"repos/{repo}/commits/{head}/check-runs?per_page=100") for run in (page or {}).get("check_runs") or []]


def gather(
    repo: str, number: int, human: str, codeowners: str, gh: Gh, *, classified: Classified | None
) -> tuple[Facts, dict[str, Any] | None] | None:
    """The facts and the existing comment; None when the PR is not an open Dependabot PR."""
    pr = gh(["api", f"repos/{repo}/pulls/{number}"])
    if pr.get("state") != "open" or (pr.get("user") or {}).get("login") != DEPENDABOT:
        return None
    head = str(pr["head"]["sha"])
    labels = {str(label.get("name")) for label in pr.get("labels") or []}
    files = [str(item.get("filename")) for item in _list(gh, f"repos/{repo}/pulls/{number}/files?per_page=100")]
    reviews = _list(gh, f"repos/{repo}/pulls/{number}/reviews?per_page=100")
    runs = _check_runs(gh, repo, head)
    comment = own_comment(_list(gh, f"repos/{repo}/issues/{number}/comments?per_page=100"))
    if classified is not None:
        guard, auto_merge_off = list(classified.guard), classified.auto_merge_off
    else:
        guard = (carried_guard(comment, head) or ["no known update type (label dependencies:needs-human)"]) if NEEDS_HUMAN in labels else []
        auto_merge_off = not pr.get("auto_merge")
    human_approved = owner_approved_head(reviews, human, head)
    required = required_checks(repo, gh)
    if guard and not human_approved:
        required.discard("supply-chain")  # it fails because of the guard, shown in its own section
    facts = Facts(
        files=files,
        codeowners=codeowners,
        human_approved=human_approved,
        head=head,
        guard=guard,
        auto_merge_off=auto_merge_off,
        failing_checks=failing_checks(runs, sorted(required)),
    )
    return facts, comment


def run(repo: str, number: int, human: str, codeowners: str, gh: Gh, classified: Classified | None = None, dry_run: bool = False) -> int:
    try:
        found = gather(repo, number, human, codeowners, gh, classified=classified)
    except (GhError, KeyError, TypeError, ValueError, AttributeError) as error:
        print(f"::error::Could not read #{number}: {error}")
        return 1
    if found is None:
        print(f"#{number} is not an open Dependabot pull request: no comment.")
        return 0
    facts, comment = found
    if classified is None and comment is None and not sections(replace(facts, auto_merge_off=False)):
        # Auto-merge alone starts no comment after the classify job: that job may still be turning it on.
        print(f"#{number}: only auto-merge is off, and no comment exists yet. No comment.")
        return 0
    body = comment_body(facts, human)
    if body is None:
        if comment is None:
            print(f"#{number}: nothing waits for the human. No comment.")
            return 0
        body = nothing_waits_body()
    print(body)
    if dry_run or (comment is not None and comment.get("body") == body):
        return 0
    try:
        if comment is None:
            gh(["api", "-X", "POST", f"repos/{repo}/issues/{number}/comments", "-f", f"body={body}"])
        else:
            gh(["api", "-X", "PATCH", f"repos/{repo}/issues/comments/{int(comment['id'])}", "-f", f"body={body}"])
    except GhError as error:
        print(f"::error::#{number}: could not write the comment: {error}")
        return 1
    return 0


def run_gh(args: list[str]) -> Any:
    """`gh <args>` with GH_TOKEN from the environment. Returns the parsed JSON, or None for no output."""
    try:
        result = subprocess.run(  # noqa: S603
            ["gh", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False  # noqa: S607
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        raise GhError(type(error).__name__) from None
    if result.returncode != 0:
        raise GhError(" ".join(result.stderr.split())[:300] or f"gh exited {result.returncode}")
    if not result.stdout.strip():
        return None
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise GhError("gh printed no JSON") from None


def main(argv: Sequence[str] | None = None, gh: Gh = run_gh, environ: dict[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--repo", required=True, help="OWNER/NAME")
    parser.add_argument("--human", required=True, help="the human's login")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--pr", type=int)
    target.add_argument("--head-sha")
    parser.add_argument("--classified", action="store_true", help="read GUARD_REASONS, SAFE and AUTO_MERGE (needs --pr)")
    parser.add_argument("--dry-run", action="store_true", help="print the comment, write nothing")
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo) or (args.head_sha is not None and not SHA.fullmatch(args.head_sha)):
        print("--repo must be OWNER/NAME and --head-sha 40 hex characters", file=sys.stderr)
        return 2
    if args.classified and args.pr is None:
        print("--classified needs --pr", file=sys.stderr)
        return 2
    classified = None
    if args.classified:
        guard = [line for line in environ.get("GUARD_REASONS", "").splitlines() if line.strip()]
        safe = environ.get("SAFE") == "true"
        classified = Classified(guard, safe and environ.get("AUTO_MERGE") != "true")
    number = args.pr
    if number is None:
        try:
            number = find_pr(args.repo, args.head_sha, gh)
        except (GhError, KeyError, TypeError, ValueError) as error:
            print(f"::error::Could not find the pull request of {args.head_sha}: {error}")
            return 1
        if number is None:
            print(f"No open Dependabot pull request has head {args.head_sha}: no comment.")
            return 0
    return run(args.repo, number, args.human, CODEOWNERS.read_text(encoding="utf-8"), gh, classified, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
