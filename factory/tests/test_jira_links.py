"""CHB-257: every Jira key the agent writes on GitHub is a link.

First the rewrite itself, then each way out: `as-agent` (PR bodies, comments, `gh api` fields)
and `triage-review` (its comment and the PR body it edits).
"""

import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
sys.path.insert(0, str(ROOT / "factory" / "review"))

import as_agent
import jira_links
import triage_review as tr
from jira_links import linkify

LINK = "[CHB-7](https://islomar.atlassian.net/browse/CHB-7)"


class LinkifyTest(unittest.TestCase):
    def test_only_the_bare_key_becomes_a_link(self) -> None:
        text = "\n".join(
            [
                "Jira: CHB-7.",
                "In code: `CHB-8`.",
                "```",
                "CHB-9",
                "```",
                "Linked: [CHB-10](https://islomar.atlassian.net/browse/CHB-10).",
                "URL: https://islomar.atlassian.net/browse/CHB-11",
                "Inside words: XCHB-12, CHB-13a, branch CHB-14-slug.",
                "<!-- chb-triage CHB-15 -->",
            ]
        )
        expected = text.replace("Jira: CHB-7.", f"Jira: {LINK}.")
        self.assertEqual(linkify(text), expected)

    def test_several_keys_on_one_line_and_at_its_ends(self) -> None:
        self.assertEqual(
            linkify("CHB-7 and CHB-8"),
            f"{LINK} and [CHB-8](https://islomar.atlassian.net/browse/CHB-8)",
        )

    def test_a_tilde_fence_and_an_unclosed_fence_are_skipped(self) -> None:
        self.assertEqual(linkify("~~~\nCHB-7\n~~~\nCHB-7"), f"~~~\nCHB-7\n~~~\n{LINK}")
        self.assertEqual(linkify("```\nCHB-7"), "```\nCHB-7")

    def test_a_tilde_line_inside_a_backtick_fence_does_not_close_it(self) -> None:
        self.assertEqual(linkify("```\n~~~\nCHB-7\n```"), "```\n~~~\nCHB-7\n```")

    def test_a_longer_fence_closes_only_on_a_run_as_long(self) -> None:
        self.assertEqual(linkify("````\n```\nCHB-7\n````\nCHB-7"), f"````\n```\nCHB-7\n````\n{LINK}")

    def test_a_double_backtick_span_is_skipped(self) -> None:
        self.assertEqual(linkify("``x CHB-7 `` and CHB-7"), f"``x CHB-7 `` and {LINK}")

    def test_angle_brackets_in_prose_are_not_a_tag(self) -> None:
        self.assertEqual(linkify("a < b, see CHB-7, c > d"), f"a < b, see {LINK}, c > d")
        self.assertEqual(linkify("<b>CHB-7</b>"), f"<b>{LINK}</b>")

    def test_running_twice_changes_nothing(self) -> None:
        once = linkify("See CHB-7, `CHB-8`.")
        self.assertEqual(linkify(once), once)

    def test_text_without_keys_is_unchanged(self) -> None:
        text = "## Why\n\nNothing here | a | b |\n"
        self.assertEqual(linkify(text), text)


