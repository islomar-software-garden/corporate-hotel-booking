#!/usr/bin/env python3
"""Report the auto-merge pull requests that are still open after 24 hours, with the reason (CHB-205). Standard library only.

Why: on 2026-11-19 four Dependabot PRs had waited for days, and nobody knew until the human asked.
A PR labelled `dependencies:auto-merge` should merge with nobody acting, so one that waits is a fault.

What: for each open PR with that label, created more than 24 hours ago, find why it waits:
- "failing check: <name>", for each check or commit status of the head that failed. A cancelled run counts
  only when no run of that name succeeded: a newer run replaces it (#176, #183);
- "review required" or "changes requested";
- "unresolved review threads": the `main` ruleset refuses to merge until they are resolved (CHB-217);
- "conflict";
- "removed from the merge queue (<GitHub's reason>), auto-merge is off": GitHub switches auto-merge off
  when it removes a PR, so it does not come back on its own (#199 on 2026-12-02);
- "auto-merge is off": it was never on, or a person switched it off;
- "no known reason": none of these, also for a PR that sits in the queue.
It comments the reasons on the PR and mentions the human, once. It comments again when the reasons change.
Its last comment is found by a marker and the author `github-actions[bot]`; any other account is ignored.

Text from GitHub (check names, the queue's reason) is cut to one short line with no backtick and no angle
bracket, and the comment puts it in a code span. PR titles are not read.

The workflow .github/workflows/stuck-prs.yml runs this daily with the job token. The SessionStart sweep
(factory/hooks/validating_sweep.py) uses QUERY and `stuck` to list the same PRs. `gh` reads GH_TOKEN.

Usage: stuck_prs.py --repo OWNER/NAME [--dry-run]
Exit code: 0 (also with stuck PRs), 1 when a GitHub call failed, 2 on bad input.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python3 -I does not add it

from pr_updates import READS, REPO, RETRY_SECONDS, Gh, GhError, run_gh  # noqa: E402
from review import agreement  # noqa: E402

STUCK_AFTER = timedelta(hours=24)
COMMENTER = "github-actions"  # the job token's account; GraphQL gives its login without "[bot]"
MARKER = "<!-- chb-stuck-pr:{} -->"
MARKER_PATTERN = re.compile(r"<!-- chb-stuck-pr:([0-9a-f]{16}) -->")
FAILED = {"FAILURE", "ERROR", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}
REPLACEABLE = {"CANCELLED", "STALE"}  # failed, unless another run of the same name succeeded
MAX_NAME = 100

QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, labels: ["dependencies:auto-merge"], first: 50, orderBy: {field: CREATED_AT, direction: ASC}) {
      nodes {
        number url createdAt mergeable reviewDecision isInMergeQueue
        autoMergeRequest { enabledAt }
        reviewThreads(first: 100) { nodes { isResolved } }
        commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) { nodes {
          __typename
          ... on CheckRun { name conclusion }
          ... on StatusContext { context state }
        } } } } } }
        timelineItems(last: 1, itemTypes: [
          REMOVED_FROM_MERGE_QUEUE_EVENT, AUTO_MERGE_DISABLED_EVENT, AUTO_MERGE_ENABLED_EVENT, AUTO_SQUASH_ENABLED_EVENT
        ]) { nodes { __typename ... on RemovedFromMergeQueueEvent { reason } } }
        comments(last: 100) { nodes { author { login __typename } body } }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class StuckPr:
    number: int
    url: str
    reasons: tuple[str, ...]
    reported: str | None  # the fingerprint in this script's last comment on the PR

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256("\n".join(self.reasons).encode()).hexdigest()[:16]


def _nodes(value: Any) -> list[dict[str, Any]]:
    return [node for node in (value or {}).get("nodes") or [] if isinstance(node, dict)]


def _clean(text: object) -> str:
    return " ".join(re.sub(r"[`<>\x00-\x1f\x7f]", " ", str(text)).split())[:MAX_NAME]


def _failing_checks(node: dict[str, Any]) -> list[str]:
    results: dict[str, set[str]] = {}
    for item in _nodes(node.get("commits")):
        rollup = (item.get("commit") or {}).get("statusCheckRollup") or {}
        for context in _nodes(rollup.get("contexts")):
            name = _clean(context.get("name") or context.get("context"))
            results.setdefault(name, set()).add(str(context.get("conclusion") or context.get("state")))
    return sorted(name for name, found in results.items() if found & FAILED or (found & REPLACEABLE and "SUCCESS" not in found))


def reasons(node: dict[str, Any]) -> list[str]:
    """Why the PR waits. Never empty."""
    found = [f"failing check: {name}" for name in _failing_checks(node)]
    review = {"REVIEW_REQUIRED": "review required", "CHANGES_REQUESTED": "changes requested"}.get(str(node.get("reviewDecision")))
    if review:
        found.append(review)
    if any(thread.get("isResolved") is False for thread in _nodes(node.get("reviewThreads"))):
        found.append("unresolved review threads")
    if node.get("mergeable") == "CONFLICTING":
        found.append("conflict")
    if not node.get("autoMergeRequest") and not node.get("isInMergeQueue"):
        # The last event that touched auto-merge or the queue: an old removal is not why a person's switch-off holds.
        last = (_nodes(node.get("timelineItems")) or [{}])[-1]
        removed = last.get("__typename") == "RemovedFromMergeQueueEvent"
        found.append(f"removed from the merge queue ({_clean(last.get('reason'))}), auto-merge is off" if removed else "auto-merge is off")
    return found or ["no known reason"]


def _reported(node: dict[str, Any]) -> str | None:
    for comment in reversed(_nodes(node.get("comments"))):
        author = comment.get("author") or {}
        match = MARKER_PATTERN.search(str(comment.get("body", "")))
        if match and author.get("__typename") == "Bot" and author.get("login") == COMMENTER:
            return match[1]
    return None


def stuck(nodes: Sequence[dict[str, Any]], now: datetime) -> list[StuckPr]:
    """The PRs created more than 24 hours ago, lowest number first."""
    old = [node for node in nodes if now - datetime.fromisoformat(str(node["createdAt"])) > STUCK_AFTER]
    found = [StuckPr(int(node["number"]), str(node["url"]), tuple(reasons(node)), _reported(node)) for node in old]
    return sorted(found, key=lambda pr: pr.number)


def comment_body(pr: StuckPr) -> str:
    lines = "\n".join(f"- `{reason}`" for reason in pr.reasons)
    return (
        f"@{agreement.HUMAN_LOGIN} this pull request should merge on its own, and it is still open after 24 hours. Why it waits:\n\n"
        f"{lines}\n\n"
        "The next agent session lists it as \"resolve first\". This comment comes again only when the reason changes (`factory/stuck_prs.py`).\n\n"
        + MARKER.format(pr.fingerprint)
    )


def read_nodes(repo: str, gh: Gh, sleep: Callable[[float], None]) -> list[dict[str, Any]]:
    """The open PRs with the label. Reads again, a few times, while one has mergeable UNKNOWN (GitHub computes it lazily)."""
    account, name = repo.split("/")
    nodes: list[dict[str, Any]] = []
    for attempt in range(READS):
        answer = gh(["api", "graphql", "-f", f"query={QUERY}", "-f", f"owner={account}", "-f", f"name={name}"])
        try:
            if answer.get("errors"):
                raise GhError("GitHub GraphQL answered with errors")
            nodes = answer["data"]["repository"]["pullRequests"]["nodes"]
        except (AttributeError, KeyError, TypeError):
            raise GhError("GitHub GraphQL answer has no pull requests") from None
        if not any(node.get("mergeable") == "UNKNOWN" for node in nodes) or attempt == READS - 1:
            break
        sleep(RETRY_SECONDS)
    return nodes


def run(repo: str, now: datetime, gh: Gh, sleep: Callable[[float], None] = time.sleep, dry_run: bool = False) -> int:
    try:
        found = stuck(read_nodes(repo, gh, sleep), now)
    except (GhError, KeyError, TypeError, ValueError) as error:
        print(f"::error::Could not read the open pull requests: {error}")
        return 1
    if not found:
        print("No stuck auto-merge pull request.")
    failed = False
    for pr in found:
        print(f"#{pr.number}: {'; '.join(pr.reasons)}")
        if dry_run or pr.reported == pr.fingerprint:
            continue
        try:
            gh(["api", "-X", "POST", f"repos/{repo}/issues/{pr.number}/comments", "-f", f"body={comment_body(pr)}"])
        except GhError as error:
            print(f"::error::#{pr.number}: {error}")
            failed = True
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--repo", required=True, help="OWNER/NAME")
    parser.add_argument("--dry-run", action="store_true", help="list the stuck PRs, comment nothing")
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo):
        print("--repo must be OWNER/NAME", file=sys.stderr)
        return 2
    return run(args.repo, datetime.now(timezone.utc), run_gh, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
