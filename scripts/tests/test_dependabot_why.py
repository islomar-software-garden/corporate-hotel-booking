"""A Dependabot PR that waits for the human says why, in one comment (CHB-264)."""

import io
import json
import sys
import unittest
from unittest import mock
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dependabot_why as why  # noqa: E402

REPO = "org/repo"
HEAD = "a" * 40
HUMAN = "islomar"
CODEOWNERS = "/.github/ @islomar\n/scripts/ @islomar\n/infra/**/versions.tf\n"
REQUIRED = ("backend", "frontend", "e2e", "supply-chain", "triage", "dependency-review")
REAL_CODEOWNERS = (Path(__file__).resolve().parents[2] / ".github" / "CODEOWNERS").read_text()


def bot_comment(body, comment_id=7, login="github-actions[bot]", kind="Bot"):
    return {"id": comment_id, "body": body, "user": {"login": login, "type": kind}}


class FakeGh:
    """Answers the reads of dependabot_why and records the writes."""

    def __init__(self, files=(), labels=(), reviews=(), runs=(), comments=(), auto_merge=None, author="dependabot[bot]"):
        self.pr = {
            "number": 252,
            "state": "open",
            "user": {"login": author},
            "head": {"sha": HEAD, "repo": {"full_name": REPO}},
            "labels": [{"name": name} for name in labels],
            "auto_merge": auto_merge,
        }
        self.files = [{"filename": name} for name in files]
        self.reviews = list(reviews)
        self.runs = list(runs)
        self.comments = list(comments)
        self.writes = []

    def __call__(self, args):
        if args[:2] == ["api", "-X"]:
            self.writes.append((args[2], args[3], args[5].removeprefix("body=")))
            return {}
        path = args[-1]
        if path == f"repos/{REPO}/pulls/252":
            return self.pr
        if path.startswith(f"repos/{REPO}/pulls/252/files"):
            return [self.files]
        if path.startswith(f"repos/{REPO}/pulls/252/reviews"):
            return [self.reviews]
        if path.startswith(f"repos/{REPO}/commits/{HEAD}/check-runs"):
            return [{"check_runs": self.runs}]
        if path.startswith(f"repos/{REPO}/issues/252/comments"):
            return [self.comments]
        if path.startswith(f"repos/{REPO}/commits/{HEAD}/pulls"):
            return [[self.pr]]
        if path == f"repos/{REPO}/rules/branches/main":
            contexts = [{"context": name} for name in REQUIRED]
            return [{"type": "pull_request"}, {"type": "required_status_checks", "parameters": {"required_status_checks": contexts}}]
        raise AssertionError(f"unexpected gh call: {args}")


def run(gh, classified=why.Classified((), False), codeowners=CODEOWNERS):
    with redirect_stdout(io.StringIO()):
        return why.run(REPO, 252, HUMAN, codeowners, gh, classified)


class CodeOwnerTest(unittest.TestCase):
    def test_a_workflow_file_names_the_file_and_the_codeowners_line(self):
        gh = FakeGh(files=[".github/workflows/ci.yml"])
        self.assertEqual(run(gh, codeowners=REAL_CODEOWNERS), 0)
        [(method, path, body)] = gh.writes
        self.assertEqual((method, path), ("POST", f"repos/{REPO}/issues/252/comments"))
        self.assertIn(why.MARKER, body)
        self.assertIn("@islomar", body)
        self.assertIn("**Code owner review.**", body)
        self.assertIn("`.github/workflows/ci.yml`, CODEOWNERS line `/.github/ @islomar`", body)
        self.assertIn("approve the pull request", body)

    def test_files_without_a_code_owner_need_no_comment(self):
        gh = FakeGh(files=["frontend/package.json", "infra/gcp/versions.tf"])
        self.assertEqual(run(gh, codeowners=REAL_CODEOWNERS), 0)
        self.assertEqual(gh.writes, [])

    def test_the_human_approval_of_the_head_ends_the_wait(self):
        approval = {"user": {"login": HUMAN}, "state": "APPROVED", "commit_id": HEAD, "submitted_at": "2026-12-09T10:00:00Z"}
        gh = FakeGh(files=[".github/workflows/ci.yml"], reviews=[approval])
        run(gh)
        self.assertEqual(gh.writes, [])


