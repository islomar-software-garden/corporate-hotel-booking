"""CHB-205: an auto-merge PR that is still open after 24 hours is reported on the PR, with the reason."""

import contextlib
import io
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import stuck_prs as sp

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
BOT = {"login": "github-actions", "__typename": "Bot"}


def _check(name: str, conclusion: str | None = "SUCCESS") -> dict:
    return {"__typename": "CheckRun", "name": name, "conclusion": conclusion}


def _node(hours: float = 25, checks: tuple[dict, ...] = (_check("backend"),), **changes: object) -> dict:
    """An approved, green PR with auto-merge on."""
    node: dict = {
        "number": 7,
        "url": "https://github.com/o/r/pull/7",
        "createdAt": (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mergeable": "MERGEABLE",
        "reviewDecision": "APPROVED",
        "isInMergeQueue": False,
        "autoMergeRequest": {"enabledAt": "2026-12-01T11:00:00Z"},
        "reviewThreads": {"nodes": [{"isResolved": True}]},
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": list(checks)}}}}]},
        "timelineItems": {"nodes": []},
        "comments": {"nodes": []},
    }
    node.update(changes)
    return node


def _removed(reason: str = "failed_checks") -> dict:
    return {"nodes": [{"__typename": "RemovedFromMergeQueueEvent", "reason": reason}]}


def _answer(*nodes: dict) -> dict:
    return {"data": {"repository": {"pullRequests": {"nodes": list(nodes)}}}}


class ReasonsTest(unittest.TestCase):
    def test_a_failing_check_is_named(self) -> None:
        checks = (_check("backend"), _check("supply-chain", "FAILURE"))
        self.assertEqual(sp.reasons(_node(checks=checks)), ["failing check: supply-chain"])

    def test_every_failing_check_is_named_once_in_order(self) -> None:
        checks = (_check("triage", "TIMED_OUT"), _check("e2e", "FAILURE"), _check("e2e", "CANCELLED"), _check("x", "SKIPPED"), _check("y", "NEUTRAL"), _check("z", None))
        self.assertEqual(sp.reasons(_node(checks=checks)), ["failing check: e2e", "failing check: triage"])

    def test_a_cancelled_run_counts_only_when_no_run_of_that_name_succeeded(self) -> None:
        # #176 and #183 merged with cancelled runs: a newer run of the same check had replaced them.
        replaced = (_check("e2e", "CANCELLED"), _check("e2e"), _check("backend"), _check("backend", "STALE"))
        self.assertEqual(sp.reasons(_node(checks=replaced)), ["no known reason"])
        self.assertEqual(sp.reasons(_node(checks=(_check("e2e", "CANCELLED"),))), ["failing check: e2e"])

    def test_a_failed_run_counts_also_next_to_a_green_one(self) -> None:
        # supply-chain runs once per event; a failed run of the head keeps the required check red.
        checks = (_check("supply-chain", "FAILURE"), _check("supply-chain"))
        self.assertEqual(sp.reasons(_node(checks=checks)), ["failing check: supply-chain"])

    def test_a_failing_commit_status_is_named(self) -> None:
        checks = ({"__typename": "StatusContext", "context": "ci/x", "state": "ERROR"}, {"__typename": "StatusContext", "context": "ci/y", "state": "SUCCESS"})
        self.assertEqual(sp.reasons(_node(checks=checks)), ["failing check: ci/x"])

    def test_a_review_is_required(self) -> None:
        self.assertEqual(sp.reasons(_node(reviewDecision="REVIEW_REQUIRED")), ["review required"])
        self.assertEqual(sp.reasons(_node(reviewDecision="CHANGES_REQUESTED")), ["changes requested"])

    def test_unresolved_review_threads(self) -> None:
        # CHB-217: #142 waited for hours, approved and green, on two unresolved threads.
        threads = {"nodes": [{"isResolved": False}, {"isResolved": True}, {"isResolved": False}]}
        self.assertEqual(sp.reasons(_node(reviewThreads=threads)), ["unresolved review threads"])

    def test_a_conflict(self) -> None:
        self.assertEqual(sp.reasons(_node(mergeable="CONFLICTING")), ["conflict"])

    def test_removed_from_the_merge_queue(self) -> None:
        # #199 on 2026-12-02: approved and green, removed from the queue, auto-merge switched off by GitHub.
        node = _node(autoMergeRequest=None, timelineItems=_removed())
        self.assertEqual(sp.reasons(node), ["removed from the merge queue (failed_checks), auto-merge is off"])

    def test_a_removal_is_no_reason_once_auto_merge_is_on_or_the_pr_is_queued_again(self) -> None:
        self.assertEqual(sp.reasons(_node(timelineItems=_removed())), ["no known reason"])
        self.assertEqual(sp.reasons(_node(autoMergeRequest=None, isInMergeQueue=True, timelineItems=_removed())), ["no known reason"])

    def test_a_removal_is_no_reason_when_auto_merge_was_switched_off_later(self) -> None:
        # The query asks for the last event that touched auto-merge or the queue.
        for event in ("AutoMergeDisabledEvent", "AutoSquashEnabledEvent"):
            with self.subTest(event=event):
                node = _node(autoMergeRequest=None, timelineItems={"nodes": [{"__typename": event}]})
                self.assertEqual(sp.reasons(node), ["auto-merge is off"])
        for item_type in ("REMOVED_FROM_MERGE_QUEUE_EVENT", "AUTO_MERGE_DISABLED_EVENT", "AUTO_MERGE_ENABLED_EVENT", "AUTO_SQUASH_ENABLED_EVENT"):
            self.assertIn(item_type, sp.QUERY)

    def test_auto_merge_was_never_on(self) -> None:
        self.assertEqual(sp.reasons(_node(autoMergeRequest=None)), ["auto-merge is off"])

    def test_no_known_reason(self) -> None:
        self.assertEqual(sp.reasons(_node()), ["no known reason"])
        self.assertEqual(sp.reasons(_node(commits={"nodes": [{"commit": {"statusCheckRollup": None}}]})), ["no known reason"])

    def test_several_reasons_are_all_given(self) -> None:
        node = _node(checks=(_check("e2e", "FAILURE"),), mergeable="CONFLICTING", reviewDecision="REVIEW_REQUIRED")
        self.assertEqual(sp.reasons(node), ["failing check: e2e", "review required", "conflict"])

    def test_text_from_github_cannot_leave_its_code_span_or_line(self) -> None:
        found = sp.reasons(_node(checks=(_check("a`@someone\n<!-- x -->" + "y" * 500, "FAILURE"),)))
        self.assertEqual(len(found), 1)
        self.assertNotRegex(found[0], r"[`\n<>]")
        self.assertLessEqual(len(found[0]), 130)


class StuckTest(unittest.TestCase):
    def test_a_pr_of_25_hours_is_listed_and_one_of_23_hours_is_not(self) -> None:
        found = sp.stuck([_node(hours=25, number=9), _node(hours=23, number=8), _node(hours=30, number=7)], NOW)
        self.assertEqual([pr.number for pr in found], [7, 9])

    def test_the_query_asks_for_open_prs_with_the_auto_merge_label(self) -> None:
        self.assertIn("states: OPEN", sp.QUERY)
        self.assertIn('labels: ["dependencies:auto-merge"]', sp.QUERY)


class FakeGh:
    """Answers the read from a list (the last one repeats) and records the comments."""

    def __init__(self, *reads: dict, fail: str = "") -> None:
        self.reads, self.fail = list(reads), fail
        self.comments: list[tuple[str, str]] = []

    def __call__(self, args: list[str]) -> object:
        if "graphql" in args:
            if self.fail == "read":
                raise sp.GhError("HTTP 502")
            return self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        path = next(a for a in args if a.startswith("repos/"))
        if self.fail and self.fail in path:
            raise sp.GhError("HTTP 403")
        self.comments.append((path, next(a for a in args if a.startswith("body=")).removeprefix("body=")))
        return {}


def _run(gh: FakeGh, dry_run: bool = False) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = sp.run("o/r", NOW, gh, sleep=lambda _: None, dry_run=dry_run)
    return code, out.getvalue()


FAILING = (_check("supply-chain", "FAILURE"),)


class RunTest(unittest.TestCase):
    def _first_comment(self) -> str:
        gh = FakeGh(_answer(_node(checks=FAILING)))
        _run(gh)
        return gh.comments[0][1]

    def test_a_new_reason_gets_one_comment_that_mentions_the_human(self) -> None:
        gh = FakeGh(_answer(_node(checks=FAILING)))

        code, out = _run(gh)

        self.assertEqual(code, 0)
        self.assertEqual([path for path, _ in gh.comments], ["repos/o/r/issues/7/comments"])
        body = gh.comments[0][1]
        self.assertIn(f"@{sp.agreement.HUMAN_LOGIN}", body)
        self.assertIn("- `failing check: supply-chain`", body)
        self.assertIn("#7: failing check: supply-chain", out)

    def test_the_same_reason_gets_no_second_comment(self) -> None:
        comments = {"nodes": [{"author": BOT, "body": self._first_comment()}, {"author": BOT, "body": "a plan"}]}
        gh = FakeGh(_answer(_node(checks=FAILING, comments=comments)))

        code, out = _run(gh)

        self.assertEqual((code, gh.comments), (0, []))
        self.assertIn("#7: failing check: supply-chain", out)

    def test_another_reason_gets_a_new_comment(self) -> None:
        comments = {"nodes": [{"author": BOT, "body": self._first_comment()}]}
        gh = FakeGh(_answer(_node(mergeable="CONFLICTING", comments=comments)))

        _run(gh)

        self.assertEqual(len(gh.comments), 1)

    def test_a_comment_by_another_account_with_the_same_text_does_not_count(self) -> None:
        for author in ({"login": "someone", "__typename": "User"}, {"login": "github-actions", "__typename": "User"}, None):
            with self.subTest(author=author):
                gh = FakeGh(_answer(_node(checks=FAILING, comments={"nodes": [{"author": author, "body": self._first_comment()}]})))
                _run(gh)
                self.assertEqual(len(gh.comments), 1)

    def test_an_empty_list_says_so(self) -> None:
        gh = FakeGh(_answer(_node(hours=1)))

        code, out = _run(gh)

        self.assertEqual((code, gh.comments), (0, []))
        self.assertIn("No stuck", out)

    def test_a_dry_run_lists_and_writes_nothing(self) -> None:
        gh = FakeGh(_answer(_node(checks=FAILING)))

        _, out = _run(gh, dry_run=True)

        self.assertEqual(gh.comments, [])
        self.assertIn("#7: failing check: supply-chain", out)

    def test_mergeable_unknown_is_read_again_before_deciding(self) -> None:
        gh = FakeGh(_answer(_node(mergeable="UNKNOWN")), _answer(_node(mergeable="CONFLICTING")))

        _, out = _run(gh)

        self.assertIn("#7: conflict", out)

    def test_a_failed_comment_goes_on_with_the_next_pr_and_fails_the_run(self) -> None:
        gh = FakeGh(_answer(_node(checks=FAILING), _node(number=8, checks=FAILING)), fail="issues/7/")

        code, out = _run(gh)

        self.assertEqual(code, 1)
        self.assertEqual([path for path, _ in gh.comments], ["repos/o/r/issues/8/comments"])
        self.assertIn("::error::#7: HTTP 403", out)

    def test_a_failed_or_incomplete_read_fails_the_run(self) -> None:
        self.assertEqual(_run(FakeGh(_answer(), fail="read"))[0], 1)
        self.assertEqual(_run(FakeGh({"data": {"repository": None}}))[0], 1)
        self.assertEqual(_run(FakeGh({**_answer(), "errors": [{"message": "x"}]}))[0], 1)

    def test_refuses_a_repository_that_is_not_owner_slash_name(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sp.main(["--repo", "not a repo"]), 2)


class WorkflowTest(unittest.TestCase):
    TEXT = (ROOT / ".github/workflows/stuck-prs.yml").read_text()

    def test_it_runs_daily_and_by_hand_with_the_job_token_only(self) -> None:
        self.assertRegex(self.TEXT, r'(?m)^    - cron: "\d+ \d+ \* \* \*"')
        self.assertRegex(self.TEXT, r"(?m)^  workflow_dispatch:")
        self.assertNotIn("secrets.", self.TEXT)
        self.assertNotIn("environment:", self.TEXT)

    def test_the_job_can_write_only_to_pull_requests(self) -> None:
        self.assertEqual(re.findall(r"(?m)^\s+([a-z-]+): write", self.TEXT), ["pull-requests"])


if __name__ == "__main__":
    unittest.main()
