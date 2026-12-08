#!/usr/bin/env python3
"""Decide whether CI applies infra/gcp on main (CHB-252, ADR-48ca).

`.github/workflows/infra-apply.yml` plans main twice: once read-only before the human's approval
(job `plan`), once as the applier after it (job `apply`). This script compares the two by a
fingerprint of the addresses and actions, never by attribute values, and refuses what CI must not
apply. Subcommands:

    fingerprint PLAN_JSON                   print the SHA-256 of the sorted address and action lines
    check PLAN_JSON --expected DIGEST       print `apply` or `nothing`; exit 1 with the reason when
                                            the plan differs, deletes, replaces, changes the budget,
                                            or has an action this script does not know
    newer SHA LATEST CHANGED [--run-url URL]
                                            print `go` when no commit on main after SHA changed
                                            infra/gcp (CHANGED: how many infra/gcp files differ
                                            between SHA and main), else `skip` and LATEST, the
                                            newest commit on main that changed infra/gcp

Deletes, replaces and budget changes stay a local apply by the human (`make infra-plan`, then
`make infra-apply`; `scripts/infra_guard.py`). After that apply, a re-run of the job plans no
change and passes: `nothing` wins over a fingerprint that no longer matches.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from plan_summary import REPO, changes  # noqa: E402

APPLIES = ("create", "update")
# The applier has no role on the billing account (ADR-48ca): the human applies a budget change.
LOCAL_ONLY_TYPES = ("google_billing_budget",)


class Refused(Exception):
    """CI must not apply this plan. The message says why and what the human does instead."""


def lines(plan: dict[str, Any]) -> list[str]:
    return sorted(f"{address} {action}" for address, action, _ in changes(plan))


def fingerprint(plan: dict[str, Any]) -> str:
    return hashlib.sha256("\n".join(lines(plan)).encode()).hexdigest()


def local_steps(allow: list[str]) -> str:
    suffix = f" ALLOW_DESTROY='{','.join(sorted(allow))}'" if allow else ""
    return (
        f"git -C {REPO} pull --ff-only\n"
        f"make -C {REPO} infra-plan{suffix}\n"
        f"make -C {REPO} infra-apply{suffix}\n"
        "Then re-run this job: it finds nothing to do and passes."
    )


def decide(plan: dict[str, Any], expected: str) -> str:
    found = changes(plan)
    if not found:
        return "nothing"
    lost = [address for address, action, _ in found if action in ("delete", "replace")]
    local = [address for address, _, kind in found if kind in LOCAL_ONLY_TYPES]
    unknown = [f"{address} ({action})" for address, action, _ in found if action not in (*APPLIES, "delete", "replace")]
    if unknown:
        raise Refused(
            "The plan has actions this job does not apply: " + ", ".join(unknown) + ".\n"
            "Read the plan locally and apply it there:\n" + local_steps([])
        )
    if lost or local:
        reasons = []
        if lost:
            reasons.append("deletes or replaces " + ", ".join(lost))
        if local:
            reasons.append("changes the budget (" + ", ".join(local) + "), which the applier cannot read or write")
        raise Refused(
            "CI does not apply a plan that " + " and ".join(reasons) + ".\n"
            "If the change is intended, the human applies it locally:\n" + local_steps(lost)
        )
    if fingerprint(plan) != expected:
        raise Refused(
            "The plan after the approval differs from the plan you approved (job `plan`). "
            "Something changed in between. Nothing is applied. Re-run the whole workflow to plan and approve again."
        )
    return "apply"


def newer(sha: str, latest: str, changed: str, run_url: str) -> str | None:
    """None when no commit on main after SHA changed infra/gcp; else the message that names the newer one.

    SHA is the head of the push. Its own commit need not touch infra/gcp: a merge-queue batch or a
    multi-commit push runs once, for its head. So the question is what changed after SHA, not
    whether SHA is the latest infra commit.
    """
    if not changed.isdigit():
        raise Refused("What changed in infra/gcp on main after this commit is unknown. Nothing is applied.")
    if int(changed) == 0:
        return None
    if not latest:
        raise Refused("A newer commit on main changed infra/gcp, but it cannot be named. Nothing is applied.")
    where = f": {run_url}" if run_url else ""
    return (
        f"Commit {latest[:7]} on main changed infra/gcp after {sha[:7]}. "
        f"Applying {sha[:7]} would undo it, so this run applies nothing. The run of the push that holds {latest[:7]} applies both{where}"
    )


def read_plan(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("fingerprint").add_argument("plan_json")
    check = sub.add_parser("check")
    check.add_argument("plan_json")
    check.add_argument("--expected", required=True)
    order = sub.add_parser("newer")
    order.add_argument("sha")
    order.add_argument("latest")
    order.add_argument("changed")
    order.add_argument("--run-url", default="")
    args = parser.parse_args(argv)
    try:
        if args.command == "newer":
            message = newer(args.sha, args.latest, args.changed, args.run_url)
            if message:
                print(f"::notice::{message}")
            print("skip" if message else "go")
            return 0
        try:
            plan = read_plan(args.plan_json)
        except (OSError, ValueError):
            print("::error::The plan JSON cannot be read. Nothing is printed from it.")
            return 1
        if args.command == "fingerprint":
            print(fingerprint(plan))
            return 0
        print(decide(plan, args.expected))
        return 0
    except Refused as refusal:
        first, _, rest = str(refusal).partition("\n")
        print(f"::error::{first}")
        if rest:
            print(rest)
        return 1


if __name__ == "__main__":
    sys.exit(main())
