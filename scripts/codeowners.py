"""Read `.github/CODEOWNERS` with GitHub's rules. Stdlib only.

GitHub's rules (docs.github.com, "About code owners", "CODEOWNERS syntax"): patterns
follow gitignore, the last matching pattern wins, and a pattern with no owners leaves
the file without a code owner. `!` and `[ ]` do not work.

Used by scripts/dependabot_why.py (CHB-264) and scripts/tests/test_codeowners.py.
"""

from __future__ import annotations

import re
from typing import NamedTuple

# Pattern syntax GitHub does not support; the matcher raises instead of guessing.
UNSUPPORTED = ("\\", "[", "]", "!")


class Rule(NamedTuple):
    regex: re.Pattern[str]
    owners: list[str]
    line: str


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    """A regex for the repository-relative paths a CODEOWNERS pattern matches.

    Supported: a leading `/` (anchored), a trailing `/` (directory), `*`, `?` and `**`.
    A wildcard in the last segment does not reach nested files (GitHub's `docs/*`
    example). Escapes, `!` and `[ ]` raise: GitHub does not support them, and this
    matcher does not guess.
    """
    if any(char in pattern for char in UNSUPPORTED):
        raise ValueError(f"CODEOWNERS pattern this matcher cannot model: {pattern}")
    directory = pattern.endswith("/")
    body = pattern.strip("/")
    # gitignore: a slash at the start or in the middle anchors the pattern at the root.
    anchored = pattern.startswith("/") or "/" in body
    regex = ""
    i = 0
    while i < len(body):
        if body.startswith("**/", i):
            regex += "(?:.*/)?"
            i += 3
        elif body.startswith("/**", i) and i + 3 == len(body):
            regex += "/.*"
            i += 3
        elif body.startswith("**", i):
            regex += ".*"
            i += 2
        elif body[i] == "*":
            regex += "[^/]*"
            i += 1
        elif body[i] == "?":
            regex += "[^/]"
            i += 1
        else:
            regex += re.escape(body[i])
            i += 1
    prefix = "" if anchored else "(?:.*/)?"
    # A pattern that names a directory covers everything below it. One ending in `/`
    # matches only a directory, so it needs something below it. GitHub's example says
    # `docs/*` does not match nested files, so a wildcard last segment stops there.
    if directory:
        suffix = "/.*"
    elif "*" in body.rsplit("/", 1)[-1]:
        suffix = ""
    else:
        suffix = "(?:/.*)?"
    return re.compile(f"{prefix}{regex}{suffix}")


def parse(text: str) -> list[Rule]:
    rules = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        pattern, *owners = line.split()
        rules.append(Rule(_pattern_regex(pattern), owners, " ".join([pattern, *owners])))
    return rules


def rule_of(path: str, rules: list[Rule]) -> Rule | None:
    """The last matching rule; None when no pattern matches."""
    found = None
    for rule in rules:
        if rule.regex.fullmatch(path):
            found = rule
    return found


def owners_of(path: str, rules: list[Rule]) -> list[str] | None:
    """Owners from the last matching pattern; None when no pattern matches."""
    rule = rule_of(path, rules)
    return None if rule is None else rule.owners