class GuardTest(unittest.TestCase):
    def test_an_unknown_update_type_names_the_guard(self):
        gh = FakeGh(files=["frontend/package.json"])
        run(gh, why.Classified(["jsdom: unknown update type version-update:semver-other"], False))
        [(_, _, body)] = gh.writes
        self.assertIn("**Unknown update type.**", body)
        self.assertIn("`update_risks`", body)
        self.assertIn("`jsdom: unknown update type version-update:semver-other`", body)
        self.assertIn("dependabot-approved-merge.yml", body)

    def test_a_later_run_without_the_classify_job_keeps_the_guard_lines(self):
        first = FakeGh(files=["frontend/package.json"])
        run(first, why.Classified(["jsdom: unknown update type none"], False))
        body = first.writes[0][2]
        later = FakeGh(files=["frontend/package.json"], labels=[why.NEEDS_HUMAN], comments=[bot_comment(body)])
        run(later, classified=None)
        self.assertEqual(later.writes, [], "same reasons, same text: nothing to edit")

    def test_without_guard_lines_the_label_still_names_the_guard(self):
        gh = FakeGh(labels=[why.NEEDS_HUMAN])
        run(gh, classified=None)
        self.assertIn("dependencies:needs-human", gh.writes[0][2])

    def test_crafted_names_cannot_forge_the_marker(self):
        gh = FakeGh()
        run(gh, why.Classified(["x` <!-- chb-dependabot-why --> `y"], False))
        body = gh.writes[0][2]
        self.assertEqual(body.count("<!--"), 2, "only the marker and the guard data")
        self.assertNotIn("x`", body)


class AutoMergeTest(unittest.TestCase):
    def test_a_pr_that_merges_without_the_human_gets_no_comment(self):
        gh = FakeGh(files=["frontend/package.json", "frontend/package-lock.json"], auto_merge={"merge_method": "squash"})
        self.assertEqual(run(gh, codeowners=REAL_CODEOWNERS), 0)
        self.assertEqual(gh.writes, [])

    def test_a_safe_update_without_auto_merge_says_merge_by_hand(self):
        gh = FakeGh(files=["frontend/package.json"])
        run(gh, why.Classified((), True))
        self.assertIn("merge by hand", gh.writes[0][2])

    def test_after_the_classify_job_auto_merge_is_read_from_the_pr(self):
        existing = [bot_comment(why.MARKER + "\nold text")]
        off = FakeGh(comments=existing)
        run(off, classified=None)
        self.assertIn("**Auto-merge is off.**", off.writes[0][2])
        on = FakeGh(comments=existing, auto_merge={"merge_method": "squash"})
        run(on, classified=None)
        self.assertIn("Nothing on this pull request waits", on.writes[0][2])

    def test_a_check_finishing_before_the_classify_job_starts_no_comment(self):
        gh = FakeGh()  # auto-merge not on yet, no comment yet
        run(gh, classified=None)
        self.assertEqual(gh.writes, [])

    def test_an_approved_needs_human_update_without_auto_merge_still_waits(self):
        approval = {"user": {"login": HUMAN}, "state": "APPROVED", "commit_id": HEAD}
        gh = FakeGh(labels=[why.NEEDS_HUMAN], reviews=[approval], comments=[bot_comment(why.MARKER + "\nold text")])
        run(gh, classified=None)
        body = gh.writes[0][2]
        self.assertIn("**Auto-merge is off.**", body)
        self.assertNotIn("Unknown update type", body)
        self.assertNotIn("Nothing on this pull request waits", body)

    def test_the_guard_section_says_why_auto_merge_is_off(self):
        gh = FakeGh(labels=[why.NEEDS_HUMAN])
        run(gh, classified=None)
        self.assertNotIn("**Auto-merge is off.**", gh.writes[0][2])


class FindPrTest(unittest.TestCase):
    """The workflow_run path trusts only an open Dependabot PR of this repository with the run's head."""

    def test_the_matching_pr_is_found(self):
        self.assertEqual(why.find_pr(REPO, HEAD, FakeGh()), 252)

    def test_any_other_pr_is_ignored(self):
        for name, change in {
            "another author": lambda pr: pr.update(user={"login": "islomar"}),
            "another head": lambda pr: pr.update(head={"sha": "b" * 40, "repo": {"full_name": REPO}}),
            "a fork": lambda pr: pr.update(head={"sha": HEAD, "repo": {"full_name": "fork/repo"}}),
            "closed": lambda pr: pr.update(state="closed"),
        }.items():
            with self.subTest(name):
                gh = FakeGh()
                change(gh.pr)
                self.assertIsNone(why.find_pr(REPO, HEAD, gh))
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(why.main(["--repo", REPO, "--human", HUMAN, "--head-sha", HEAD], gh, {}), 0)
                self.assertEqual(gh.writes, [])


