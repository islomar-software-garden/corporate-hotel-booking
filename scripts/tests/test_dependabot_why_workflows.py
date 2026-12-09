"""The workflows that write the "why it waits" comment keep the properties CHB-264 promises.

No PR file runs: both check out a commit of main. Both share one concurrency group per head, so
two runs cannot both post a first comment. dependabot-why.yml listens to every workflow that
reports a required check. The test reads the files as text: `python3 -I` has no YAML parser.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
REPOSITORY_TF = ROOT / "infra" / "github" / "repository.tf"


def required_checks() -> set[str]:
    """The checks the `main` ruleset requires, from infra/github/repository.tf."""
    match = re.search(r"^\s*required_checks\s*=\s*\[(.*)\]", REPOSITORY_TF.read_text(encoding="utf-8"), re.MULTILINE)
    if not match:
        raise AssertionError("no required_checks in infra/github/repository.tf")
    return set(re.findall(r'"([^"]+)"', match[1]))



def job_block(text: str, job: str) -> str:
    match = re.search(rf"^  {re.escape(job)}:\n((?:    .*\n|\s*\n)*)", text, re.MULTILINE)
    if not match:
        raise AssertionError(f"no job {job}")
    return match.group(1)


class AutoMergeExplainJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (WORKFLOWS / "dependabot-auto-merge.yml").read_text(encoding="utf-8")
        cls.job = job_block(cls.text, "explain-wait")

    def test_it_runs_after_the_classify_job(self):
        self.assertIn("needs: classify-dependabot-update", self.job)

    def test_it_runs_the_base_commit_not_the_pr(self):
        self.assertIn("ref: ${{ github.event.pull_request.base.sha }}", self.job)
        self.assertIn("persist-credentials: false", self.job)

    def test_it_hands_over_what_the_classify_job_decided(self):
        for output in ("reasons", "safe", "auto-merge"):
            with self.subTest(output=output):
                self.assertIn(f"needs.classify-dependabot-update.outputs.{output} }}}}", self.job)
                self.assertRegex(self.text, rf"\n      {output}: \$\{{\{{ steps\.")
        self.assertIn("scripts/dependabot_why.py --repo \"$REPO\" --human \"$HUMAN\" --pr \"$PR\" --classified", self.job)
        self.assertIn("if [ ! -f scripts/dependabot_why.py ]; then", self.job)

    def test_the_unsafe_branch_writes_the_reasons_output(self):
        self.assertIn('echo "reasons<<$delimiter"', self.text)


class WorkflowRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (WORKFLOWS / "dependabot-why.yml").read_text(encoding="utf-8")

    def test_it_runs_main_only(self):
        self.assertIn("ref: ${{ github.sha }}", self.text)
        self.assertIn("persist-credentials: false", self.text)
        self.assertIn("github.event.workflow_run.head_repository.id == github.event.workflow_run.repository.id", self.text)

    def test_it_listens_to_every_workflow_with_a_required_check(self):
        listened = set(re.search(r"workflows: \[(.*)\]", self.text)[1].split(", "))
        required = required_checks()
        reporting = set()
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text(encoding="utf-8")
            jobs = set(re.findall(r"^  ([a-z0-9-]+):\n", text, re.MULTILINE)) | set(
                re.findall(r"^    name: ([a-z0-9-]+)\s*$", text, re.MULTILINE)
            )
            if jobs & required and "pull_request" in text:
                reporting.add(re.search(r"^name: (.+)$", text, re.MULTILINE)[1].strip())
        # Heuristic: a job key or a job-level `name:` equal to a required check, in a workflow that runs
        # on pull requests. A check named another way would be missed, so the expected set is pinned too.
        self.assertEqual(reporting, {"CI", "Supply chain", "Dependency review", "Triage"})
        self.assertLessEqual(reporting, listened)

    def test_both_workflows_share_one_concurrency_group_per_pr(self):
        auto = (WORKFLOWS / "dependabot-auto-merge.yml").read_text(encoding="utf-8")
        job = job_block(auto, "explain-wait")
        self.assertIn("group: dependabot-why-${{ github.event.pull_request.number }}", job)
        self.assertIn("cancel-in-progress: false", job)
        self.assertIn(
            "group: dependabot-why-${{ github.event.workflow_run.pull_requests[0].number || github.event.workflow_run.head_sha }}",
            self.text,
        )
        self.assertIn("cancel-in-progress: false", self.text)



class ApprovedMergeExplainJobTest(unittest.TestCase):
    """After the human's approval, the comment is written last, once auto-merge is on (CHB-264 review)."""

    def test_it_runs_after_enable_and_shares_the_group(self):
        job = job_block((WORKFLOWS / "dependabot-approved-merge.yml").read_text(encoding="utf-8"), "explain-wait")
        self.assertIn("needs: [resolve, enable]", job)
        self.assertIn("if: always() && needs.resolve.outputs.number != ''", job)
        self.assertIn("group: dependabot-why-${{ needs.resolve.outputs.number }}", job)
        self.assertIn("ref: ${{ github.sha }}", job)
        self.assertIn("persist-credentials: false", job)
        self.assertIn('scripts/dependabot_why.py --repo "$REPO" --human "$HUMAN" --pr "$PR"', job)

if __name__ == "__main__":
    unittest.main()
