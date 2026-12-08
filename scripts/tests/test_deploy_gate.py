"""A deploy waits until infra/gcp of its commit is applied (CHB-253, ADR-48ca).

`deploy.yml` deploys a commit only when its `infra/gcp` tree equals the tree at the commit of the
latest successful `infra-apply` deployment. Otherwise the gate fails at once and names the missing
apply. A successful "Infra apply" run starts a deploy of the head of `main`, once CI passed on it.
"""

import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import deploy_gate  # noqa: E402
from git_sandbox import isolate_from_outer_repo  # noqa: E402

CI = ".github/workflows/ci.yml"
INFRA_APPLY = ".github/workflows/infra-apply.yml"


class Repository:
    """A temporary git repository with one commit per call of `commit`."""

    def __init__(self, case: unittest.TestCase):
        isolate_from_outer_repo(case)
        self.dir = Path(case.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "test")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.dir), *args], check=True, capture_output=True, text=True).stdout.strip()  # noqa: S603,S607

    def commit(self, path: str, text: str) -> str:
        file = self.dir / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", path)
        return self.git("rev-parse", "HEAD")


def deployment(sha: str, ident: int, created: str, states: list[str]) -> dict:
    return {
        "id": ident,
        "sha": sha,
        "created_at": created,
        "statuses": [{"id": ident * 10 + n, "state": state} for n, state in enumerate(states)],
    }


class LatestAppliedTest(unittest.TestCase):
    def latest(self, *deployments: dict) -> str | None:
        statuses = {d["id"]: d["statuses"] for d in deployments}
        return deploy_gate.latest_applied(list(deployments), lambda ident: statuses[ident])

    def test_the_newest_deployment_whose_last_status_is_success(self):
        self.assertEqual(
            self.latest(
                deployment("aaa", 1, "2026-12-08T20:00:00Z", ["in_progress", "success"]),
                deployment("bbb", 2, "2026-12-08T21:00:00Z", ["in_progress", "success"]),
            ),
            "bbb",
        )

    def test_order_comes_from_the_creation_time_not_from_the_list(self):
        self.assertEqual(
            self.latest(
                deployment("bbb", 2, "2026-12-08T21:00:00Z", ["success"]),
                deployment("aaa", 1, "2026-12-08T20:00:00Z", ["success"]),
            ),
            "bbb",
        )

    def test_a_failed_waiting_or_superseded_apply_does_not_count(self):
        self.assertEqual(
            self.latest(
                deployment("aaa", 1, "2026-12-08T20:00:00Z", ["success"]),
                deployment("bbb", 2, "2026-12-08T21:00:00Z", ["in_progress", "failure"]),
                deployment("ccc", 3, "2026-12-08T22:00:00Z", ["waiting"]),
                deployment("ddd", 4, "2026-12-08T23:00:00Z", ["success", "failure", "inactive"]),
            ),
            "aaa",
        )

    def test_a_successful_apply_that_github_marked_inactive_still_counts(self):
        # GitHub marks earlier successful deployments of a non-production environment inactive.
        self.assertEqual(self.latest(deployment("aaa", 1, "t", ["in_progress", "success", "inactive"])), "aaa")

    def test_the_last_status_comes_from_its_id_not_from_the_list(self):
        self.assertEqual(self.latest({"id": 1, "sha": "aaa", "created_at": "t", "statuses": [{"id": 12, "state": "success"}, {"id": 11, "state": "in_progress"}]}), "aaa")

    def test_no_successful_apply_yet(self):
        self.assertIsNone(self.latest())
        self.assertIsNone(self.latest(deployment("aaa", 1, "t", ["failure"])))


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.repo = Repository(self)
        self.applied = self.repo.commit("infra/gcp/main.tf", "v1")
        self.runs: list[str] = []

    def check(self, sha: str, applied: str | None, deployed: str | None = None) -> tuple[bool, str]:
        def run_url(commit: str) -> str:
            self.runs.append(commit)
            return f"https://example.test/runs/{commit[:7]}"

        return deploy_gate.check(str(self.repo.dir), sha, applied, run_url, deployed)

    def test_equal_trees_deploy(self):
        app = self.repo.commit("backend/app.py", "code")
        ok, message = self.check(app, self.applied)
        self.assertTrue(ok, message)
        self.assertIn("applied", message)

    def test_an_unapplied_infra_change_fails_and_names_its_apply(self):
        infra = self.repo.commit("infra/gcp/main.tf", "v2")
        ok, message = self.check(infra, self.applied)
        self.assertFalse(ok)
        self.assertIn(infra[:7], message)
        self.assertIn(f"https://example.test/runs/{infra[:7]}", message)
        self.assertIn("head of main deploys", message)

    def test_a_later_commit_waits_for_an_earlier_unapplied_infra_change(self):
        infra = self.repo.commit("infra/gcp/main.tf", "v2")
        app = self.repo.commit("backend/app.py", "code")
        ok, message = self.check(app, self.applied)
        self.assertFalse(ok)
        self.assertIn(infra[:7], message)
        self.assertEqual(self.runs, [infra])

    def test_no_infra_apply_deployment_yet_names_the_first_step(self):
        app = self.repo.commit("backend/app.py", "code")
        ok, message = self.check(app, None)
        self.assertFalse(ok)
        self.assertIn("No successful infra-apply deployment yet", message)
        self.assertIn("re-run", message)

    def test_an_older_commit_behind_a_newer_applied_change_is_not_deployed(self):
        app = self.repo.commit("backend/app.py", "code")
        newer = self.repo.commit("infra/gcp/main.tf", "v2")
        ok, message = self.check(app, newer)
        self.assertFalse(ok)
        self.assertIn("older", message)
        self.assertEqual(self.runs, [])

    def test_a_commit_older_than_the_deployed_one_never_rolls_production_back(self):
        # After an apply, the head H deploys; the late CI run of an older G must not replace it.
        older = self.repo.commit("backend/app.py", "g")
        head = self.repo.commit("backend/app.py", "h")
        ok, message = self.check(older, self.applied, deployed=head)
        self.assertFalse(ok)
        self.assertIn(f"older than {head[:7]}", message)
        self.assertIn("production", message)

    def test_the_deployed_commit_or_a_newer_one_deploys(self):
        head = self.repo.commit("backend/app.py", "h")
        self.assertTrue(self.check(head, self.applied, deployed=head)[0])
        newer = self.repo.commit("backend/app.py", "i")
        self.assertTrue(self.check(newer, self.applied, deployed=head)[0])

    def test_a_reverted_infra_change_deploys(self):
        self.repo.commit("infra/gcp/main.tf", "v2")
        back = self.repo.commit("infra/gcp/main.tf", "v1")
        ok, _ = self.check(back, self.applied)
        self.assertTrue(ok)


