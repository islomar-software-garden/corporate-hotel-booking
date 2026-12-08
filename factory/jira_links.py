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
SKIP = re.compile(r"(`[^`\n]*`|\[[^\]\n]*\]\([^)\n]*\)|<!--.*?-->|<[^>\n]*>|https?://\S+)")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")


def _link(match: re.Match[str]) -> str:
    key = f"CHB-{match.group(1)}"
    return f"[{key}]({BROWSE}{key})"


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
        parts = SKIP.split(line)
        for i in range(0, len(parts), 2):
            parts[i] = KEY.sub(_link, parts[i])
        out.append("".join(parts))
    return "\n".join(out)
