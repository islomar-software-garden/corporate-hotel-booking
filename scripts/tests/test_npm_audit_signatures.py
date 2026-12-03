"""CHB-239: `npm audit signatures` tries again when the npm registry fails, and only then."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from npm_audit_signatures import PAUSES, TIMED_OUT, TRY_TIMEOUT, Result, main, run_npm

# npm output of the failed runs, as the CI logs show it.
# PR #196, run 46862974520 (2026-12-02), job e2e.
IDLE_TIMEOUT = """npm error code EIDLETIMEOUT
npm error errno EIDLETIMEOUT
npm error Invalid response body while trying to fetch https://registry.npmjs.org/playwright-core: Idle timeout reached for host `registry.npmjs.org:443`
npm error A complete log of this run can be found in: /home/runner/.npm/_logs/2026-12-02T10_38_32_507Z-debug-0.log
"""
# PR #199, run 46867083566 (2026-12-02), job frontend. The same error removed #208 from the merge queue.
INVALID_JSON = """npm error code FETCH_ERROR
npm error errno FETCH_ERROR
npm error invalid json response body at https://registry.npmjs.org/-/npm/v1/attestations/@oxlint%2fbinding-linux-x64-gnu@1.95.0 reason: Unexpected token 'O', "OK
npm error " is not valid JSON
npm error A complete log of this run can be found in: /home/runner/.npm/_logs/2026-12-02T11_01_56_779Z-debug-0.log
"""
PASSED = "audited 103 packages in 2s\n\n103 packages have verified registry signatures\n"
# Not from a log: no run of this repository had an invalid signature. Any output without a
# registry error code takes the same path.
INVALID_SIGNATURE = """audited 103 packages in 2s

1 package has an invalid registry signature:

left-pad@1.3.0 (https://registry.npmjs.org/)

Someone might have tampered with this package since it was published on the registry!
"""


class NpmAuditSignaturesTest(unittest.TestCase):
    def run_main(self, *results):
        """Exit code, output, number of tries and pauses for a sequence of npm results."""
        left = list(results)
        pauses = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(run=lambda: left.pop(0), sleep=pauses.append)
        return code, out.getvalue(), len(results) - len(left), pauses

    def test_tries_again_after_a_registry_error_and_passes(self):
        for name, output in {"#196": IDLE_TIMEOUT, "#199": INVALID_JSON}.items():
            with self.subTest(name):
                code, out, tries, pauses = self.run_main(Result(1, output), Result(0, PASSED))
                self.assertEqual((code, tries, pauses), (0, 2, [PAUSES[0]]))
                self.assertIn(output, out)
                self.assertIn("::warning::", out)

    def test_passes_on_the_last_try(self):
        code, _, tries, pauses = self.run_main(
            Result(1, IDLE_TIMEOUT), Result(1, INVALID_JSON), Result(0, PASSED)
        )
        self.assertEqual((code, tries, pauses), (0, 3, list(PAUSES)))

    def test_other_network_and_registry_codes_get_a_new_try(self):
        for error in ("ECONNRESET", "EHOSTUNREACH", "ENOTFOUND", "EAI_AGAIN", "E429", "E503"):
            with self.subTest(error):
                output = f"npm error code {error}\n"
                self.assertEqual(self.run_main(Result(1, output), Result(0, PASSED))[0], 0)

    def test_an_invalid_signature_fails_on_the_first_try(self):
        code, out, tries, pauses = self.run_main(Result(1, INVALID_SIGNATURE), Result(0, PASSED))
        self.assertEqual((code, tries, pauses), (1, 1, []))
        self.assertIn("::error::", out)

    def test_an_invalid_signature_after_a_registry_error_fails_at_once(self):
        code, _, tries, _ = self.run_main(
            Result(1, INVALID_JSON), Result(1, INVALID_SIGNATURE), Result(0, PASSED)
        )
        self.assertEqual((code, tries), (1, 2))

    def test_other_npm_errors_fail_on_the_first_try(self):
        for error in ("EATTESTATIONVERIFY", "EINTEGRITY", "E404", "ELOCKVERIFY"):
            with self.subTest(error):
                alone = f"npm error code {error}\n"
                self.assertEqual(self.run_main(Result(1, alone), Result(0, PASSED))[2], 1)
                mixed = INVALID_JSON + alone
                self.assertEqual(self.run_main(Result(1, mixed), Result(0, PASSED))[2], 1)

    def test_fails_when_every_try_ends_in_a_registry_error(self):
        code, out, tries, _ = self.run_main(*[Result(1, INVALID_JSON)] * (len(PAUSES) + 1))
        self.assertEqual((code, tries), (1, len(PAUSES) + 1))
        self.assertIn("::error::", out)

    def test_a_try_that_hangs_is_stopped_keeps_its_output_and_gets_a_new_try(self):
        with tempfile.TemporaryDirectory() as tmp:
            npm = Path(tmp, "npm")
            npm.write_text("#!/bin/sh\necho started\nexec sleep 30\n")
            npm.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}:{os.environ['PATH']}"}):
                hung = run_npm(timeout=1)
        self.assertEqual(hung, Result(TIMED_OUT, "started\n", timed_out=True))
        code, out, tries, _ = self.run_main(hung, Result(0, PASSED))
        self.assertEqual((code, tries), (0, 2))
        self.assertIn("started\n", out)
        self.assertIn("gave no answer in time", out)

    def test_every_try_hanging_fails_well_inside_the_ten_minute_jobs(self):
        hung = Result(TIMED_OUT, "", timed_out=True)
        self.assertEqual(self.run_main(*[hung] * (len(PAUSES) + 1))[0], TIMED_OUT)
        self.assertLessEqual((len(PAUSES) + 1) * TRY_TIMEOUT + sum(PAUSES), 240)

    def test_the_script_runs_npm_audit_signatures_in_the_current_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            npm = Path(tmp, "npm")
            npm.write_text('#!/bin/sh\necho "npm $* in $(pwd -P)"\n')
            npm.chmod(0o755)
            done = subprocess.run(
                [sys.executable, "-I", str(ROOT / "scripts/npm_audit_signatures.py")],
                cwd=tmp,
                env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout, f"npm audit signatures in {Path(tmp).resolve()}\n")


class WorkflowsTest(unittest.TestCase):
    def test_three_jobs_use_the_script_and_no_workflow_calls_npm_directly(self):
        workflows = ROOT / ".github/workflows"
        for path in [*workflows.glob("*.yml"), *workflows.glob("*.yaml")]:
            with self.subTest(path.name):
                self.assertNotIn("npm audit signatures", path.read_text())
        ci = (workflows / "ci.yml").read_text()
        self.assertEqual(ci.count("run: python3 -I ../scripts/npm_audit_signatures.py"), 3)


if __name__ == "__main__":
    unittest.main()
