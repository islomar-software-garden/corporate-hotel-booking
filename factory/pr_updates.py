#!/usr/bin/env python3
"""Label the agent's pull requests that conflict with main (CHB-172, CHB-222). Standard library only.

Why: GitHub runs no `pull_request` workflow on a conflicting PR, so its checks page proves nothing,
and the merge queue cannot take it. The label `needs-rebase` makes the agent resolve it in a session.

What: for each open PR opened by the agent App, into main, from this repository:
- conflicting: add the label `needs-rebase`;
- labelled `needs-rebase` but mergeable again: remove the label.
Any other PR is never touched. Dependabot rebases its own PR when it conflicts.
No PR is rebased for being behind main: the merge queue tests it on the latest main (ADR-2ba2).

The workflow (.github/workflows/pr-updates.yml) runs this on every push to main with a token of the
agent App from the `agent-pr-updates` environment (main only, ADR-d7b7). `gh` reads GH_TOKEN.

Usage: pr_updates.py --repo OWNER/NAME
Exit code: 0 (also when nothing needed doing), 1 when a GitHub call failed, 2 on bad input.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

AGENT_LOGIN = "chb-factory-agent"  # the GitHub App; GraphQL gives its login without "[bot]"
LABEL = "needs-rebase"
BASE_BRANCH = "main"
READS = 3  # reads while some PR has mergeable UNKNOWN (GitHub computes it lazily)
RETRY_SECONDS = 5.0
REPO = re.compile(r"[\w.-]+/[\w.-]+")

QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 100) {
      nodes {
        number baseRefName isCrossRepository mergeable
        author { login __typename }
        labels(first: 50) { nodes { name } }
      }
    }
  }
}
"""

Gh = Callable[[list[str]], Any]
Action = Literal["label", "unlabel"]


class GhError(Exception):
    """A `gh` call failed. The message is its stderr."""


@dataclass(frozen=True)
class Pr:
    number: int
    author: str | None  # the login, only when the author is a GitHub App (Bot); None otherwise
    base: str
    cross_repository: bool
    mergeable: str  # MERGEABLE, CONFLICTING or UNKNOWN
    labels: frozenset[str]


def decide(pr: Pr) -> Action | None:
    """The action for one PR: "label" or "unlabel". None means leave it alone."""
    if pr.author != AGENT_LOGIN or pr.base != BASE_BRANCH or pr.cross_repository:
        return None
    if pr.mergeable == "CONFLICTING" and LABEL not in pr.labels:
        return "label"
    if pr.mergeable == "MERGEABLE" and LABEL in pr.labels:
        return "unlabel"
    return None


def to_pr(node: dict[str, Any]) -> Pr:
    author = node.get("author") or {}
    return Pr(
        number=int(node["number"]),
        author=author.get("login") if author.get("__typename") == "Bot" else None,
        base=str(node.get("baseRefName")),
        cross_repository=bool(node.get("isCrossRepository")),
        mergeable=str(node.get("mergeable")),
        labels=frozenset(label["name"] for label in (node.get("labels") or {}).get("nodes") or []),
    )


def _mine(node: dict[str, Any]) -> bool:
    author = node.get("author") or {}
    return (
        author.get("__typename") == "Bot"
        and author.get("login") == AGENT_LOGIN
        and node.get("baseRefName") == BASE_BRANCH
        and not node.get("isCrossRepository")
    )


def read_nodes(repo: str, gh: Gh, sleep: Callable[[float], None] = time.sleep) -> list[dict[str, Any]]:
    """Open PRs. Reads again, a few times, while an agent PR has mergeable UNKNOWN."""
    owner, name = repo.split("/")
    nodes: list[dict[str, Any]] = []
    for attempt in range(READS):
        answer = gh(["api", "graphql", "-f", f"query={QUERY}", "-f", f"owner={owner}", "-f", f"name={name}"])
        try:
            nodes = answer["data"]["repository"]["pullRequests"]["nodes"]
        except (KeyError, TypeError):
            raise GhError("GitHub GraphQL answer has no pull requests") from None
        if not any(_mine(n) and n.get("mergeable") == "UNKNOWN" for n in nodes) or attempt == READS - 1:
            break
        sleep(RETRY_SECONDS)
    return nodes


def apply(repo: str, pr: Pr, action: Action, gh: Gh) -> str:
    """Do one action. Returns a line for the log."""
    if action == "label":
        gh(["api", "-X", "POST", f"repos/{repo}/issues/{pr.number}/labels", "-f", f"labels[]={LABEL}"])
        return f"#{pr.number}: conflicts with {BASE_BRANCH}, labelled {LABEL}"
    gh(["api", "-X", "DELETE", f"repos/{repo}/issues/{pr.number}/labels/{LABEL}"])
    return f"#{pr.number}: no conflict any more, removed {LABEL}"


def run(repo: str, gh: Gh, sleep: Callable[[float], None] = time.sleep) -> int:
    try:
        nodes = read_nodes(repo, gh, sleep)
    except GhError as error:
        print(f"::error::Could not read the open pull requests: {error}")
        return 1
    failed = False
    for node in nodes:
        if not _mine(node):
            continue
        try:
            pr = to_pr(node)
            action = decide(pr)
            print(apply(repo, pr, action, gh) if action else f"#{pr.number}: left alone ({pr.mergeable})")
        except GhError as error:
            print(f"::error::#{node['number']}: {error}")
            failed = True
        except (KeyError, TypeError, ValueError):
            print(f"::error::#{node.get('number')}: unexpected answer from GitHub")
            failed = True
    return 1 if failed else 0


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
        raise GhError("gh returned output that is not JSON") from None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--repo", required=True, help="OWNER/NAME")
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo):
        print("--repo must be OWNER/NAME", file=sys.stderr)
        return 2
    return run(args.repo, run_gh)


if __name__ == "__main__":
    sys.exit(main())
