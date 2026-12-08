"""CI applies infra/gcp on main only when it is safe (CHB-252, ADR-48ca).

Job 1 plans main read-only and records a fingerprint of the addresses and actions. After the
human's approval, job 2 plans again as the applier and asks `scripts/infra_apply.py check` what to
do: apply, nothing to do, or refuse. Deletes, replaces and budget changes stay a local apply.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import infra_apply  # noqa: E402


def plan(*changes: tuple[str, list[str], str]) -> dict:
    return {
        "resource_changes": [
            {"address": address, "type": kind, "change": {"actions": actions, "after": {"secret": "s3cr3t"}}}
            for address, actions, kind in changes
        ]
    }


SERVICE = ("google_cloud_run_v2_service.chb", ["create"], "google_cloud_run_v2_service")
ROLE = ('google_project_iam_member.applier["roles/viewer"]', ["update"], "google_project_iam_member")
BUCKET_DELETE = ("google_storage_bucket.old", ["delete"], "google_storage_bucket")
BUCKET_REPLACE = ("google_storage_bucket.tfstate", ["delete", "create"], "google_storage_bucket")
BUDGET = ("google_billing_budget.monthly", ["update"], "google_billing_budget")
UNCHANGED = ("google_service_account.applier", ["no-op"], "google_service_account")


class FingerprintTest(unittest.TestCase):
    def test_the_same_changes_in_another_order_give_the_same_fingerprint(self):
        self.assertEqual(infra_apply.fingerprint(plan(SERVICE, ROLE)), infra_apply.fingerprint(plan(ROLE, SERVICE)))

    def test_another_action_or_address_gives_another_fingerprint(self):
        base = infra_apply.fingerprint(plan(SERVICE))
        self.assertNotEqual(base, infra_apply.fingerprint(plan(("google_cloud_run_v2_service.chb", ["update"], "x"))))
        self.assertNotEqual(base, infra_apply.fingerprint(plan(SERVICE, ROLE)))

    def test_unchanged_resources_and_attribute_values_do_not_count(self):
        changed = plan(SERVICE)
        changed["resource_changes"][0]["change"]["after"] = {"secret": "other"}
        self.assertEqual(infra_apply.fingerprint(plan(SERVICE, UNCHANGED)), infra_apply.fingerprint(changed))

    def test_the_fingerprint_holds_no_address(self):
        self.assertRegex(infra_apply.fingerprint(plan(SERVICE)), r"^[0-9a-f]{64}$")


class DecideTest(unittest.TestCase):
    def test_matching_plans_apply(self):
        expected = infra_apply.fingerprint(plan(SERVICE, ROLE))
        self.assertEqual(infra_apply.decide(plan(ROLE, SERVICE), expected), "apply")

    def test_a_different_plan_is_refused(self):
        expected = infra_apply.fingerprint(plan(SERVICE))
        with self.assertRaises(infra_apply.Refused) as caught:
            infra_apply.decide(plan(SERVICE, ROLE), expected)
        self.assertIn("differs from the plan you approved", str(caught.exception))

    def test_a_delete_or_replace_is_refused_with_the_local_command(self):
        for change in (BUCKET_DELETE, BUCKET_REPLACE):
            with self.subTest(change=change[0]):
                found = plan(SERVICE, change)
                with self.assertRaises(infra_apply.Refused) as caught:
                    infra_apply.decide(found, infra_apply.fingerprint(found))
                message = str(caught.exception)
                self.assertIn(f"make -C ~/workspace/corporate-hotel-booking infra-plan ALLOW_DESTROY='{change[0]}'", message)
                self.assertIn("infra-apply ALLOW_DESTROY=", message)

    def test_a_budget_change_is_refused_with_the_local_command(self):
        found = plan(BUDGET)
        with self.assertRaises(infra_apply.Refused) as caught:
            infra_apply.decide(found, infra_apply.fingerprint(found))
        message = str(caught.exception)
        self.assertIn("google_billing_budget.monthly", message)
        self.assertIn("make -C ~/workspace/corporate-hotel-booking infra-plan", message)
        self.assertNotIn("ALLOW_DESTROY", message)

    def test_an_unknown_action_is_refused(self):
        found = plan(("google_storage_bucket.x", ["forget"], "google_storage_bucket"))
        with self.assertRaises(infra_apply.Refused):
            infra_apply.decide(found, infra_apply.fingerprint(found))

    def test_no_changes_is_nothing_to_do_even_after_a_local_apply_changed_the_plan(self):
        # Job 1 saw a delete; the human applied it locally; a re-run of job 2 finds nothing to do.
        expected = infra_apply.fingerprint(plan(BUCKET_DELETE))
        self.assertEqual(infra_apply.decide(plan(UNCHANGED), expected), "nothing")


class NewerTest(unittest.TestCase):
    def test_a_newer_infra_commit_skips_the_apply_and_names_its_run(self):
        message = infra_apply.newer("a" * 40, "b" * 40, "2", "https://github.com/o/r/actions/runs/9")
        self.assertIn("bbbbbbb", message)
        self.assertIn("https://github.com/o/r/actions/runs/9", message)

    def test_the_latest_infra_commit_goes_on(self):
        self.assertIsNone(infra_apply.newer("a" * 40, "a" * 40, "0", ""))

    def test_a_head_commit_outside_infra_gcp_goes_on(self):
        # A batch: an earlier commit of the push changed infra/gcp, the head did not. Nothing came after.
        self.assertIsNone(infra_apply.newer("a" * 40, "c" * 40, "0", ""))

    def test_an_unknown_change_count_stops_rather_than_applies(self):
        for changed in ("", "x"):
            with self.subTest(changed=changed), self.assertRaises(infra_apply.Refused):
                infra_apply.newer("a" * 40, "b" * 40, changed, "")

    def test_an_unnamed_newer_commit_stops(self):
        with self.assertRaises(infra_apply.Refused):
            infra_apply.newer("a" * 40, "", "1", "")


class MainTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, data: dict) -> str:
        path = self.folder / "plan.json"
        path.write_text(json.dumps(data))
        return str(path)

    def run_main(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = infra_apply.main(list(argv))
        return code, out.getvalue()

    def test_check_prints_the_decision_and_no_attribute_value(self):
        path = self.write(plan(SERVICE))
        code, out = self.run_main("check", path, "--expected", infra_apply.fingerprint(plan(SERVICE)))
        self.assertEqual((code, out.strip().splitlines()[-1]), (0, "apply"))
        self.assertNotIn("s3cr3t", out)

    def test_a_refusal_exits_1_with_an_error_annotation(self):
        path = self.write(plan(BUCKET_DELETE))
        code, out = self.run_main("check", path, "--expected", infra_apply.fingerprint(plan(BUCKET_DELETE)))
        self.assertEqual(code, 1)
        self.assertIn("::error::", out)
        self.assertNotIn("s3cr3t", out)

    def test_fingerprint_prints_the_digest_only(self):
        code, out = self.run_main("fingerprint", self.write(plan(SERVICE)))
        self.assertEqual((code, out.strip()), (0, infra_apply.fingerprint(plan(SERVICE))))

    def test_newer_prints_skip_or_go(self):
        self.assertEqual(self.run_main("newer", "a" * 40, "a" * 40, "0")[1].strip(), "go")
        code, out = self.run_main("newer", "a" * 40, "b" * 40, "1", "--run-url", "https://x/runs/1")
        self.assertEqual((code, out.strip().splitlines()[-1]), (0, "skip"))


if __name__ == "__main__":
    unittest.main()
