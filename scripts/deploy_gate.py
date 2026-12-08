#!/usr/bin/env python3
"""The deploy gate: a deploy waits until infra/gcp of its commit is applied (CHB-253, ADR-48ca).

`.github/workflows/deploy.yml` runs this from main's copy, in its `gate` job, which holds no
credentials. Subcommands:

    target --trigger-path P --trigger-sha S --main-ref REF --repo OWNER/NAME [--repo-dir DIR] [--app-url URL]
        print `sha=<commit>` for $GITHUB_OUTPUT: the commit to deploy, or `sha=` for none.
        After CI on a push: the head of main when it passed CI and the check below, else that CI
        run's commit. After a successful "Infra apply": the head of
        main, when CI passed on it; otherwise none, because that commit's own CI run deploys it.
    check --sha S --repo OWNER/NAME [--repo-dir DIR] [--app-url URL] [--main-ref REF]
        exit 0 when infra/gcp at S equals infra/gcp at the commit of the latest successful
        `infra-apply` deployment of main (REF, default refs/remotes/origin/main), and S is not older than the commit production serves (the
        version of URL/api/health); else exit 1 and name the missing apply.
Both write their message to $GITHUB_STEP_SUMMARY when it is set.

`main` is one line of commits. A commit with no infra change carries the app code of the commits
before it, so it also waits for an earlier infra change that is not applied yet. One deploy runs at
a time, in trigger order: after an apply deploys the head of main, a late CI run of an older commit
would roll production back, so a commit older than the one in production never deploys.
The script has no import outside the standard library: the workflow copies it alone from main.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

CI_PATH = ".github/workflows/ci.yml"
INFRA_APPLY_PATH = ".github/workflows/infra-apply.yml"
ENVIRONMENT = "infra-apply"
INFRA = "infra/gcp"
# Enough history to find the latest successful apply behind failed, waiting and superseded ones.
MAX_DEPLOYMENTS = 100

Gh = Callable[[str], Any]


def gh_api(path: str) -> Any:
    out = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True, timeout=60).stdout  # noqa: S603,S607
    return json.loads(out)


def git(repo_dir: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo_dir, *args], check=True, capture_output=True, text=True, timeout=60).stdout.strip()  # noqa: S603,S607


def short(sha: str) -> str:
    return sha[:7]


def latest_applied(deployments: list[dict[str, Any]], statuses_of: Callable[[int], list[dict[str, Any]]]) -> str | None:
    """The commit of the newest deployment whose last status, `inactive` aside, is `success`.

    GitHub documents no order for either list, so both are sorted here: deployments by creation
    time, statuses by id. A superseded apply fails its run, so its last status is `failure`.
    GitHub marks earlier successful deployments of an environment `inactive`: that is not a failure.
    """
    for item in sorted(deployments, key=lambda d: (d.get("created_at") or "", d["id"]), reverse=True):
        states = [s["state"] for s in sorted(statuses_of(item["id"]), key=lambda s: s["id"]) if s["state"] != "inactive"]
        if states and states[-1] == "success":
            return item["sha"]
    return None


def tree(repo_dir: str, sha: str) -> str:
    """The object ID of infra/gcp at SHA, or empty when the folder does not exist there."""
    try:
        return git(repo_dir, "rev-parse", f"{sha}:{INFRA}")
    except subprocess.CalledProcessError:
        return ""


def is_ancestor(repo_dir: str, older: str, newer: str) -> bool:
    try:
        git(repo_dir, "merge-base", "--is-ancestor", older, newer)
    except subprocess.CalledProcessError:
        return False
    return True


def check(repo_dir: str, sha: str, applied: str | None, run_url: Callable[[str], str], deployed: str | None = None) -> tuple[bool, str]:
    """(deploy?, message). RUN_URL gives the "Infra apply" run of a commit; DEPLOYED is the commit in production."""
    if deployed and deployed != sha and is_ancestor(repo_dir, sha, deployed):
        return False, f"{short(sha)} is older than {short(deployed)}, which is already in production: not deployed, so production does not roll back."
    if applied is None:
        return False, (
            f"No successful infra-apply deployment yet, so nothing shows whether {INFRA} of {short(sha)} is live. "
            'First step (ADR-48ca): re-run the latest "Infra apply" run on main and approve its apply job. '
            "When it succeeds, the head of main deploys on its own."
        )
    if tree(repo_dir, sha) == tree(repo_dir, applied):
        return True, f"{INFRA} of {short(sha)} equals {INFRA} applied at {short(applied)}: deploying."
    if is_ancestor(repo_dir, sha, applied):
        return False, (
            f"{short(sha)} is older than the {INFRA} applied at {short(applied)}, so it is not deployed. "
            "The head of main deploys after that apply."
        )
    missing = git(repo_dir, "log", "-1", "--format=%H", sha, "--", INFRA)
    return False, (
        f"{INFRA} of {short(sha)} is not applied yet: commit {short(missing)} changed it, and the last successful "
        f'apply is {short(applied)}. Approve the "Infra apply" run of {short(missing)}: {run_url(missing)}. '
        "When it succeeds, the head of main deploys on its own."
    )


def target(
    trigger_path: str, trigger_sha: str, main_sha: str, ci_succeeded: Callable[[str], bool], deployable: Callable[[str], bool] = lambda _: True
) -> tuple[str | None, str]:
    """(commit to deploy or None, message).

    The deploy-production concurrency group keeps one pending run, and a newer one replaces it. So a
    CI run ships the head of main when the head passed CI and the gate: a late run of an older commit
    that replaces the pending post-apply deploy still ships the newest deployable commit (review 7a169e8).
    """
    if trigger_path == CI_PATH:
        if main_sha != trigger_sha and ci_succeeded(main_sha) and deployable(main_sha):
            return main_sha, f"CI passed on {short(trigger_sha)}; the head of main, {short(main_sha)}, passed CI and the gate: deploying the head."
        return trigger_sha, f"CI passed on {short(trigger_sha)}: deploying it."
    if trigger_path == INFRA_APPLY_PATH:
        if ci_succeeded(main_sha):
            return main_sha, f"Infra applied at {short(trigger_sha)}: deploying the head of main, {short(main_sha)}."
        return None, f"Infra applied, but CI has not passed on the head of main, {short(main_sha)}. Its own CI run deploys it."
    return None, f"Unexpected trigger {trigger_path}: nothing deployed."


def served_version(app_url: str) -> str | None:
    """The commit production serves, from its health answer; None when it cannot be read.

    GitHub's deployment records do not name it: Actions records main's head when a workflow_run run
    starts, and the deploy-event records fail when smoke fails although the new version is live.
    """
    if not app_url:
        return None
    try:
        with urllib.request.urlopen(f"{app_url.rstrip('/')}/api/health", timeout=15) as answer:  # noqa: S310 - the app's own URL
            version = json.load(answer).get("version")
    except (OSError, ValueError, AttributeError):
        version = None
    # It reaches git as an argument: only a full commit id, never an option such as `-x`.
    if isinstance(version, str) and re.fullmatch(r"[0-9a-f]{40}", version):
        return version
    print(f"deploy_gate: the version production serves is unknown ({app_url}/api/health): the rollback guard is skipped.", file=sys.stderr)
    return None


def on_main(repo_dir: str, main_ref: str, deployments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only applies of main: a job of another branch in `infra-apply` must not stand for main's infra."""
    return [d for d in deployments if d.get("ref") == "main" and is_ancestor(repo_dir, d["sha"], main_ref)]


