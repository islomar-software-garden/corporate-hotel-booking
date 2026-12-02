#!/usr/bin/env python3
"""On `merge_group`, pass only if the queued PR's own check of the same name passed (CHB-224). Stdlib only.

`supply-chain` and `triage` read the pull request: its reviews, commits and comments. A merge group
has no pull request payload, so their `merge_group` runs check the PR's own check runs instead.
A PR whose check turned red while it waited in the queue (an approval dismissed, a review with
findings) then fails its queue entry. GitHub does not remove a queued PR for that: its docs list
failed merge group checks, a timeout, a removal request and a branch protection failure.

The rule, all fail closed:
- The queue ref is `refs/heads/gh-readonly-queue/<base>/pr-<n>-<sha>` (the `refs/heads/` prefix is
  optional). Only `<n>` and `<base>` are read. The `<sha>` is not the PR head (the docs: the
  queue branch has "a different sha").
- The PR is open, targets `<base>`, and its head comes from the API.
- The PR head has at least one check run of that name from GitHub Actions, the App the ruleset
  requires (infra/github/repository.tf). Check runs of other Apps do not count.
- In every check suite (one per workflow run: `pull_request`, `edited`, `pull_request_review`) the
  newest check run of that name is completed with conclusion `success`. A failed run of the head
  keeps the PR's required check red too; a re-run adds a newer run to the same suite.
- While the only obstacle is an unfinished run, the script reads again every PAUSE_SECONDS, for at most
  WAIT_SECONDS (CHB-240). An approval or an edit of the PR starts a new run, and the queue can start
  right after it: on 2026-12-02 #199 lost its place to a run that passed 15 s later, and GitHub also
  switched its auto-merge off. A finished run that is not green fails at once.

Each queue entry has its own merge group (`pr-<n>`), so each PR is checked by its own entry. That
holds while the queue merges only non-failing entries (CHB-204 step C3, grouping `ALLGREEN`).

The check starts with the merge group. It ends when no run is unfinished, when a finished run is not
green, or after WAIT_SECONDS. An approval dismissed or a review with findings after it passed and
before the merge does not stop the merge. The window is the length of the queue entry's CI run (minutes).

Usage: check_queued_pr.py --repo OWNER/NAME --head-ref REF --base-ref REF --check NAME
Environment: GH_TOKEN, a token with `pull-requests: read` and `checks: read`.
Exit codes: 0 pass, 1 fail, 2 configuration or API error.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
import urllib.parse
from collections.abc import Callable

# The workflows run this file with `python3 -I`, which leaves the script's folder off sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import check_supply_chain  # noqa: E402

# The App ID of GitHub Actions, as `github_actions_app_id` in infra/github/repository.tf.
GITHUB_ACTIONS_APP_ID = 15368
QUEUE_REF = re.compile(r"(?:refs/heads/)?gh-readonly-queue/(?P<base>.+)/pr-(?P<pr>[1-9][0-9]*)-[0-9a-f]{40}")
PER_PAGE = 100
MAX_PAGES = 10
WAIT_SECONDS = 180  # below the `timeout-minutes` of the jobs that run this script
PAUSE_SECONDS = 10


class Refusal(Exception):
    """The queued PR or its check cannot be determined."""


def github_get(path: str, token: str) -> list | dict:
    return check_supply_chain.github_get(path, token)


def queued_pr(head_ref: str, base_ref: str) -> tuple[int, str]:
    match = QUEUE_REF.fullmatch(head_ref)
    if not match:
        raise Refusal(f"{head_ref!r} is not a merge queue ref")
    base = match.group("base")
    if base_ref.removeprefix("refs/heads/") != base:
        raise Refusal(f"queue ref {head_ref!r} does not match base {base_ref!r}")
    return int(match.group("pr")), base


def pr_head(pr: object, number: int, base: str) -> str:
    if not isinstance(pr, dict):
        raise Refusal(f"PR #{number}: unexpected API answer")
    state = pr.get("state")
    pr_base = (pr.get("base") or {}).get("ref")
    head = (pr.get("head") or {}).get("sha")
    if state != "open":
        raise Refusal(f"PR #{number} is {state!r}, not open")
    if pr_base != base:
        raise Refusal(f"PR #{number} targets {pr_base!r}, not {base!r}")
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise Refusal(f"PR #{number}: no head SHA")
    return head


def check_runs(repo: str, head: str, name: str, token: str) -> list[dict]:
    """Every check run of that name on the head, all pages. Refuses when the count does not add up."""
    runs: list[dict] = []
    total: object = None
    for page in range(1, MAX_PAGES + 1):
        body = github_get(f"/repos/{repo}/commits/{head}/check-runs?check_name={urllib.parse.quote(name, safe='')}&filter=all&per_page={PER_PAGE}&page={page}", token)
        if not isinstance(body, dict) or not isinstance(body.get("check_runs"), list) or not isinstance(body.get("total_count"), int):
            raise Refusal(f"{head}: unexpected check-runs answer")
        runs.extend(body["check_runs"])
        total = body["total_count"]
        if not body["check_runs"] or len(runs) >= total:
            break
    if len(runs) != total:
        raise Refusal(f"{head}: read {len(runs)} check runs of {total} counted")
    return runs


def newest_runs(runs: list[dict], name: str) -> list[dict]:
    """The newest check run of that name from GitHub Actions in each check suite."""
    newest: dict[object, dict] = {}
    for run in runs:
        if run.get("name") != name or (run.get("app") or {}).get("id") != GITHUB_ACTIONS_APP_ID:
            continue
        suite = (run.get("check_suite") or {}).get("id")
        if suite not in newest or run["id"] > newest[suite]["id"]:
            newest[suite] = run
    return list(newest.values())


def only_unfinished(runs: list[dict], name: str) -> bool:
    """True when the check is not green yet only because a run has not finished."""
    newest = newest_runs(runs, name)
    finished = [run for run in newest if run.get("status") == "completed"]
    return len(finished) < len(newest) and all(run.get("conclusion") == "success" for run in finished)


def check_problems(runs: list[dict], name: str) -> list[str]:
    """Why the check named `name` is not green on the head; empty when it is."""
    newest = newest_runs(runs, name)
    if not newest:
        return [f"no `{name}` check run from GitHub Actions on the PR head"]
    return [
        f"`{name}` check run {run['id']}: status {run.get('status')!r}, conclusion {run.get('conclusion')!r}"
        for run in newest
        if run.get("status") != "completed" or run.get("conclusion") != "success"
    ]


def main(argv: list[str], sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--head-ref", required=True, help="github.event.merge_group.head_ref")
    parser.add_argument("--base-ref", required=True, help="github.event.merge_group.base_ref")
    parser.add_argument("--check", required=True, help="the check run name, the same as this job's")
    args = parser.parse_args(argv)
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("::error::GH_TOKEN is not set")
        return 2
    try:
        number, base = queued_pr(args.head_ref, args.base_ref)
        deadline = clock() + WAIT_SECONDS
        while True:
            head = pr_head(github_get(f"/repos/{args.repo}/pulls/{number}", token), number, base)
            runs = check_runs(args.repo, head, args.check, token)
            if not only_unfinished(runs, args.check) or clock() >= deadline:
                break
            print(f"PR #{number} head {head}: a `{args.check}` check run has not finished, reading again in {PAUSE_SECONDS} s.", flush=True)
            sleep(PAUSE_SECONDS)
        problems = check_problems(runs, args.check)
    except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
        print(f"::error::cannot verify the queued PR's `{args.check}` check: {error}")
        return 2
    if problems:
        print(f"::error::PR #{number} head {head}: its own `{args.check}` check is not green.")
        for problem in problems:
            print(f"  {problem}")
        return 1
    print(f"PR #{number} head {head}: every `{args.check}` check run passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