class FailingCheckTest(unittest.TestCase):
    def test_a_failing_required_check_is_named_with_its_run(self):
        runs = [
            {"name": "e2e", "conclusion": "failure", "html_url": "https://github.com/org/repo/runs/1"},
            {"name": "backend", "conclusion": "success", "html_url": "u"},
            {"name": "lint-extra", "conclusion": "failure", "html_url": "u"},
        ]
        gh = FakeGh(runs=runs)
        run(gh, classified=None)
        body = gh.writes[0][2]
        self.assertIn("- `e2e`: https://github.com/org/repo/runs/1", body)
        self.assertNotIn("lint-extra", body, "only required checks block the merge")

    def test_the_required_checks_come_from_the_live_ruleset(self):
        gh = FakeGh(runs=[{"name": "triage", "conclusion": "failure", "html_url": "u"}])
        run(gh, classified=None)
        self.assertIn("- `triage`: u", gh.writes[0][2])

    def test_with_the_guard_a_failing_supply_chain_is_not_a_second_reason(self):
        runs = [{"name": "supply-chain", "conclusion": "failure", "html_url": "s"}]
        gh = FakeGh(runs=runs)
        run(gh, why.Classified(["jsdom: unknown update type none"], False))
        body = gh.writes[0][2]
        self.assertIn("**Unknown update type.**", body)
        self.assertNotIn("**Failing required check.**", body)

    def test_with_the_guard_another_failing_check_still_counts(self):
        runs = [{"name": "supply-chain", "conclusion": "failure", "html_url": "s"}, {"name": "e2e", "conclusion": "failure", "html_url": "e"}]
        gh = FakeGh(runs=runs, labels=[why.NEEDS_HUMAN])
        run(gh, classified=None)
        body = gh.writes[0][2]
        self.assertIn("- `e2e`: e", body)
        self.assertNotIn("`supply-chain`:", body)

    def test_after_the_approval_a_failing_supply_chain_counts_again(self):
        approval = {"user": {"login": HUMAN}, "state": "APPROVED", "commit_id": HEAD}
        runs = [{"name": "supply-chain", "conclusion": "failure", "html_url": "s"}]
        gh = FakeGh(labels=[why.NEEDS_HUMAN], reviews=[approval], runs=runs, auto_merge={"merge_method": "squash"})
        run(gh, classified=None)
        self.assertIn("- `supply-chain`: s", gh.writes[0][2])

    def test_a_failed_run_replaced_by_a_success_does_not_count(self):
        runs = [{"name": "e2e", "conclusion": "failure"}, {"name": "e2e", "conclusion": "success"}]
        self.assertEqual(why.failing_checks(runs, REQUIRED), [])

    def test_the_latest_run_decides(self):
        success_then_failure = [
            {"id": 2, "name": "e2e", "conclusion": "failure", "html_url": "late"},
            {"id": 1, "name": "e2e", "conclusion": "success", "html_url": "early"},
        ]
        self.assertEqual(why.failing_checks(success_then_failure, REQUIRED), [("e2e", "late")])
        failure_then_success = [{"id": 3, "name": "e2e", "conclusion": "success"}, {"id": 1, "name": "e2e", "conclusion": "failure"}]
        self.assertEqual(why.failing_checks(failure_then_success, REQUIRED), [])

    def test_a_cancelled_run_replaced_by_a_success_does_not_count(self):
        runs = [{"name": "frontend", "conclusion": "cancelled"}, {"name": "frontend", "conclusion": "success"}]
        self.assertEqual(why.failing_checks(runs, REQUIRED), [])
        self.assertEqual(why.failing_checks(runs[:1], REQUIRED), [("frontend", "")])

    def test_a_running_check_is_no_reason(self):
        self.assertEqual(why.failing_checks([{"name": "e2e", "conclusion": None}], REQUIRED), [])


