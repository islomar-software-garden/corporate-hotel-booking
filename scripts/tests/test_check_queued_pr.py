"""On `merge_group`, `supply-chain` and `triage` pass only if the queued PR's own check passed (CHB-224, CHB-240)."""

import contextlib
import io
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_queued_pr
from check_queued_pr import GITHUB_ACTIONS_APP_ID, Refusal, check_problems, main, queued_pr

ROOT = Path(__file__).resolve().parents[2]
HEAD = "a" * 40
# The SHA in the queue ref is not the PR head: the docs say the queue branch has "a different sha".
QUEUE_SHA = "c" * 40
HEAD_REF = f"refs/heads/gh-readonly-queue/main/pr-7-{QUEUE_SHA}"
BASE_REF = "refs/heads/main"


def check_run(run_id, suite, conclusion="success", status="completed", name="supply-chain", app_id=GITHUB_ACTIONS_APP_ID):
    return {
        "id": run_id,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "head_sha": HEAD,
        "check_suite": {"id": suite},
        "app": {"id": app_id, "slug": "github-actions" if app_id == GITHUB_ACTIONS_APP_ID else "other"},
    }


def pull(state="open", base="main", head=HEAD):
    return {"number": 7, "state": state, "base": {"ref": base}, "head": {"sha": head}}


class QueuedPrTest(unittest.TestCase):
    def test_reads_the_pr_number_and_base_from_the_queue_ref(self):
        self.assertEqual(queued_pr(HEAD_REF, BASE_REF), (7, "main"))

    def test_reads_a_base_branch_with_a_slash(self):
        ref = f"refs/heads/gh-readonly-queue/release/1.0/pr-12-{QUEUE_SHA}"
        self.assertEqual(queued_pr(ref, "refs/heads/release/1.0"), (12, "release/1.0"))

    def test_reads_a_short_ref(self):
        self.assertEqual(queued_pr(f"gh-readonly-queue/main/pr-7-{QUEUE_SHA}", "main"), (7, "main"))

    def test_refuses_a_ref_that_is_not_a_queue_ref(self):
        for ref in ("", "refs/heads/main", f"refs/heads/gh-readonly-queue/main/pr-x-{QUEUE_SHA}", f"refs/heads/gh-readonly-queue/main/pr-7-{QUEUE_SHA}x", "refs/pull/7/merge"):
            with self.subTest(ref=ref), self.assertRaises(Refusal):
                queued_pr(ref, BASE_REF)

    def test_refuses_a_queue_ref_for_another_base(self):
        with self.assertRaises(Refusal):
            queued_pr(HEAD_REF, "refs/heads/develop")


class CheckProblemsTest(unittest.TestCase):
    def test_passes_when_every_run_of_the_name_succeeded(self):
        runs = [check_run(1, suite=10), check_run(2, suite=11)]  # pull_request run and review run
        self.assertEqual(check_problems(runs, "supply-chain"), [])

    def test_fails_when_any_suite_has_a_failed_run(self):
        # supply-chain.yml: a failed run of the head keeps the required check red, even next to a passing one.
        runs = [check_run(1, suite=10, conclusion="failure"), check_run(2, suite=11)]
        self.assertNotEqual(check_problems(runs, "supply-chain"), [])

    def test_fails_on_every_conclusion_other_than_success(self):
        for conclusion in ("failure", "cancelled", "timed_out", "action_required", "neutral", "skipped", "stale", None):
            with self.subTest(conclusion=conclusion):
                self.assertNotEqual(check_problems([check_run(1, suite=10, conclusion=conclusion)], "supply-chain"), [])

    def test_fails_while_a_run_is_not_completed(self):
        for status in ("queued", "in_progress", "waiting", "pending"):
            with self.subTest(status=status):
                self.assertNotEqual(check_problems([check_run(1, suite=10, status=status, conclusion=None)], "supply-chain"), [])

    def test_fails_without_a_run_of_the_name(self):
        self.assertNotEqual(check_problems([], "supply-chain"), [])
        self.assertNotEqual(check_problems([check_run(1, suite=10, name="triage")], "supply-chain"), [])

    def test_a_rerun_in_the_same_suite_replaces_the_failed_attempt(self):
        # rerun_failed_supply_chain.py re-runs a failed run: the new attempt is a new check run in the same suite.
        runs = [check_run(1, suite=10, conclusion="failure"), check_run(5, suite=10)]
        self.assertEqual(check_problems(runs, "supply-chain"), [])
        runs = [check_run(5, suite=10, conclusion="failure"), check_run(1, suite=10)]
        self.assertNotEqual(check_problems(runs, "supply-chain"), [])

    def test_ignores_runs_of_another_app(self):
        # Another App could post a green check run named `supply-chain`; the ruleset pins GitHub Actions too.
        self.assertNotEqual(check_problems([check_run(1, suite=10, app_id=99)], "supply-chain"), [])
        runs = [check_run(1, suite=10, conclusion="failure"), check_run(2, suite=11, app_id=99)]
        self.assertNotEqual(check_problems(runs, "supply-chain"), [])

    def test_the_app_id_is_the_one_the_ruleset_requires(self):
        terraform = (ROOT / "infra/github/repository.tf").read_text(encoding="utf-8")
        match = re.search(r"github_actions_app_id\s*=\s*(\d+)", terraform)
        self.assertIsNotNone(match)
        self.assertEqual(int(match.group(1)), GITHUB_ACTIONS_APP_ID)