class TargetTest(unittest.TestCase):
    def target(self, path: str, ci_passed: bool = True) -> tuple[str | None, str]:
        self.asked: list[str] = []

        def ci_succeeded(sha: str) -> bool:
            self.asked.append(sha)
            return ci_passed

        return deploy_gate.target(path, "trigger", "head", ci_succeeded)

    def test_a_ci_run_deploys_its_own_commit_when_the_head_has_not_passed_ci(self):
        self.assertEqual(self.target(CI, ci_passed=False)[0], "trigger")
        self.assertEqual(self.asked, ["head"])

    def test_a_ci_run_deploys_the_head_of_main_when_it_passed_ci_and_the_gate(self):
        # Review 7a169e8: one pending run per concurrency group, so whichever run survives ships the newest.
        self.assertEqual(self.target(CI)[0], "head")

    def test_a_ci_run_deploys_its_own_commit_when_the_head_fails_the_gate(self):
        sha, _ = deploy_gate.target(CI, "trigger", "head", lambda _: True, lambda _: False)
        self.assertEqual(sha, "trigger")

    def test_the_ci_run_of_the_head_deploys_it_without_asking_again(self):
        self.assertEqual(deploy_gate.target(CI, "head", "head", lambda _: self.fail("asked"))[0], "head")

    def test_a_successful_infra_apply_deploys_the_head_of_main(self):
        self.assertEqual(self.target(INFRA_APPLY)[0], "head")
        self.assertEqual(self.asked, ["head"])

    def test_after_an_apply_a_head_without_a_passed_ci_waits_for_its_own_ci(self):
        sha, message = self.target(INFRA_APPLY, ci_passed=False)
        self.assertIsNone(sha)
        self.assertIn("CI", message)

    def test_any_other_workflow_deploys_nothing(self):
        self.assertIsNone(self.target(".github/workflows/other.yml")[0])


