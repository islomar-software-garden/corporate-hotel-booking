"""The infra apply workflow keeps the properties CHB-252 promises (ADR-48ca).

Only job `apply` runs in `infra-apply` and logs in as the applier: a job that gets the write token
without the environment would apply with no approval. No plan leaves its job (ADR-3c1f).
The test reads the file as text: `python3 -I` has no YAML parser.
"""

import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "infra-apply.yml"


def job_block(text: str, job: str) -> str:
    match = re.search(rf"^  {re.escape(job)}:\n((?:    .*\n|\s*\n)*)", text, re.MULTILINE)
    if not match:
        raise AssertionError(f"no job {job} in {WORKFLOW.name}")
    return match.group(1)


class InfraApplyWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.plan = job_block(cls.text, "plan")
        cls.apply = job_block(cls.text, "apply")

    def test_every_step_runs_bash_with_pipefail(self):
        # `shell: bash` runs `bash -eo pipefail`; the default `bash -e` lets `script | tee` hide a failing script.
        self.assertRegex(self.text, r"(?m)^defaults:\n  run:\n(?:    #.*\n)*    shell: bash$")
        self.assertNotRegex(self.text, r"(?m)^\s+shell: (?!bash$)")

    def test_only_the_apply_job_runs_in_the_infra_apply_environment(self):
        self.assertRegex(self.apply, r"(?m)^    environment: infra-apply$")
        self.assertNotIn("environment:", self.plan)
        self.assertEqual(len(re.findall(r"(?m)^\s+environment:", self.text)), 1)

    def test_only_the_apply_job_logs_in_as_the_applier(self):
        self.assertIn("${{ env.APPLIER_SERVICE_ACCOUNT }}", self.apply)
        self.assertNotIn("APPLIER", self.plan)
        self.assertEqual(self.text.count("${{ env.APPLIER_SERVICE_ACCOUNT }}"), 1)

    def test_the_plan_job_logs_in_as_the_planner_through_the_main_provider(self):
        self.assertIn("${{ env.PLANNER_SERVICE_ACCOUNT }}", self.plan)
        self.assertIn("providers/github-main-plan", self.text)
        self.assertIn("-lock=false", self.plan)

    def test_it_runs_on_pushes_to_main_that_change_infra_gcp(self):
        self.assertRegex(self.text, r"on:\n  push:\n    branches: \[main\]\n    paths:\n      - infra/gcp/\*\*\n")

    def test_runs_never_overlap_and_are_never_cancelled(self):
        self.assertRegex(self.apply, r"concurrency:\n\s+group: infra-apply\n\s+cancel-in-progress: false")

    def test_the_apply_applies_the_saved_plan_after_the_check(self):
        check = self.apply.index("infra_apply.py\" check")
        self.assertIn('terraform apply -no-color "$out/plan.tfplan"', self.apply[check:])
        self.assertNotIn("-auto-approve", self.text)
        self.assertIn("needs.plan.outputs.fingerprint", self.apply)

    def test_a_newer_infra_commit_is_checked_before_the_applier_logs_in(self):
        self.assertLess(self.apply.index("infra_apply.py newer"), self.apply.index("google-github-actions/auth"))

    def test_no_plan_leaves_its_job(self):
        self.assertNotIn("upload-artifact", self.text)
        self.assertNotIn("cache", self.text.lower().replace("cancel", ""))
        outputs = re.search(r"outputs:\n((?:      .*\n)+)", self.plan).group(1)
        self.assertEqual(outputs.strip(), "fingerprint: ${{ steps.plan.outputs.fingerprint }}")

    def test_actions_are_pinned_by_sha(self):
        for uses in re.findall(r"uses: (\S+)", self.text):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