def _recording_runner() -> Any:
    """A fake subprocess.run that keeps argv and, for each body file, its text at call time."""
    calls: list[dict[str, Any]] = []

    def fake(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        files = {}
        for i, arg in enumerate(command):
            path = None
            if arg in ("--body-file", "-F") and i + 1 < len(command) and "=" not in command[i + 1]:
                path = command[i + 1]
            elif arg.startswith("--body-file="):
                path = arg.split("=", 1)[1]
            elif "=@" in arg and i > 0 and command[i - 1] in ("-F", "--field"):
                path = arg.split("=@", 1)[1]
            if path and path != "-":
                files[path] = Path(path).read_text(encoding="utf-8")
        calls.append({"command": command, "files": files})
        url = "https://github.com/o/r/pull/61\n" if kwargs.get("stdout") == subprocess.PIPE else None
        return subprocess.CompletedProcess(command, 0, url, None)

    fake.calls = calls  # type: ignore[attr-defined]
    return fake


class AsAgentTest(unittest.TestCase):
    env = {"GH_TOKEN": "ghs_agent", as_agent.OPT_OUT_VARIABLE: "1"}

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.body = self.dir / "body.md"
        self.body.write_text("Jira: CHB-7.\n", encoding="utf-8")

    def _run(self, argv: list[str]) -> dict[str, Any]:
        fake = _recording_runner()
        as_agent.run(argv, self.env, runner=fake, out=io.StringIO(), err=io.StringIO())
        return fake.calls[0]

    def _sent_file(self, call: dict[str, Any]) -> str:
        (text,) = call["files"].values()
        return text

    def test_pr_create_edit_and_comment_send_a_linked_body_file_and_leave_the_file_alone(self) -> None:
        for argv in (
            ["gh", "pr", "create", "--title", "CHB-7: t", "--body-file", str(self.body)],
            ["gh", "pr", "edit", "61", "--body-file", str(self.body)],
            ["gh", "pr", "comment", "61", "-F", str(self.body)],
            ["gh", "pr", "edit", "61", f"--body-file={self.body}"],
        ):
            with self.subTest(argv=argv):
                call = self._run(argv)
                self.assertEqual(self._sent_file(call), f"Jira: {LINK}.\n")
                self.assertNotIn(str(self.body), call["files"])
                self.assertEqual(self.body.read_text(encoding="utf-8"), "Jira: CHB-7.\n")
                if argv[2] == "create":
                    self.assertIn("CHB-7: t", call["command"])

    def test_pr_create_and_edit_link_an_inline_body_but_not_the_title(self) -> None:
        call = self._run(["gh", "pr", "create", "--title", "CHB-7: t", "--body", "See CHB-7."])
        self.assertEqual(call["command"][3:], ["--title", "CHB-7: t", "--body", f"See {LINK}."])
        call = self._run(["gh", "pr", "edit", "61", "-b", "See CHB-7.", "--title", "CHB-7"])
        self.assertEqual(call["command"][4:], ["-b", f"See {LINK}.", "--title", "CHB-7"])
        call = self._run(["gh", "pr", "comment", "61", "--body=See CHB-7."])
        self.assertEqual(call["command"][-1], f"--body=See {LINK}.")

    def test_gh_api_body_fields_are_linked_and_other_fields_are_not(self) -> None:
        call = self._run(["gh", "api", "repos/o/r/issues/61/comments", "-f", "body=See CHB-7.", "-f", "title=CHB-7"])
        self.assertEqual(call["command"][3:], ["-f", f"body=See {LINK}.", "-f", "title=CHB-7"])
        call = self._run(["gh", "api", "repos/o/r/issues/61/comments", "-F", f"body=@{self.body}"])
        self.assertEqual(self._sent_file(call), f"Jira: {LINK}.\n")
        self.assertEqual(self.body.read_text(encoding="utf-8"), "Jira: CHB-7.\n")

    def test_a_raw_field_starting_with_at_is_text_not_a_file(self) -> None:
        call = self._run(["gh", "api", "repos/o/r/issues/61/comments", "-f", "body=@user see CHB-7"])
        self.assertEqual(call["command"][3:], ["-f", f"body=@user see {LINK}"])
        call = self._run(["gh", "api", "x", "-f", f"body=@{self.body}"])
        self.assertEqual(call["command"][3:], ["-f", f"body=@{self.body}"])

    def test_pr_review_and_issue_bodies_are_linked(self) -> None:
        for argv in (
            ["gh", "pr", "review", "61", "--comment", "-b", "See CHB-7."],
            ["gh", "issue", "comment", "61", "--body", "See CHB-7."],
            ["gh", "issue", "create", "--title", "CHB-7", "--body", "See CHB-7."],
        ):
            with self.subTest(argv=argv):
                call = self._run(argv)
                self.assertEqual(call["command"][-1], f"See {LINK}.")
                self.assertEqual(call["command"][:-1], argv[:-1])

    def test_other_commands_and_stdin_bodies_are_not_touched(self) -> None:
        for argv in (
            ["git", "commit", "-m", "CHB-7: x"],
            ["gh", "pr", "view", "61", "--body", "CHB-7"],
            ["gh", "pr", "comment", "61", "--body-file", "-"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(as_agent.linkify_argv(argv, self.dir), argv)

    def test_the_temporary_copies_are_removed_after_the_command(self) -> None:
        call = self._run(["gh", "pr", "edit", "61", "--body-file", str(self.body)])
        (path,) = call["files"]
        self.assertFalse(Path(path).exists())


class TriageReviewTest(unittest.TestCase):
    """triage-review links keys in the comment and the PR body it writes."""

    def test_the_comment_and_the_body_carry_links(self) -> None:
        sha = "a" * 40
        finding = tr.Finding(1, "cleanup", "Tests", "x.py:1", "Same as CHB-7.")
        decision = tr.Decision(1, "discard", "tracked in CHB-7")
        sent: list[str] = []

        def gh(args: list[str]) -> str:
            if args[:2] == ["pr", "view"]:
                return "## What\n\nFor CHB-7.\n"
            sent.append(Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8"))
            return ""

        tr.post_triage(gh, "o/r", "61", sha, [finding], [decision])
        body, comment = sent
        self.assertIn(f"For {LINK}.", body)
        self.assertIn(f"tracked in {LINK}", comment)
        self.assertIn(f"<!-- chb-triage reviewed:{sha} -->", comment)
        self.assertEqual(jira_links.linkify(comment), comment)


if __name__ == "__main__":
    unittest.main()