class MainTest(unittest.TestCase):
    def test_check_reads_the_latest_successful_apply_and_production_deployment(self):
        repo = Repository(self)
        applied = repo.commit("infra/gcp/main.tf", "v1")
        older = repo.commit("backend/app.py", "g")
        head = repo.commit("backend/app.py", "h")
        answers = {
            "repos/o/r/deployments?environment=infra-apply&ref=main&per_page=100": [{"id": 1, "ref": "main", "sha": applied, "created_at": "t"}],
            "repos/o/r/deployments/1/statuses?per_page=100": [{"id": 10, "state": "success"}],
        }
        # Production serves HEAD: its health answer names it (reviews f9f959c and d94766f).
        self.assertEqual(deploy_gate.run_check(str(repo.dir), "o/r", head, answers.__getitem__, lambda: head, "main")[0], 0)
        code, output = deploy_gate.run_check(str(repo.dir), "o/r", older, answers.__getitem__, lambda: head, "main")
        self.assertEqual(code, 1)
        self.assertIn("older than", output)

    def test_a_failed_run_lookup_still_names_the_missing_apply(self):
        repo = Repository(self)
        applied = repo.commit("infra/gcp/main.tf", "v1")
        infra = repo.commit("infra/gcp/main.tf", "v2")

        def gh(path: str):
            if "/actions/" in path:
                raise subprocess.CalledProcessError(1, ["gh", "api", path], stderr="HTTP 403")
            if "statuses" in path:
                return [{"id": 10, "state": "success"}]
            return [{"id": 1, "ref": "main", "sha": applied, "created_at": "t"}] if "infra-apply" in path else []

        code, output = deploy_gate.run_check(str(repo.dir), "o/r", infra, gh, main_ref="main")
        self.assertEqual(code, 1)
        self.assertIn(infra[:7], output)
        self.assertIn("Actions tab", output)

    def test_target_after_an_apply_asks_ci_of_the_head_of_main_on_a_push(self):
        repo = Repository(self)
        head = repo.commit("backend/app.py", "h")
        asked = []

        def gh(count: int):
            def answer(path: str):
                asked.append(path)
                return {"total_count": count}

            return answer

        sha, _ = deploy_gate.run_target(str(repo.dir), "o/r", INFRA_APPLY, "infra", "main", gh(1))
        self.assertEqual(sha, head)
        self.assertEqual(asked, [f"repos/o/r/actions/workflows/ci.yml/runs?head_sha={head}&event=push&status=success&per_page=1"])
        self.assertIsNone(deploy_gate.run_target(str(repo.dir), "o/r", INFRA_APPLY, "infra", "main", gh(0))[0])

    def test_the_cli_prints_the_output_line_and_writes_the_summary(self):
        repo = Repository(self)
        applied = repo.commit("infra/gcp/main.tf", "v1")
        infra = repo.commit("infra/gcp/main.tf", "v2")
        summary = Path(self.enterContext(tempfile.TemporaryDirectory())) / "summary.md"
        env = {"GITHUB_STEP_SUMMARY": str(summary)}

        def gh(path: str):
            if "ci.yml" in path:
                return {"total_count": 1}
            if "/actions/" in path:
                return {"workflow_runs": []}
            if "statuses" in path:
                return [{"id": 10, "state": "success"}]
            return [{"id": 1, "ref": "main", "sha": applied, "created_at": "t"}]

        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = deploy_gate.main(["target", "--repo", "o/r", "--repo-dir", str(repo.dir), "--trigger-path", INFRA_APPLY, "--trigger-sha", "x", "--main-ref", "main"], env, gh)
        self.assertEqual((code, out.getvalue()), (0, f"sha={infra}\n"))
        out = io.StringIO()
        with redirect_stdout(out):
            code = deploy_gate.main(["check", "--repo", "o/r", "--repo-dir", str(repo.dir), "--sha", infra, "--main-ref", "main"], env, gh)
        self.assertEqual(code, 1)
        self.assertTrue(out.getvalue().startswith("::error::"))
        self.assertIn("not applied yet", summary.read_text(encoding="utf-8"))
        self.assertNotIn("::error::", summary.read_text(encoding="utf-8"))

    def test_the_served_version_comes_from_the_health_answer(self):
        def answering(body: bytes):
            return mock.patch.object(deploy_gate.urllib.request, "urlopen", return_value=io.BytesIO(body))

        sha = "0123456789abcdef0123456789abcdef01234567"
        with answering(json.dumps({"status": "ok", "version": sha}).encode()) as opened:
            self.assertEqual(deploy_gate.served_version("https://app.test/"), sha)
        self.assertEqual(opened.call_args.args[0], "https://app.test/api/health")
        for body in (b'{"version": 5}', b'["abc123"]', b"not json"):
            with self.subTest(body=body), answering(body):
                self.assertIsNone(deploy_gate.served_version("https://app.test"))
        self.assertIsNone(deploy_gate.served_version(""))
        for version in ("-oops", "abc123", "A" * 40, "a" * 41):
            with self.subTest(version=version), answering(json.dumps({"version": version}).encode()):
                self.assertIsNone(deploy_gate.served_version("https://app.test"))
        with mock.patch.object(deploy_gate.urllib.request, "urlopen", side_effect=TimeoutError):
            self.assertIsNone(deploy_gate.served_version("https://app.test"))

    def test_an_unknown_served_version_says_the_rollback_guard_is_skipped(self):
        stderr = io.StringIO()
        with mock.patch.object(deploy_gate.urllib.request, "urlopen", side_effect=TimeoutError), contextlib.redirect_stderr(stderr):
            deploy_gate.served_version("https://app.test")
        self.assertIn("rollback guard is skipped", stderr.getvalue())

    def test_an_apply_of_another_branch_does_not_stand_for_main(self):
        repo = Repository(self)
        applied = repo.commit("infra/gcp/main.tf", "v1")
        infra = repo.commit("infra/gcp/main.tf", "v2")
        repo.git("checkout", "-q", "-b", "other", applied)
        repo.commit("backend/side.py", "side")  # so SIDE is not the same commit as INFRA
        side = repo.commit("infra/gcp/main.tf", "v2")
        repo.git("checkout", "-q", "main")
        listed = [
            {"id": 3, "ref": "other", "sha": side, "created_at": "t3"},
            {"id": 2, "ref": "main", "sha": side, "created_at": "t2"},
            {"id": 1, "ref": "main", "sha": applied, "created_at": "t1"},
        ]

        def gh(path: str):
            if "/actions/" in path:
                return {"workflow_runs": []}
            if "statuses" in path:
                return [{"id": 10, "state": "success"}]
            return listed

        code, output = deploy_gate.run_check(str(repo.dir), "o/r", infra, gh, main_ref="main")
        self.assertEqual(code, 1)
        # The side branch has the same infra/gcp tree as INFRA: counted, it would let INFRA through.
        self.assertIn(infra[:7], output)

    def test_a_late_ci_run_of_an_older_commit_ships_the_head_held_back_for_the_apply(self):
        # Review 7a169e8. INFRA changes infra/gcp; G and H follow. H's own CI deploy failed at the gate.
        # The apply succeeds and queues a deploy of H; the late CI deploy of G replaces it in the
        # concurrency group. G's run must ship H, else H waits for the next merge.
        repo = Repository(self)
        repo.commit("infra/gcp/main.tf", "v1")
        infra = repo.commit("infra/gcp/main.tf", "v2")
        late = repo.commit("backend/app.py", "g")
        head = repo.commit("backend/app.py", "h")
        before = repo.git("rev-parse", f"{infra}~1")

        def gh_after_apply_of(applied: str):
            def gh(path: str):
                if "ci.yml" in path:
                    return {"total_count": 1}
                if "/actions/" in path:
                    return {"workflow_runs": []}
                if "statuses" in path:
                    return [{"id": 10, "state": "success"}]
                return [{"id": 1, "ref": "main", "sha": applied, "created_at": "t"}]

            return gh

        sha, message = deploy_gate.run_target(str(repo.dir), "o/r", CI, late, "main", gh_after_apply_of(infra), lambda: before)
        self.assertEqual(sha, head, message)
        self.assertEqual(deploy_gate.run_check(str(repo.dir), "o/r", sha, gh_after_apply_of(infra), lambda: before, "main")[0], 0)
        # Before the apply, the head fails the gate, so G's run keeps G, which the gate then refuses too.
        sha, _ = deploy_gate.run_target(str(repo.dir), "o/r", CI, late, "main", gh_after_apply_of(before), lambda: before)
        self.assertEqual(sha, late)

    def test_check_exits_1_with_the_message_when_the_gate_refuses(self):
        repo = Repository(self)
        repo.commit("infra/gcp/main.tf", "v1")
        infra = repo.commit("infra/gcp/main.tf", "v2")
        calls = []

        def gh(path: str):
            calls.append(path)
            return []

        code, output = deploy_gate.run_check(str(repo.dir), "owner/repo", infra, gh)
        self.assertEqual(code, 1)
        self.assertIn("No successful infra-apply deployment yet", output)
        self.assertTrue(calls[0].startswith("repos/owner/repo/deployments?environment=infra-apply"))


