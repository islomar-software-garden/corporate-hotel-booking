#!/usr/bin/env python3
"""Judge an OWASP ZAP baseline JSON report against .zap/rules.tsv (CHB-25). Stdlib only.

ZAP treats an alert of a rule missing from its config file as a WARN and has no option to fail on
it. This script does: an alert passes only when its rule is listed as IGNORE or WARN, with a reason.
An alert of an unlisted rule or of a FAIL rule fails, and so does a missing or broken report.
It writes a Markdown table of every alert to --summary (the run summary in CI).

Usage: zap_alerts.py REPORT_JSON RULES_TSV [--summary FILE]
Exit: 0 when every alert is allowed, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ALLOWED = {"IGNORE", "WARN"}
# INFO is left out on purpose: this script could not tell an INFO rule from a missing one.
ACTIONS = ALLOWED | {"FAIL", "OUTOFSCOPE"}


class RulesError(ValueError):
    """The rules file breaks the format this repository requires."""


def read_rules(text: str) -> dict[str, tuple[str, str]]:
    """Rule id -> (action, reason). Columns: id, action, (name), reason; tab-separated."""
    rules: dict[str, tuple[str, str]] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split("\t")
        rule, action = fields[0].strip(), fields[1].strip() if len(fields) > 1 else ""
        if action not in ACTIONS:
            raise RulesError(f"line {number}: unknown action {action!r} for rule {rule}")
        if action == "OUTOFSCOPE":
            continue
        if rule == "*":
            # ZAP would apply it to every rule; this script judges rule by rule and would disagree.
            raise RulesError(f"line {number}: a default line (*) is only allowed with OUTOFSCOPE")
        reason = fields[3].strip() if len(fields) > 3 else ""
        if action in ALLOWED and not reason:
            raise RulesError(f"line {number}: rule {rule} is {action} without a reason (fourth column)")
        if rule in rules:
            raise RulesError(f"line {number}: rule {rule} is listed twice")
        rules[rule] = (action, reason)
    return rules


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|")


def alerts(report: dict) -> list[dict]:
    return [alert for site in report.get("site", []) for alert in site.get("alerts", [])]


def verdict(alert: dict, rules: dict[str, tuple[str, str]]) -> str:
    action = rules.get(str(alert.get("pluginid")), ("", ""))[0]
    if action in ALLOWED:
        return action
    return "FAIL" if action == "FAIL" else "FAIL (not in .zap/rules.tsv)"


def summary(found: list[dict], rules: dict[str, tuple[str, str]]) -> str:
    if not found:
        return "## ZAP baseline\n\nNo alerts.\n"
    lines = ["## ZAP baseline", "", "| Rule | Alert | Risk | Count | Verdict |", "|---|---|---|---|---|"]
    for alert in sorted(found, key=lambda a: (verdict(a, rules) in ALLOWED, str(a.get("pluginid")))):
        lines.append(
            f"| {_cell(alert.get('pluginid'))} | {_cell(alert.get('name'))} | {_cell(alert.get('riskdesc'))}"
            f" | {_cell(alert.get('count'))} | {verdict(alert, rules)} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report")
    parser.add_argument("rules")
    parser.add_argument("--summary")
    args = parser.parse_args(argv)
    try:
        rules = read_rules(Path(args.rules).read_text(encoding="utf-8"))
        found = alerts(json.loads(Path(args.report).read_text(encoding="utf-8")))
    except (OSError, ValueError, AttributeError) as error:
        print(f"zap_alerts: {error}", file=sys.stderr)
        return 1
    text = summary(found, rules)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    else:
        print(text)
    failed = [a for a in found if verdict(a, rules) not in ALLOWED]
    for alert in failed:
        print(f"zap_alerts: rule {alert.get('pluginid')} ({alert.get('name')}) is not allowed by .zap/rules.tsv", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
