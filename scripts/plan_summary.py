#!/usr/bin/env python3
"""Turn a Terraform plan into a comment that is safe to show in a public repository (CHB-13).

The repository is public. A plan holds attribute values, and the state holds more: the alert
address and the billing account ID, for example (ADR-3c1f, Consequences). This script reads the
JSON of a plan (`terraform show -json <planfile>`) and keeps three things: the counts of resources
to add, change and destroy, and the address, action and type of each changed resource. It explains
each in plain words from a fixed map of types and actions (CHB-248). It never reads
an attribute value, and it prints and writes nothing else. Subcommands, all used by
`.github/workflows/terraform-plan.yml`:

    summary PLAN_JSON BODY_FILE --sha SHA --run-url URL [--stage pr|main]
                                                          the PR comment of a plan; `main` is the
                                                          plan before the apply (infra-apply.yml)
    failure BODY_FILE --sha SHA --run-url URL             the PR comment of a failed plan
    errors LOG_FILE                                       print only the `Error:` lines of a log
    state-vars STATE_JSON ENV_FILE                        the two required variables, read from the
                                                          state, as `NAME=value` lines; each value
                                                          is masked in the job log first

`state-vars` exists because the plan needs `billing_account` and `alert_email`, and neither is
in the repository. The state holds both, and the planner may read the state. A change of either
value in a pull request is therefore not planned: the plan compares against the applied values.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

MARKER = "<!-- chb-terraform-plan -->"
# The plan of main before the human approves the apply (CHB-252), a comment of its own on the merged PR.
MAIN_MARKER = "<!-- chb-terraform-apply -->"
MAX_LISTED = 100
MAX_ERROR_LINE = 400
LISTED_ACTIONS = ("create", "update", "delete", "replace")
CELL_FORBIDDEN = re.compile(r'[^A-Za-z0-9_.\[\]"/:@=-]')
ERROR_LINE = re.compile(r"^[│╷╵\s]*(Error: .*)$")
REPO = "~/workspace/corporate-hotel-booking"
APPLY_STEPS = f"`make -C {REPO} infra-plan`, then `make -C {REPO} infra-apply`"

# CHB-248: what each resource type is, in plain words, for a reader who does not know Terraform.
# The text comes from the type only, never from an attribute value. A test fails when a type in
# infra/gcp/*.tf has no entry.
RESOURCE_DESCRIPTIONS = {
    "google_artifact_registry_repository": "A store for container images",
    "google_artifact_registry_repository_iam_member": "A permission on a store for container images",
    "google_billing_budget": "A spending budget and its alerts",
    "google_cloud_run_v2_service": "A running app (a Cloud Run service)",
    "google_iam_workload_identity_pool": "A group of GitHub identities that Google Cloud trusts",
    "google_iam_workload_identity_pool_provider": "The rule that decides which GitHub workflows may log in to Google Cloud",
    "google_monitoring_alert_policy": "An alert that emails the human when something goes wrong",
    "google_monitoring_custom_service": "An app as Google Cloud Monitoring sees it, for its reliability target",
    "google_monitoring_notification_channel": "A place where alerts are sent, such as an email address",
    "google_monitoring_slo": "A reliability target of an app",
    "google_monitoring_uptime_check_config": "A check that calls a live app every few minutes",
    "google_project_iam_member": "A permission in the Google Cloud project",
    "google_project_iam_member_remove": "A permission that is kept removed from the Google Cloud project",
    "google_project_service": "A Google Cloud API turned on for the project",
    "google_service_account": "A robot account that a workflow or the app acts as",
    "google_service_account_iam_member": "Who may act as a robot account",
    "google_storage_bucket": "A storage bucket for files",
    "google_storage_bucket_iam_member": "A permission on a storage bucket",
    "terraform_data": "A Terraform check with nothing behind it in Google Cloud",
}
ACTION_MEANINGS = {
    "create": "Created new.",
    "update": "Edited in place: it is not deleted, but what it does may change at once.",
    "delete": "**Deleted.** What it holds or allows is gone.",
    "replace": "**Deleted, then created again.** Anything stored in it is lost.",
}
STATE_VARIABLES = (
    ("TF_VAR_billing_account", "google_billing_budget.monthly", ("billing_account",)),
    ("TF_VAR_alert_email", "google_monitoring_notification_channel.email", ("labels", "email_address")),
)


class StateError(Exception):
    """The state lacks a resource or an attribute that the plan needs as a variable."""


def action_of(actions: list[str]) -> str:
    """One word for a resource change: replace for delete plus create, else the action itself."""
    if "delete" in actions and "create" in actions:
        return "replace"
    return "+".join(actions)


def clean_cell(text: str) -> str:
    return CELL_FORBIDDEN.sub("?", text)


def changes(plan: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Address, action and type of each resource that the plan touches. No-op and read are left out."""
    found = []
    for item in plan.get("resource_changes") or []:
        action = clean_cell(action_of(list((item.get("change") or {}).get("actions") or [])))
        if action in ("no-op", "read", ""):
            continue
        address = clean_cell(str(item.get("address", "?")))
        found.append((address, action, clean_cell(str(item.get("type", "?")))))
    return found