DEPLOY = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "deploy.yml"


def jobs(text: str) -> dict[str, str]:
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9_-]*):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


class DeployWorkflowTest(unittest.TestCase):
    """The workflow wires the gate; the tests read it as text (`python3 -I` has no YAML parser)."""

    def setUp(self):
        self.text = DEPLOY.read_text(encoding="utf-8")
        self.jobs = jobs(self.text)
        self.gate = self.jobs["gate"]

    def test_a_successful_infra_apply_run_on_main_also_starts_a_deploy(self):
        self.assertRegex(self.text, r"(?m)^    workflows: \[CI, Infra apply\]$")
        self.assertIn(f"github.event.workflow_run.path == '{INFRA_APPLY}'", self.gate)
        self.assertIn("github.event.workflow_run.conclusion == 'success'", self.gate)

    def test_the_gate_runs_the_script_from_main_and_holds_no_credentials(self):
        self.assertIn("git show refs/remotes/origin/main:scripts/deploy_gate.py", self.gate)
        self.assertNotIn("id-token", self.gate)
        self.assertRegex(self.gate, r"(?m)^      deployments: read\b")
        self.assertRegex(self.gate, r"(?m)^      actions: read\b")

    def test_the_gate_checks_the_infra_before_any_job_with_credentials(self):
        self.assertLess(self.gate.index("\"$script\" target --repo"), self.gate.index("check_deploy_commit.py"))
        self.assertLess(self.gate.index("check_deploy_commit.py"), self.gate.index("deploy_gate.py\" check"))
        self.assertRegex(self.gate, r"(?m)^      sha: \$\{\{ steps\.target\.outputs\.sha \}\}$")
        check_step = self.gate[self.gate.index("Infra of the commit is applied") :]
        # A refused gate must fail its step: no pipe can hide its exit code.
        self.assertNotIn("| tee", check_step)
        self.assertIn('--app-url "$APP_URL"', check_step)

    def test_every_job_deploys_the_commit_the_gate_chose(self):
        for name, body in self.jobs.items():
            if name == "gate":
                continue
            with self.subTest(job=name):
                self.assertNotIn("workflow_run.head_sha", body)
                self.assertIn("needs.gate.outputs.sha != ''", body)
        # Above `jobs:`, only the run name may name the triggering commit: the image tags live in the jobs.
        header = self.text.split("\njobs:\n", 1)[0]
        below_run_name = header.split("run-name:", 1)[1].split("\n", 1)[1]
        self.assertNotIn("workflow_run.head_sha", below_run_name)


if __name__ == "__main__":
    unittest.main()