def run_check(
    repo_dir: str, repo: str, sha: str, gh: Gh = gh_api, served: Callable[[], str | None] = lambda: None, main_ref: str = "refs/remotes/origin/main"
) -> tuple[int, str]:
    deployments = on_main(repo_dir, main_ref, gh(f"repos/{repo}/deployments?environment={ENVIRONMENT}&ref=main&per_page={MAX_DEPLOYMENTS}"))
    applied = latest_applied(deployments, lambda ident: gh(f"repos/{repo}/deployments/{ident}/statuses?per_page=100"))
    deployed = served()

    def run_url(commit: str) -> str:
        fallback = 'find its "Infra apply" run in the Actions tab, or apply it locally (infra/README.md)'
        try:
            runs = gh(f"repos/{repo}/actions/workflows/infra-apply.yml/runs?head_sha={commit}&per_page=1")
            found = runs.get("workflow_runs") or []
            return found[0]["html_url"] if found else fallback
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError, KeyError, AttributeError, IndexError):
            return fallback

    ok, message = check(repo_dir, sha, applied, run_url, deployed)
    return (0 if ok else 1), message


def run_target(
    repo_dir: str, repo: str, trigger_path: str, trigger_sha: str, main_ref: str, gh: Gh = gh_api, served: Callable[[], str | None] = lambda: None
) -> tuple[str | None, str]:
    main_sha = git(repo_dir, "rev-parse", main_ref)

    def ci_succeeded(sha: str) -> bool:
        runs = gh(f"repos/{repo}/actions/workflows/ci.yml/runs?head_sha={sha}&event=push&status=success&per_page=1")
        return bool(runs.get("total_count"))

    def deployable(sha: str) -> bool:
        return run_check(repo_dir, repo, sha, gh, served, main_ref)[0] == 0

    return target(trigger_path, trigger_sha, main_sha, ci_succeeded, deployable)


def write_summary(env: Mapping[str, str], text: str) -> None:
    path = env.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(text + "\n")


def main(argv: list[str] | None = None, env: Mapping[str, str] = os.environ, gh: Gh = gh_api) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("target", "check"):
        command = sub.add_parser(name)
        command.add_argument("--repo", required=True)
        command.add_argument("--repo-dir", default=".")
    sub.choices["target"].add_argument("--trigger-path", required=True)
    sub.choices["target"].add_argument("--trigger-sha", required=True)
    sub.choices["target"].add_argument("--main-ref", required=True)
    sub.choices["target"].add_argument("--app-url", default="")
    sub.choices["check"].add_argument("--sha", required=True)
    sub.choices["check"].add_argument("--app-url", default="")
    sub.choices["check"].add_argument("--main-ref", default="refs/remotes/origin/main")
    args = parser.parse_args(argv)
    if args.command == "target":
        sha, message = run_target(args.repo_dir, args.repo, args.trigger_path, args.trigger_sha, args.main_ref, gh, lambda: served_version(args.app_url))
        print(message, file=sys.stderr)
        write_summary(env, message)
        print(f"sha={sha or ''}")
        return 0
    code, message = run_check(args.repo_dir, args.repo, args.sha, gh, lambda: served_version(args.app_url), args.main_ref)
    print(message if code == 0 else f"::error::{message}")
    write_summary(env, message)
    return code


if __name__ == "__main__":
    sys.exit(main())
