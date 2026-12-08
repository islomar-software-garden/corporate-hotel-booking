"""Turn bare Jira keys into Markdown links in text the agent sends to GitHub (CHB-257).

GitHub's autolink for `CHB-` does not render in every body, so the agent writes the links itself.
Skipped: code fences, code spans, existing Markdown links, URLs, HTML tags and comments,
and keys inside words (`XCHB-1`, `CHB-12a`, a branch `CHB-12-slug`). Running it twice changes nothing.
Not protected: indented code blocks (4 spaces). Write code in a fence or a code span.
"""

from __future__ import annotations

import re

BROWSE = "https://islomar.atlassian.net/browse/"
KEY = re.compile(r"(?<![\w/\[-])CHB-(\d+)(?![\w\]-])")
# Kept as they are: a code span, a Markdown link, an HTML comment, a tag, a URL.
# A code span opens and closes with backtick runs of the same length.
SKIP = re.compile(r"(`+)[^\n]*?(?<!`)\1(?!`)|\[[^\]\n]*\]\([^)\n]*\)|<!--.*?-->|</?[A-Za-z][^>\n]*>|https?://\S+")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")


def _link(match: re.Match[str]) -> str:
    key = f"CHB-{match.group(1)}"
    return f"[{key}]({BROWSE}{key})"


def _link_line(line: str) -> str:
    parts, pos = [], 0
    for kept in SKIP.finditer(line):
        parts += [KEY.sub(_link, line[pos : kept.start()]), kept.group(0)]
        pos = kept.end()
    return "".join([*parts, KEY.sub(_link, line[pos:])])


def linkify(text: str) -> str:
    """`text` with every bare CHB-<n> as a link to its Jira ticket."""
    out: list[str] = []
    fence: str | None = None
    for line in text.split("\n"):
        opener = FENCE.match(line)
        if fence:
            if opener and opener.group(1)[0] == fence[0] and len(opener.group(1)) >= len(fence):
                fence = None
            out.append(line)
            continue
        if opener:
            fence = opener.group(1)
            out.append(line)
            continue
        out.append(_link_line(line))
    return "\n".join(out)