def meaning(resource_type: str, action: str) -> str:
    """What the resource is and what the action does to it, in plain words."""
    what = RESOURCE_DESCRIPTIONS.get(resource_type)
    what = f"{what}." if what else f"No plain-words description yet for `{resource_type}`."
    return f"{what} {ACTION_MEANINGS.get(action, f'Terraform action `{action}`.')}"


def things(count: int, adjective: str = "") -> str:
    noun = "thing" if count == 1 else "things"
    return f"{count} {adjective}{noun}"


def plain_summary(actions: Counter[str], *, stage: str = "pr", run_url: str = "") -> list[str]:
    """The changes as one sentence per kind, and what the human does next. Only called when something changes.

    A replace is one thing deleted and created again, not two things as in Terraform's counts.
    """
    unexplained = sum(n for action, n in actions.items() if action not in ACTION_MEANINGS)
    parts = []
    if actions["create"]:
        parts.append(f"create {things(actions['create'], 'new ')}")
    if actions["update"]:
        parts.append(f"edit {things(actions['update'], 'existing ')}")
    if actions["replace"]:
        parts.append(f"replace {things(actions['replace'])} (delete and create again)")
    if actions["delete"]:
        parts.append(f"delete {things(actions['delete'])}")
    sentences = []
    if parts:
        joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
        opening = "This merge would" if stage == "main" else "After the merge, this PR would"
        sentences.append(f"{opening} {joined} in Google Cloud.")
        if not (actions["create"] or actions["replace"] or actions["delete"] or unexplained):
            sentences.append("Nothing is created or deleted.")
    if unexplained:
        verb = "has" if unexplained == 1 else "have"
        sentences.append(f"{things(unexplained)} {verb} an action this comment cannot explain: read the table below.")
    if stage == "main":
        next_step = f"Nothing changes in Google Cloud until the human approves the `infra-apply` job of [this run]({run_url})."
    else:
        next_step = (
            "Nothing changes in Google Cloud until the human applies it. "
            f"After the merge, on an up-to-date `main`: {APPLY_STEPS}."
        )
    lines = ["In plain words: " + " ".join(sentences), "", next_step]
    lost = actions["delete"] + actions["replace"]
    if lost:
        holds = "Whatever it holds or allows is lost." if lost == 1 else "Whatever they hold or allow is lost."
        if stage == "main":
            advice = (
                "CI refuses it: the `infra-apply` job applies nothing and prints the local command with `ALLOW_DESTROY`. "
                "Apply it locally only if every delete is intended."
            )
        else:
            advice = (
                "A delete is almost always a branch that is behind `main`. Read the rows in bold before merging. "
                f"`make -C {REPO} infra-plan` stops on a delete and names the `ALLOW_DESTROY=...` value to add."
            )
        lines += ["", f"**Warning: {things(lost)} would be deleted. {holds}** {advice}"]
    return lines


def counts(tally: Counter[str]) -> tuple[int, int, int]:
    """Add, change, destroy as Terraform counts them: a replace is one add and one destroy."""
    add = tally["create"] + tally["replace"]
    destroy = tally["delete"] + tally["replace"]
    return add, tally["update"], destroy