class MainTest(unittest.TestCase):
    def setUp(self):
        self.slept = []

    def call(self, runs=None, pr=None, total=None, error=None, head_ref=HEAD_REF, check="supply-chain", env=None, later=()):
        """Run main. `later` holds the check runs after each pause; the last one repeats. The clock moves only in a pause."""
        reads = [[check_run(1, suite=10)] if runs is None else runs, *later]
        pr = pull() if pr is None else pr
        paths = []

        def get(path, token):
            paths.append(path)
            if error:
                raise OSError(error)
            if path == "/repos/o/r/pulls/7":
                return pr
            if path.startswith(f"/repos/o/r/commits/{HEAD}/check-runs?"):
                runs = reads[min(len(self.slept), len(reads) - 1)]
                page = int(re.search(r"[?&]page=(\d+)", path).group(1))
                chunk = runs[(page - 1) * 100 : page * 100]
                return {"total_count": len(runs) if total is None else total, "check_runs": chunk}
            raise AssertionError(f"unexpected path {path}")

        argv = ["--repo", "o/r", "--head-ref", head_ref, "--base-ref", BASE_REF, "--check", check]
        with (
            mock.patch.dict("os.environ", {"GH_TOKEN": "t"} if env is None else env, clear=True),
            mock.patch.object(check_queued_pr, "github_get", get),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = main(argv, sleep=self.slept.append, clock=lambda: sum(self.slept))
        return code, paths

    def test_passes_when_the_pr_heads_check_passed(self):
        code, paths = self.call()
        self.assertEqual(code, 0)
        self.assertIn(f"/repos/o/r/commits/{HEAD}/check-runs?check_name=supply-chain&filter=all&per_page=100&page=1", paths)

    def test_fails_when_the_pr_heads_check_failed(self):
        self.assertEqual(self.call(runs=[check_run(1, suite=10, conclusion="failure")])[0], 1)

    def test_a_finished_run_that_is_not_green_fails_with_no_wait(self):
        unfinished = check_run(2, suite=11, status="in_progress", conclusion=None)
        for runs in ([check_run(1, suite=10, conclusion="failure")], [check_run(1, suite=10, conclusion="failure"), unfinished], []):
            with self.subTest(runs=runs):
                self.assertEqual(self.call(runs=runs)[0], 1)
                self.assertEqual(self.slept, [])

    def test_waits_for_an_unfinished_run_and_passes_when_it_succeeds(self):
        # #199 on 2026-12-02: Dependabot edited the PR one second before the queue's run. The new run passed 15 s later.
        green = check_run(1, suite=10)
        unfinished = check_run(2, suite=11, status="in_progress", conclusion=None)

        code, _ = self.call(runs=[green, unfinished], later=[[green, unfinished], [green, check_run(2, suite=11)]])

        self.assertEqual(code, 0)
        self.assertEqual(len(self.slept), 2)

    def test_waits_for_an_unfinished_run_and_fails_when_it_fails(self):
        unfinished = check_run(1, suite=10, status="queued", conclusion=None)

        code, _ = self.call(runs=[unfinished], later=[[check_run(1, suite=10, conclusion="failure")]])

        self.assertEqual(code, 1)
        self.assertEqual(len(self.slept), 1)

    def test_fails_when_a_run_is_still_unfinished_at_the_time_limit(self):
        self.assertEqual(self.call(runs=[check_run(1, suite=10, status="in_progress", conclusion=None)])[0], 1)
        self.assertEqual(sum(self.slept), check_queued_pr.WAIT_SECONDS)

    def test_reads_the_check_named_on_the_command_line(self):
        runs = [check_run(1, suite=10, name="triage", conclusion="failure")]
        code, paths = self.call(runs=runs, check="triage")
        self.assertEqual(code, 1)
        self.assertTrue(any("check_name=triage&" in path for path in paths))

    def test_reads_every_page_of_check_runs(self):
        runs = [check_run(i, suite=i) for i in range(1, 150)] + [check_run(500, suite=500, conclusion="failure")]
        code, paths = self.call(runs=runs)
        self.assertEqual(code, 1)
        self.assertEqual(sum("check-runs" in path for path in paths), 2)

    def test_fails_when_the_api_returns_fewer_runs_than_it_counts(self):
        self.assertNotEqual(self.call(total=2)[0], 0)

    def test_fails_when_the_pr_is_not_open_or_targets_another_base(self):
        for pr in (pull(state="closed"), pull(base="develop"), {"number": 7}):
            with self.subTest(pr=pr):
                self.assertNotEqual(self.call(pr=pr)[0], 0)

    def test_fails_on_a_ref_that_is_not_a_queue_ref(self):
        self.assertNotEqual(self.call(head_ref="refs/heads/main")[0], 0)

    def test_fails_on_an_api_error(self):
        self.assertEqual(self.call(error="HTTP Error 403: Resource not accessible by integration")[0], 2)

    def test_fails_without_a_token(self):
        self.assertEqual(self.call(env={})[0], 2)

    def test_the_script_starts_under_python_isolated_mode_from_the_repo_root(self):
        result = subprocess.run(
            [sys.executable, "-I", "scripts/check_queued_pr.py", "--help"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


def merge_group_steps(text: str) -> list[str]:
    """The steps that run only on `merge_group`."""
    steps = re.split(r"\n      - ", text.split("\n    steps:\n", 1)[1])
    found = [step for step in steps if "if: github.event_name == 'merge_group'" in step]
    assert len(found) == 2, f"expected 2 merge_group steps (checkout, check), found {len(found)}"
    return found


class WorkflowTest(unittest.TestCase):
    """CHB-224: on `merge_group`, supply-chain and triage run this script for their own check, from main."""

    WORKFLOWS = {"supply-chain.yml": "supply-chain", "triage.yml": "triage"}

    def test_the_merge_group_run_checks_the_queued_prs_own_check(self):
        for workflow, check in self.WORKFLOWS.items():
            steps = merge_group_steps((ROOT / ".github/workflows" / workflow).read_text())
            with self.subTest(workflow=workflow):
                runs = [step for step in steps if "scripts/check_queued_pr.py" in step]
                self.assertEqual(len(runs), 1)
                self.assertRegex(runs[0], rf"--check {re.escape(check)}\s*$")
                self.assertIn("checks: read", (ROOT / ".github/workflows" / workflow).read_text())

    def test_the_script_stops_waiting_a_minute_before_the_job_times_out(self):
        for workflow in self.WORKFLOWS:
            minutes = re.findall(r"^    timeout-minutes: (\d+)$", (ROOT / ".github/workflows" / workflow).read_text(), re.MULTILINE)
            with self.subTest(workflow=workflow):
                self.assertEqual(len(minutes), 1)
                self.assertLessEqual(check_queued_pr.WAIT_SECONDS + 60, int(minutes[0]) * 60)

    def test_the_script_comes_from_the_tip_of_main_not_from_the_queue(self):
        for workflow in self.WORKFLOWS:
            steps = merge_group_steps((ROOT / ".github/workflows" / workflow).read_text())
            with self.subTest(workflow=workflow):
                checkouts = [step for step in steps if "actions/checkout@" in step]
                self.assertEqual(len(checkouts), 1)
                self.assertIn("ref: ${{ github.event.merge_group.base_ref }}", checkouts[0])

    def test_no_merge_group_step_passes_without_the_script(self):
        for workflow in self.WORKFLOWS:
            steps = merge_group_steps((ROOT / ".github/workflows" / workflow).read_text())
            with self.subTest(workflow=workflow):
                self.assertEqual([s.splitlines()[0] for s in steps if "run:" in s and "check_queued_pr.py" not in s], [])


if __name__ == "__main__":
    unittest.main()
