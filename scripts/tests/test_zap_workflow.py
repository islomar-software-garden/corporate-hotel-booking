"""The ZAP baseline job keeps the properties CHB-25 promises.

It scans production only after the smoke tests pass on a deploy of main, with a scanner pinned by
digest, no credentials, and nothing depends on it: a red scan never blocks or rolls back a deploy.
The test reads the file as text: `python3 -I` has no YAML parser.
"""

import re
import subprocess
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / ".github" / "workflows" / "deploy.yml"


def job_block(text: str, job: str) -> str:
    match = re.search(rf"^  {re.escape(job)}:\n((?:    .*\n|\s*\n)*)", text, re.MULTILINE)
    if not match:
        raise AssertionError(f"no job {job} in {DEPLOY.name}")
    return match.group(1)


class ZapWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = DEPLOY.read_text(encoding="utf-8")
        cls.zap = job_block(cls.text, "zap")

    def test_it_runs_after_the_smoke_tests_pass_behind_the_main_gate(self):
        self.assertRegex(self.zap, r"(?m)^    needs: \[gate, smoke\]$")
        self.assertRegex(
            self.zap,
            r"(?m)^    if: needs\.gate\.result == 'success' && needs\.gate\.outputs\.sha != '' && needs\.smoke\.result == 'success'$",
        )

    def test_the_scanner_is_pinned_by_digest(self):
        image = re.search(r"(?m)^      ZAP_IMAGE: (\S+)$", self.zap)
        self.assertIsNotNone(image)
        self.assertRegex(image.group(1), r"^ghcr\.io/zaproxy/zaproxy:[\w.-]+@sha256:[0-9a-f]{64}$")
        self.assertIn('"$ZAP_IMAGE" \\\n            zap-baseline.py', self.zap)

    def test_the_scan_is_passive_and_holds_no_credentials(self):
        self.assertIn("zap-baseline.py", self.zap)
        self.assertNotIn("zap-full-scan", self.zap)
        self.assertNotIn("id-token", self.zap)
        self.assertNotIn("secrets.", self.zap)
        self.assertRegex(self.zap, r"(?m)^    permissions:\n      contents: read\n")

    def test_no_job_depends_on_it(self):
        needs = re.findall(r"(?m)^    needs: (.+)$", self.text)
        self.assertTrue(needs)
        self.assertFalse([line for line in needs if "zap" in line])

    def test_the_alerts_are_judged_against_the_rules_file(self):
        self.assertIn("-c rules.tsv", self.zap)
        self.assertIn("python3 -I scripts/zap_alerts.py", self.zap)
        self.assertIn('--summary "$GITHUB_STEP_SUMMARY"', self.zap)

    def test_the_scan_step_fails_when_zap_does_not_complete(self):
        # The step's own shell, from `rc=0` to `esac`, with a stub docker that exits with the code.
        block = re.search(r"(?ms)^          rc=0\n.*?^          esac\n", self.zap)
        self.assertIsNotNone(block, "the scan step keeps ZAP's exit code in rc")
        script = textwrap.dedent(block.group(0))
        for code, fails in ((0, False), (1, False), (2, False), (3, True), (125, True)):
            with self.subTest(code=code):
                run = subprocess.run(
                    ["bash", "-e", "-c", f"docker() {{ return {code}; }}\n{script}"],
                    capture_output=True, text=True, check=False, timeout=10,
                )
                self.assertEqual(run.returncode != 0, fails, run.stdout + run.stderr)
                self.assertIn(f"ZAP exited {code}", run.stdout)

    def test_the_report_is_kept_for_14_days(self):
        self.assertRegex(self.zap, r"uses: actions/upload-artifact@[0-9a-f]{40} ")
        self.assertIn("retention-days: 14", self.zap)


if __name__ == "__main__":
    unittest.main()
