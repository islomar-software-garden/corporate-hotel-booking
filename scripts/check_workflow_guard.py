#!/usr/bin/env python3
"""Fail when a PR changes `.github/` without Dependabot's safe action bump or the human behind it.

The required check `workflow-guard` takes the code owner's place for `.github/` (CHB-265,
ADR-ebe6), as `supply-chain` does for dependency files. A PR passes when:

- it changes no file under `.github/`; or
- the human's latest deciding review approves the current head commit; or
- it is a Dependabot GitHub Actions update that only moves pinned actions to a new release:
  - the PR author is `dependabot[bot]`, its branch is `dependabot/github_actions/...`, and every
    commit is Dependabot's, signed by GitHub (check_supply_chain.is_dependabot_commit);
  - every changed file is a modified workflow (`.github/workflows/*.yml`) or composite action
    (`.github/actions/**/action.yml`), same file mode; no file added, deleted or renamed;
  - every changed line is a `uses: owner/repo[/path]@<40-hex SHA> # <tag>` line replaced by
    the same line for the same action with another SHA and tag: same indent, same step prefix;
  - the publisher (`owner`) is on ALLOWED_PUBLISHERS;
  - the tag exists in the action's repository and points to the new SHA (an annotated tag is
    followed to its commit). This also proves the SHA is a commit of that repository: a commit
    pushed only to a fork (an "impostor commit") has no tag there;
  - the release of that tag was published at least 7 days ago (`published_at`, set by GitHub).

zizmor and actionlint scan every workflow in the required `backend` job (`make check-workflows`).

Changed files come from `git diff --raw --no-renames -z BASE...HEAD -- .github/`, lines from
`git diff -U0`. Commits and reviews come from the GitHub API. PR title, body and labels are never read.

Usage: check_workflow_guard.py --repo OWNER/NAME --pr N --base SHA --head SHA --owner LOGIN
Environment: GH_TOKEN, a token that can read the pull request and public repositories.
Exit codes: 0 pass, 1 fail, 2 configuration, git or API error.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.error
import urllib.parse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

# The workflow runs this file with `python3 -I`, which leaves the script's folder off sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from check_supply_chain import (  # noqa: E402
    DEPENDABOT,
    CheckError,
    Verdict,
    _git,
    _login,
    github_get,
    is_dependabot_commit,
    owner_approved_head,
)

GUARDED = ".github/"
DEPENDABOT_ACTIONS_BRANCH = "dependabot/github_actions/"
# Publishers whose releases merge without the human. GitHub's own organizations, Docker, Google
# (the deploy logs in through google-github-actions/auth) and Astral (uv, already trusted for the
# Python toolchain). Any other publisher waits for the human.
ALLOWED_PUBLISHERS = frozenset(
    {"actions", "github", "dependabot", "docker", "google-github-actions", "astral-sh"}
)
MIN_RELEASE_AGE = timedelta(days=7)
REGULAR_FILE = "100644"
BUMPABLE_FILE = re.compile(r"\.github/workflows/[^/]+\.ya?ml|\.github/actions/(?:[^/]+/)+action\.ya?ml")
_NAME = r"[A-Za-z0-9_][A-Za-z0-9._-]*"
USES = re.compile(
    rf"(?P<prefix>\s*(?:-\s+)?uses:\s+)"
    rf"(?P<publisher>[A-Za-z0-9][A-Za-z0-9-]*)/(?P<repo>{_NAME})(?P<path>(?:/{_NAME})*)"
    r"@(?P<sha>[0-9a-f]{40}) # (?P<tag>v?[0-9][0-9A-Za-z.+_-]*)"
)
HUNK = re.compile(r"@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")


@dataclass(frozen=True)
class Uses:
    prefix: str
    publisher: str
    repo: str
    path: str
    sha: str
    tag: str


@dataclass(frozen=True)
class Bump:
    publisher: str
    repo: str
    path: str
    old_sha: str
    new_sha: str
    tag: str

    @property
    def action(self) -> str:
        return f"{self.publisher}/{self.repo}{self.path}"


@dataclass(frozen=True)
class FileChange:
    path: str
    status: str
    old_mode: str
    new_mode: str


@dataclass
class Evidence:
    changes: list[FileChange]
    diff: str
    pr_author: str | None
    pr_head_ref: str
    pr_head_sha: str
    pr_commit_count: int
    commits: list[dict]
    reviews: list[dict]
    human: str
    head_sha: str


class ActionFacts(Protocol):
    def tag_commit(self, publisher: str, repo: str, tag: str) -> str | None: ...
    def release_published(self, publisher: str, repo: str, tag: str) -> datetime | None: ...


# Diff rules


def parse_uses(line: str) -> Uses | None:
    """A `uses:` line pinned to a full SHA with a version comment, or None for anything else."""
    match = USES.fullmatch(line)
    if not match:
        return None
    if any(part in (".", "..") or part.strip(".") == "" for part in match["path"].split("/")[1:]):
        return None
    return Uses(match["prefix"], match["publisher"], match["repo"], match["path"], match["sha"], match["tag"])


def _pair_problem(old: str, new: str) -> tuple[Bump | None, str | None]:
    before, after = parse_uses(old), parse_uses(new)
    if before is None or after is None:
        return None, f"a line that is not a pinned `uses:` changed: `{old.strip()}` -> `{new.strip()}`"
    if (before.prefix, before.publisher, before.repo, before.path) != (after.prefix, after.publisher, after.repo, after.path):
        return None, f"another action or step form: `{old.strip()}` -> `{new.strip()}`"
    return Bump(after.publisher, after.repo, after.path, before.sha, after.sha, after.tag), None


def bumps_in_diff(diff: str) -> tuple[list[Bump], list[str]]:
    """The action bumps of a `git diff -U0`, and every line that is not one.

    Within each hunk the removed and added lines pair up in order. A hunk that adds or removes
    lines, a line outside a hunk that git does not explain, and a pair that is not a bump of the
    same action all count as problems.
    """
    bumps: list[Bump] = []
    problems: list[str] = []
    path = "?"
    removed: list[str] = []
    added: list[str] = []

    def close_hunk() -> None:
        if len(removed) != len(added):
            problems.append(f"{path}: a hunk adds or removes lines ({len(removed)} removed, {len(added)} added)")
        else:
            for old, new in zip(removed, added, strict=True):
                bump, problem = _pair_problem(old, new)
                if problem:
                    problems.append(f"{path}: {problem}")
                elif bump and bump not in bumps:
                    bumps.append(bump)
        removed.clear()
        added.clear()

    in_hunk = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            if in_hunk:
                close_hunk()
            in_hunk = False
            path = line.split(" b/", 1)[-1]
        elif HUNK.match(line):
            if in_hunk:
                close_hunk()
            in_hunk = True
        elif in_hunk and line.startswith("-"):
            removed.append(line[1:])
        elif in_hunk and line.startswith("+"):
            added.append(line[1:])
        elif not in_hunk and line.startswith(("index ", "--- ", "+++ ")):
            continue
        else:
            problems.append(f"{path}: unexpected diff line `{line}`")
    if in_hunk:
        close_hunk()
    if not bumps and not problems:
        problems.append("no `uses:` line changed")
    return bumps, problems


def file_problems(changes: list[FileChange]) -> list[str]:
    problems = []
    for change in changes:
        if change.status != "M" or not BUMPABLE_FILE.fullmatch(change.path):
            problems.append(f"{change.path}: status {change.status}; only a modified workflow or action.yml can pass")
        elif change.old_mode != REGULAR_FILE or change.new_mode != REGULAR_FILE:
            problems.append(f"{change.path}: file mode {change.old_mode} -> {change.new_mode}")
    return problems


def bump_problems(bump: Bump, facts: ActionFacts, now: datetime) -> list[str]:
    name = f"{bump.action}@{bump.tag}"
    if bump.publisher.lower() not in ALLOWED_PUBLISHERS:
        allowed = ", ".join(sorted(ALLOWED_PUBLISHERS))
        return [f"{name}: publisher {bump.publisher} is not on the allow list ({allowed})"]
    commit = facts.tag_commit(bump.publisher, bump.repo, bump.tag)
    if commit is None:
        return [f"{name}: no tag {bump.tag} in {bump.publisher}/{bump.repo}, so {bump.new_sha} is not shown to be its commit"]
    if commit != bump.new_sha:
        return [f"{name}: tag {bump.tag} points to {commit}, not {bump.new_sha}"]
    published = facts.release_published(bump.publisher, bump.repo, bump.tag)
    if published is None:
        return [f"{name}: no published release for tag {bump.tag}"]
    if now - published < MIN_RELEASE_AGE:
        return [f"{name}: released {published.isoformat()}, younger than 7 days"]
    return []


def _dependabot_problems(evidence: Evidence) -> list[str]:
    problems = []
    if evidence.pr_author != DEPENDABOT:
        problems.append(f"the PR author is {evidence.pr_author}, not {DEPENDABOT}")
    if not evidence.pr_head_ref.startswith(DEPENDABOT_ACTIONS_BRANCH):
        problems.append(f"the branch {evidence.pr_head_ref} is not a {DEPENDABOT_ACTIONS_BRANCH} branch")
    if evidence.pr_head_sha != evidence.head_sha:
        problems.append(f"the PR head moved to {evidence.pr_head_sha}; a newer run decides")
    if not evidence.commits or len(evidence.commits) != evidence.pr_commit_count:
        problems.append(f"the API listed {len(evidence.commits)} of {evidence.pr_commit_count} commits")
    for commit in evidence.commits:
        if not is_dependabot_commit(commit):
            verification = commit.get("commit", {}).get("verification") or {}
            problems.append(
                f"commit {commit.get('sha', '?')[:12]}: author {_login(commit.get('author'))}, "
                f"committer {_login(commit.get('committer'))}, "
                f"verified signature {verification.get('verified', False)}"
            )
    return problems


def decide(evidence: Evidence, facts: ActionFacts, now: datetime) -> Verdict:
    if not evidence.changes:
        return Verdict(True, "No .github/ file changed.")
    listing = "Files changed under .github/:\n" + "\n".join(f"- {c.path}" for c in evidence.changes)
    if owner_approved_head(evidence.reviews, evidence.human, evidence.head_sha):
        return Verdict(True, f"{listing}\nThe human {evidence.human} approved the head commit.")
    ask = f"Needs an approval from {evidence.human} on the head commit."
    problems = _dependabot_problems(evidence)
    if problems:
        reasons = "\n".join(f"- {p}" for p in problems)
        return Verdict(False, f"{listing}\nNot a Dependabot-only PR:\n{reasons}\n{ask}")
    bumps, diff_problems = bumps_in_diff(evidence.diff)
    problems = file_problems(evidence.changes) + diff_problems
    if not problems:
        seen: set[tuple[str, str, str, str]] = set()
        for bump in bumps:
            key = (bump.publisher, bump.repo, bump.tag, bump.new_sha)
            if key not in seen:
                seen.add(key)
                problems.extend(bump_problems(bump, facts, now))
    if problems:
        reasons = "\n".join(f"- {p}" for p in problems)
        return Verdict(False, f"{listing}\nDependabot Actions update that needs a human:\n{reasons}\n{ask}")
    actions = "\n".join(f"- {b.action}: {b.old_sha[:12]} -> {b.new_sha[:12]} ({b.tag})" for b in bumps)
    return Verdict(True, f"{listing}\nDependabot moved pinned actions to releases older than 7 days:\n{actions}")


# Git and GitHub


def guarded_changes(base: str, head: str) -> list[FileChange]:
    """Changed files under `.github/` with status and modes. -z: paths are never C-quoted."""
    result = _git("diff", "--raw", "--no-renames", "--no-abbrev", "-z", f"{base}...{head}", "--", GUARDED)
    if result.returncode != 0:
        raise CheckError(f"git diff failed: {result.stderr.strip()}")
    fields = result.stdout.split("\0")
    changes = []
    for meta, path in zip(fields[0::2], fields[1::2], strict=False):
        if not meta:
            continue
        old_mode, new_mode, _, _, status = meta.lstrip(":").split(" ")
        changes.append(FileChange(path, status[0], old_mode, new_mode))
    return changes


def guarded_diff(base: str, head: str) -> str:
    result = _git(
        "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv",
        f"{base}...{head}", "--", GUARDED,
    )  # fmt: skip
    if result.returncode != 0:
        raise CheckError(f"git diff failed: {result.stderr.strip()}")
    return result.stdout


def _absent(error: urllib.error.HTTPError) -> bool:
    return error.code == 404


class GitHubFacts:
    """Tag and release facts from the GitHub API. A 404 means no such tag or release."""

    def __init__(self, token: str) -> None:
        self.token = token

    def _get(self, path: str) -> dict | None:
        try:
            body = github_get(path, self.token)
        except urllib.error.HTTPError as error:
            if _absent(error):
                return None
            raise
        return body if isinstance(body, dict) else None

    def tag_commit(self, publisher: str, repo: str, tag: str) -> str | None:
        # `git/ref/tags/<tag>` matches the tag name exactly (`v7.2` does not find `v7.2.0`).
        quoted = urllib.parse.quote(tag, safe="")
        body = self._get(f"/repos/{publisher}/{repo}/git/ref/tags/{quoted}")
        for _ in range(5):  # an annotated tag may point to another tag object
            target = (body or {}).get("object") or {}
            if target.get("type") == "commit":
                return target.get("sha")
            if target.get("type") != "tag":
                return None
            body = self._get(f"/repos/{publisher}/{repo}/git/tags/{target.get('sha')}")
        return None

    def release_published(self, publisher: str, repo: str, tag: str) -> datetime | None:
        quoted = urllib.parse.quote(tag, safe="")
        body = self._get(f"/repos/{publisher}/{repo}/releases/tags/{quoted}")
        published = (body or {}).get("published_at")
        if not published or (body or {}).get("draft"):
            return None
        return datetime.fromisoformat(published.replace("Z", "+00:00"))


def gather(args: argparse.Namespace, token: str) -> Evidence:
    changes = guarded_changes(args.base, args.head)
    diff = guarded_diff(args.base, args.head) if changes else ""
    pr_path = f"/repos/{args.repo}/pulls/{args.pr}"
    pr = github_get(pr_path, token)
    if not isinstance(pr, dict):
        raise CheckError("unexpected pull request response")
    commits = github_get(f"{pr_path}/commits?per_page=100", token)
    reviews = github_get(f"{pr_path}/reviews?per_page=100", token)
    if len(reviews) >= 100:
        # One page only: a later page could hold the human's latest approval or dismissal.
        raise CheckError("the PR has 100 or more reviews, more than one page; the guard cannot judge it")
    return Evidence(
        changes=changes,
        diff=diff,
        pr_author=_login(pr.get("user")),
        pr_head_ref=pr["head"]["ref"],
        pr_head_sha=pr["head"]["sha"],
        pr_commit_count=int(pr["commits"]),
        commits=list(commits),
        reviews=list(reviews),
        human=args.owner,
        head_sha=args.head,
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--owner", required=True)
    args = parser.parse_args(argv)
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("::error::GH_TOKEN is not set")
        return 2
    try:
        facts = GitHubFacts(token)
        verdict = decide(gather(args, token), facts, datetime.now(UTC))
        if verdict.ok:
            # As in check_supply_chain (CHB-184): a run that passed on an approval can finish after
            # a dismissal. Read the PR once more as the last step, so a pass never outlives it.
            verdict = decide(gather(args, token), facts, datetime.now(UTC))
    except (CheckError, OSError, KeyError, ValueError) as error:
        print(f"::error::workflow-guard could not decide: {error}")
        return 2
    print(verdict.message)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"### workflow-guard\n\n{verdict.message}\n")
    if not verdict.ok:
        print("::error::workflow-guard: " + verdict.message.splitlines()[-1])
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