def summarize(plan: dict[str, Any], *, sha: str, run_url: str, stage: str = "pr") -> str:
    found = changes(plan)
    tally = Counter(action for _, action, _ in found)
    add, change, destroy = counts(tally)
    on_main = stage == "main"
    lines = [
        MAIN_MARKER if on_main else MARKER,
        "## Terraform plan: `infra/gcp` on `main`" if on_main else "## Terraform plan: `infra/gcp`",
        "",
        f"**{add} to add, {change} to change, {destroy} to destroy**",
        "",
    ]
    if found:
        lines += [*plain_summary(tally, stage=stage, run_url=run_url), ""]
        lines += ["| Resource | Action | What it means |", "|---|---|---|"]
        lines += [
            f"| `{address}` | {action} | {meaning(resource_type, action)} |"
            for address, action, resource_type in found[:MAX_LISTED]
        ]
        if len(found) > MAX_LISTED:
            lines += ["", f"{len(found) - MAX_LISTED} more not listed."]
    else:
        lines += [
            "No changes: Google Cloud already matches `main`. The `infra-apply` job has nothing to apply."
            if on_main
            else "No changes: this PR changes nothing in Google Cloud. The infrastructure matches this branch."
        ]
    lines += [
        "",
        f"Commit `{sha[:7]}`, [run]({run_url}). Read-only plan (`-lock=false`).",
        "Attribute values are not shown: this repository is public (ADR-3c1f).",
    ]
    return "\n".join(lines)


def failure_comment(*, sha: str, run_url: str) -> str:
    return "\n".join(
        [
            MARKER,
            "## Terraform plan: `infra/gcp`",
            "",
            "**The plan failed.** The error lines are in the job log.",
            "",
            f"Commit `{sha[:7]}`, [run]({run_url}). Nothing was applied.",
        ]
    )


def error_lines(log: str) -> list[str]:
    """Only the `Error:` lines of a Terraform log. Plan text and resource values never match."""
    found = []
    for line in log.splitlines():
        match = ERROR_LINE.match(line)
        if match:
            found.append(match.group(1)[:MAX_ERROR_LINE])
    return found


def resource_values(state: dict[str, Any], address: str) -> dict[str, Any] | None:
    root = (state.get("values") or {}).get("root_module") or {}
    for resource in root.get("resources") or []:
        if resource.get("address") == address:
            return resource.get("values") or {}
    return None


def state_variables(state: dict[str, Any]) -> dict[str, str]:
    found = {}
    for name, address, path in STATE_VARIABLES:
        node: Any = resource_values(state, address)
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if not isinstance(node, str) or not node:
            raise StateError(f"the state has no {'.'.join(path)} on {address}")
        found[name] = node
    return found


def read_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_body(path: str, body: str) -> None:
    Path(path).write_text(body + "\n", encoding="utf-8")
    print(body)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("summary", "failure"):
        command = sub.add_parser(name)
        if name == "summary":
            command.add_argument("plan_json")
        command.add_argument("body_file")
        command.add_argument("--sha", required=True)
        command.add_argument("--run-url", required=True)
        if name == "summary":
            command.add_argument("--stage", choices=("pr", "main"), default="pr")
    sub.add_parser("errors").add_argument("log_file")
    state = sub.add_parser("state-vars")
    state.add_argument("state_json")
    state.add_argument("env_file")
    args = parser.parse_args(argv)

    if args.command == "errors":
        for line in error_lines(Path(args.log_file).read_text(encoding="utf-8", errors="replace")):
            print(line)
        return 0
    if args.command == "failure":
        write_body(args.body_file, failure_comment(sha=args.sha, run_url=args.run_url))
        return 0
    try:
        data = read_json(args.plan_json if args.command == "summary" else args.state_json)
    except (OSError, ValueError):
        print(f"::error::{args.command}: the JSON file cannot be read. Nothing is printed from it.")
        return 1
    if args.command == "summary":
        write_body(args.body_file, summarize(data, sha=args.sha, run_url=args.run_url, stage=args.stage))
        return 0
    try:
        variables = state_variables(data)
    except StateError as error:
        print(f"::error::{error}")
        return 1
    if any(re.search(r"[\r\n]", value) for value in variables.values()):
        print("::error::a state value holds a line break and cannot go in an env file")
        return 1
    for value in variables.values():
        print(f"::add-mask::{value}")
    Path(args.env_file).write_text("".join(f"{k}={v}\n" for k, v in variables.items()), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