class OneCommentTest(unittest.TestCase):
    def test_a_second_run_updates_the_same_comment(self):
        old = bot_comment(why.MARKER + "\nold text", comment_id=42)
        gh = FakeGh(files=[".github/workflows/ci.yml"], comments=[old])
        run(gh)
        [(method, path, body)] = gh.writes
        self.assertEqual((method, path), ("PATCH", f"repos/{REPO}/issues/comments/42"))
        self.assertIn("**Code owner review.**", body)

    def test_a_marker_from_another_account_is_ignored(self):
        forged = bot_comment(why.MARKER, comment_id=9, login="someone", kind="User")
        gh = FakeGh(files=[".github/workflows/ci.yml"], comments=[forged])
        run(gh)
        self.assertEqual(gh.writes[0][0], "POST")

    def test_no_reason_left_turns_the_comment_into_nothing_waits(self):
        gh = FakeGh(comments=[bot_comment(why.MARKER + "\nold text", comment_id=42)])
        run(gh)
        [(method, _, body)] = gh.writes
        self.assertEqual(method, "PATCH")
        self.assertIn("Nothing on this pull request waits for you", body)

    def test_an_unchanged_comment_is_not_edited(self):
        gh = FakeGh(comments=[bot_comment(why.nothing_waits_body())])
        run(gh)
        self.assertEqual(gh.writes, [])

    def test_a_pr_by_someone_else_gets_nothing(self):
        gh = FakeGh(files=[".github/workflows/ci.yml"], author="islomar")
        run(gh)
        self.assertEqual(gh.writes, [])


class MainTest(unittest.TestCase):
    def call(self, argv, gh, environ=None):
        with redirect_stdout(io.StringIO()) as out:
            code = why.main(argv, gh, environ or {})
        return code, out.getvalue()

    def test_classified_reads_the_environment(self):
        gh = FakeGh(files=["frontend/package.json"])
        environ = {"GUARD_REASONS": "jsdom: unknown update type none\n", "SAFE": "false", "AUTO_MERGE": ""}
        code, _ = self.call(["--repo", REPO, "--human", HUMAN, "--pr", "252", "--classified"], gh, environ)
        self.assertEqual(code, 0)
        self.assertIn("jsdom: unknown update type none", gh.writes[0][2])
        self.assertNotIn("Auto-merge is off", gh.writes[0][2])

    def test_a_head_sha_finds_the_pull_request(self):
        gh = FakeGh(files=[".github/workflows/ci.yml"])
        code, _ = self.call(["--repo", REPO, "--human", HUMAN, "--head-sha", HEAD], gh)
        self.assertEqual(code, 0)
        self.assertEqual(gh.writes[0][1], f"repos/{REPO}/issues/252/comments")

    def test_bad_input_exits_2(self):
        for argv in (
            ["--repo", "bad", "--human", HUMAN, "--pr", "1"],
            ["--repo", REPO, "--human", HUMAN, "--head-sha", "nothex"],
            ["--repo", REPO, "--human", HUMAN, "--head-sha", HEAD, "--classified"],
        ):
            with self.subTest(argv=argv), redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(why.main(argv, FakeGh(), {}), 2)

    def test_a_failed_github_call_exits_1(self):
        def broken(args):
            raise why.GhError("boom")

        code, out = self.call(["--repo", REPO, "--human", HUMAN, "--pr", "252"], broken)
        self.assertEqual(code, 1)
        self.assertIn("::error::", out)

    def test_the_guard_data_round_trips_for_its_own_head_only(self):
        body = why.comment_body(why.Facts(guard=["a: unknown update type none"], head=HEAD), HUMAN)
        self.assertEqual(why.carried_guard({"body": body}, HEAD), ["a: unknown update type none"])
        self.assertEqual(why.carried_guard({"body": body}, "b" * 40), [])
        self.assertEqual(json.loads(why.GUARD_DATA.search(body)[2]), ["a: unknown update type none"])

    def test_guard_lines_of_an_older_head_fall_back_to_the_label_line(self):
        old = why.comment_body(why.Facts(guard=["jsdom: unknown update type none"], head="b" * 40), HUMAN)
        gh = FakeGh(labels=[why.NEEDS_HUMAN], comments=[bot_comment(old)])
        with redirect_stdout(io.StringIO()):
            why.run(REPO, 252, HUMAN, CODEOWNERS, gh)
        body = gh.writes[0][2]
        self.assertNotIn("jsdom", body)
        self.assertIn("label dependencies:needs-human", body)


if __name__ == "__main__":
    unittest.main()
