"""The Terraform plan job runs in the `terraform-plan` environment (CHB-246, CHB-175).

The planner trusts only tokens of that environment (infra/gcp/planner.tf, CHB-175). A plan job that
drops the line gets no planner token, and every plan on a pull request breaks. The human approves
each run of the environment, so the line is also what keeps the state out of an unseen workflow.

The test reads the file as text: `python3 -I` has no YAML parser.
"""

import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "terraform-plan.yml"


def job_block(text: str, job: str) -> str:
    """The lines of one job under `jobs:`, up to the next job at the same indent."""
    match = re.search(rf"^  {re.escape(job)}:\n((?:    .*\n|\s*\n)*)", text, re.MULTILINE)
    if not match:
        raise AssertionError(f"no job {job} in {WORKFLOW.name}")
    return match.group(1)


class TerraformPlanWorkflowTest(unittest.TestCase):
    def test_the_plan_job_runs_in_the_terraform_plan_environment(self):
        block = job_block(WORKFLOW.read_text(), "plan")
        self.assertRegex(block, r"(?m)^    environment: terraform-plan$")

    def test_the_job_reader_sees_a_missing_environment(self):
        text = "jobs:\n  plan:\n    runs-on: ubuntu-latest\n  other:\n    environment: terraform-plan\n"
        self.assertNotRegex(job_block(text, "plan"), r"(?m)^    environment: terraform-plan$")


if __name__ == "__main__":
    unittest.main()
