import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plan_summary import MARKER, RESOURCE_DESCRIPTIONS, StateError, error_lines, failure_comment, main, state_variables, summarize

ROOT = Path(__file__).resolve().parents[2]
CANARY = "canary-value-9f3a"
EMAIL = "human@example.org"


def change(address, *actions, before=None, after=None):
    return {
        "address": address,
        "type": address.split(".")[0],
        "change": {"actions": list(actions), "before": before, "after": after},
    }


PLAN = {
    "format_version": "1.2",
    "resource_changes": [
        change("google_project_service.run", "no-op"),
        change("google_service_account.new", "create", after={"display_name": CANARY}),
        change("google_cloud_run_v2_service.chb", "update", before={"x": CANARY}, after={"x": "other"}),
        change("google_billing_budget.monthly", "delete", before={"billing_account": CANARY}),
        change("google_monitoring_notification_channel.email", "delete", "create", before={"labels": {"e": EMAIL}}),
        change('google_project_iam_member.planner["roles/viewer"]', "create"),
        change("data.google_project.p", "read"),
    ],
    "output_changes": {"leak": {"actions": ["create"], "after": CANARY}},
    "variables": {"alert_email": {"value": EMAIL}},
    "prior_state": {"values": {"root_module": {"resources": [{"values": {"billing_account": CANARY}}]}}},
}
STATE = {
    "values": {
        "root_module": {
            "resources": [
                {"address": "google_billing_budget.monthly", "values": {"billing_account": "AAAAAA-BBBBBB-CCCCCC"}},
                {
                    "address": "google_monitoring_notification_channel.email",
                    "values": {"labels": {"email_address": EMAIL}},
                },
            ]
        }
    }
}


class SummarizeTest(unittest.TestCase):
    def setUp(self):
        self.text = summarize(PLAN, sha="abc1234", run_url="https://example.invalid/run/1")

    def test_counts_follow_terraform_with_a_replace_in_add_and_destroy(self):
        self.assertIn("3 to add, 1 to change, 2 to destroy", self.text)

    def test_every_changed_address_is_listed_with_its_action(self):
        self.assertIn("`google_service_account.new` | create", self.text)
        self.assertIn("`google_cloud_run_v2_service.chb` | update", self.text)
        self.assertIn("`google_billing_budget.monthly` | delete", self.text)
        self.assertIn("`google_monitoring_notification_channel.email` | replace", self.text)
        self.assertIn('`google_project_iam_member.planner["roles/viewer"]` | create', self.text)

    def test_no_op_and_read_are_not_listed(self):
        self.assertNotIn("google_project_service.run", self.text)
        self.assertNotIn("data.google_project.p", self.text)

    def test_no_value_from_the_plan_reaches_the_summary(self):
        self.assertNotIn(CANARY, self.text)
        self.assertNotIn(EMAIL, self.text)
        self.assertNotIn("leak", self.text)

    def test_the_comment_starts_with_the_marker_that_finds_it_again(self):
        self.assertTrue(self.text.startswith(MARKER))

    def test_names_the_commit_and_the_run(self):
        self.assertIn("abc1234", self.text)
        self.assertIn("https://example.invalid/run/1", self.text)

    def test_a_plan_without_changes_says_so(self):
        text = summarize({"resource_changes": [change("a.b", "no-op")]}, sha="abc1234", run_url="u")
        self.assertIn("0 to add, 0 to change, 0 to destroy", text)
        self.assertIn("No changes", text)

    def test_a_plan_without_resource_changes_is_empty(self):
        self.assertIn("0 to add", summarize({}, sha="abc1234", run_url="u"))

    def test_an_unknown_action_is_shown_as_it_is_and_counted_nowhere(self):
        text = summarize({"resource_changes": [change("a.b", "forget")]}, sha="s", run_url="u")
        self.assertIn("`a.b` | forget", text)
        self.assertIn("0 to add, 0 to change, 0 to destroy", text)

    def test_an_address_cannot_break_the_markdown_table(self):
        text = summarize({"resource_changes": [change("a.b|c`d\nx", "create")]}, sha="s", run_url="u")
        self.assertNotIn("a.b|c", text)
        self.assertNotIn("`d", text)

    def test_a_long_list_is_cut_and_says_how_many_are_left(self):
        many = [change(f"a.r{i}", "create") for i in range(150)]
        text = summarize({"resource_changes": many}, sha="s", run_url="u")
        self.assertIn("150 to add", text)
        self.assertIn("50 more", text)
        self.assertNotIn("a.r149", text)


class PlainWordsTest(unittest.TestCase):
    """CHB-248: the comment explains itself to a reader who does not know Terraform."""

    def setUp(self):
        self.text = summarize(PLAN, sha="abc1234", run_url="https://example.invalid/run/1")

    def test_opens_with_a_plain_summary_of_the_counts(self):
        self.assertIn("would create 2 new things, edit 1 existing thing, replace 1 thing (delete and create again) and delete 1 thing in Google Cloud", self.text)

    def test_says_nothing_changes_before_the_human_applies(self):
        self.assertIn("Nothing changes in Google Cloud until the human applies it", self.text)
        self.assertIn(
            "`make -C ~/workspace/corporate-hotel-booking infra-plan`, "
            "then `make -C ~/workspace/corporate-hotel-booking infra-apply`",
            self.text,
        )

    def test_the_summary_comes_before_the_table(self):
        self.assertLess(self.text.index("In plain words"), self.text.index("| Resource |"))

    def test_a_single_update_reads_naturally(self):
        text = summarize(
            {"resource_changes": [change("google_iam_workload_identity_pool_provider.github_pr", "update")]},
            sha="s",
            run_url="u",
        )
        self.assertIn("would edit 1 existing thing in Google Cloud. Nothing is created or deleted.", text)
        self.assertIn(
            "| `google_iam_workload_identity_pool_provider.github_pr` | update | "
            "The rule that decides which GitHub workflows may log in to Google Cloud. "
            "Edited in place: it is not deleted, but what it does may change at once. |",
            text,
        )

    def test_each_row_says_what_the_resource_is_and_what_happens_to_it(self):
        self.assertIn("A robot account that a workflow or the app acts as. Created new. |", self.text)
        self.assertIn("A running app (a Cloud Run service). Edited in place: it is not deleted", self.text)

    def test_a_delete_and_a_replace_are_in_bold(self):
        self.assertIn("**Deleted.**", self.text)
        self.assertIn("**Deleted, then created again.**", self.text)

    def test_a_destroy_gets_a_bold_warning_that_names_the_loss(self):
        self.assertIn("**Warning: 2 things would be deleted.", self.text)

    def test_a_destroy_says_infra_plan_asks_for_allow_destroy(self):
        self.assertIn("names the `ALLOW_DESTROY=...` value to add", self.text)

    def test_a_destroy_has_one_warning_only(self):
        self.assertEqual(self.text.count("behind `main`"), 1)
        self.assertEqual(self.text.count("Warning"), 1)

    def test_create_and_update_without_a_delete(self):
        plan = {"resource_changes": [change("google_service_account.a", "create"), change("google_project_service.b", "update")]}
        text = summarize(plan, sha="s", run_url="u")
        self.assertIn("would create 1 new thing and edit 1 existing thing in Google Cloud.", text)
        self.assertNotIn("Nothing is created or deleted", text)
        self.assertNotIn("Warning", text)

    def test_a_replace_alone_creates_deletes_and_warns(self):
        text = summarize({"resource_changes": [change("google_storage_bucket.s", "delete", "create")]}, sha="s", run_url="u")
        self.assertIn("would replace 1 thing (delete and create again) in Google Cloud.", text)
        self.assertIn("**Warning: 1 thing would be deleted. Whatever it holds or allows is lost.**", text)

    def test_unexplained_actions_do_not_read_as_no_change(self):
        text = summarize({"resource_changes": [change("a.b", "forget")]}, sha="s", run_url="u")
        self.assertNotIn("changes nothing", text)
        self.assertIn("1 thing has an action this comment cannot explain", text)

    def test_an_unexplained_action_next_to_an_update_is_named(self):
        plan = {"resource_changes": [change("google_project_service.b", "update"), change("a.b", "forget")]}
        text = summarize(plan, sha="s", run_url="u")
        self.assertIn("would edit 1 existing thing in Google Cloud.", text)
        self.assertIn("1 thing has an action this comment cannot explain", text)
        self.assertNotIn("Nothing is created or deleted", text)
        self.assertIn("| `a.b` | forget | No plain-words description yet for `a`. Terraform action `forget`. |", text)

    def test_a_plan_without_a_destroy_has_no_warning(self):
        text = summarize({"resource_changes": [change("google_service_account.a", "create")]}, sha="s", run_url="u")
        self.assertNotIn("Warning", text)

    def test_an_unknown_type_says_it_has_no_description(self):
        text = summarize({"resource_changes": [change("google_new_thing.x", "create")]}, sha="s", run_url="u")
        self.assertIn("No plain-words description yet for `google_new_thing`. Created new.", text)

    def test_an_action_cannot_break_the_markdown_table(self):
        text = summarize({"resource_changes": [change("a.b", "evil|act`")]}, sha="s", run_url="u")
        self.assertNotIn("evil|", text)
        self.assertNotIn("act`", text)

    def test_a_type_cannot_break_the_markdown_table(self):
        item = change("x.y", "create")
        item["type"] = "evil|type`"
        text = summarize({"resource_changes": [item]}, sha="s", run_url="u")
        self.assertNotIn("evil|", text)

    def test_every_resource_type_in_infra_gcp_has_a_description(self):
        types = set()
        for path in (ROOT / "infra" / "gcp").rglob("*.tf"):
            types |= set(re.findall(r'^resource "([a-z0-9_]+)"', path.read_text(encoding="utf-8"), re.M))
        self.assertTrue(types)
        self.assertEqual(sorted(types - set(RESOURCE_DESCRIPTIONS)), [])

    def test_a_plan_without_changes_says_so_in_plain_words(self):
        text = summarize({}, sha="s", run_url="u")
        self.assertIn("this PR changes nothing in Google Cloud.", text)


class MainStageTest(unittest.TestCase):
    """CHB-252: the plan of main, before the human approves the infra-apply job."""

    def setUp(self):
        self.text = summarize(PLAN, sha="abc1234", run_url="https://example.invalid/run/1", stage="main")

    def test_it_says_the_merge_happened_and_the_approval_applies_it(self):
        self.assertIn("This merge would", self.text)
        self.assertNotIn("After the merge, this PR would", self.text)
        self.assertIn("approves the `infra-apply` job of [this run](https://example.invalid/run/1)", self.text)

    def test_a_delete_says_ci_refuses_it_and_the_run_names_the_local_command(self):
        self.assertIn("CI refuses it", self.text)

    def test_it_has_its_own_marker_and_title(self):
        self.assertIn("<!-- chb-terraform-apply -->", self.text)
        self.assertNotIn(MARKER, self.text)
        self.assertIn("on `main`", self.text)

    def test_no_changes_says_google_cloud_matches_main(self):
        text = summarize({"resource_changes": []}, sha="abc1234", run_url="u", stage="main")
        self.assertIn("Google Cloud already matches `main`", text)

    def test_no_attribute_value_reaches_it(self):
        self.assertNotIn(CANARY, self.text)
        self.assertNotIn(EMAIL, self.text)

    def test_the_command_line_takes_the_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp, "plan.json")
            plan.write_text(json.dumps(PLAN))
            body = Path(tmp, "body.md")
            with contextlib.redirect_stdout(io.StringIO()):
                code = main(["summary", str(plan), str(body), "--sha", "abc1234", "--run-url", "u", "--stage", "main"])
            self.assertEqual(code, 0)
            self.assertIn("This merge would", body.read_text())


class FailureCommentTest(unittest.TestCase):
    def test_says_the_plan_failed_and_points_to_the_run_without_details(self):
        text = failure_comment(sha="abc1234", run_url="https://example.invalid/run/1")
        self.assertTrue(text.startswith(MARKER))
        self.assertIn("failed", text)
        self.assertIn("https://example.invalid/run/1", text)


class ErrorLinesTest(unittest.TestCase):
    def test_keeps_error_lines_with_and_without_the_box_border(self):
        log = "Refreshing state... [id=secret-id]\n╷\n│ Error: Failed to get existing workspaces\n│ \n│   with google_x.y,\n╵\nError: boom\n"
        self.assertEqual(error_lines(log), ["Error: Failed to get existing workspaces", "Error: boom"])

    def test_plan_text_is_not_an_error_line(self):
        log = '  # google_x.y will be created\n  + resource "google_x" "y" {\n      + name = "n"\n    }\nPlan: 1 to add, 0 to change, 0 to destroy.\n'
        self.assertEqual(error_lines(log), [])

    def test_a_long_error_line_is_cut(self):
        self.assertLessEqual(len(error_lines("Error: " + "x" * 5000)[0]), 400)


class StateVariablesTest(unittest.TestCase):
    def test_reads_the_billing_account_and_the_alert_address_from_the_state(self):
        self.assertEqual(
            state_variables(STATE),
            {"TF_VAR_billing_account": "AAAAAA-BBBBBB-CCCCCC", "TF_VAR_alert_email": EMAIL},
        )

    def test_a_state_without_them_is_an_error_that_names_the_address_not_a_value(self):
        with self.assertRaises(StateError) as caught:
            state_variables({"values": {"root_module": {"resources": []}}})
        self.assertIn("google_billing_budget.monthly", str(caught.exception))

    def test_an_empty_state_is_an_error(self):
        with self.assertRaises(StateError):
            state_variables({})


class MainTest(unittest.TestCase):
    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(list(args))
        return code, out.getvalue()

    def test_summary_writes_the_body_and_prints_only_the_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp, "plan.json")
            plan.write_text(json.dumps(PLAN))
            body = Path(tmp, "body.md")
            code, printed = self.run_main("summary", str(plan), str(body), "--sha", "abc1234", "--run-url", "u")
            self.assertEqual(code, 0)
            self.assertTrue(printed.strip())
            self.assertEqual(body.read_text(), printed.rstrip("\n") + "\n")
            self.assertNotIn(CANARY, printed)
            self.assertNotIn(CANARY, body.read_text())

    def test_summary_of_unreadable_json_prints_no_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp, "plan.json")
            plan.write_text("{" + CANARY)
            code, printed = self.run_main("summary", str(plan), str(Path(tmp, "b.md")), "--sha", "s", "--run-url", "u")
            self.assertEqual(code, 1)
            self.assertNotIn(CANARY, printed)

    def test_state_vars_masks_each_value_and_writes_the_env_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp, "state.json")
            state.write_text(json.dumps(STATE))
            env = Path(tmp, "env")
            code, printed = self.run_main("state-vars", str(state), str(env))
            self.assertEqual(code, 0)
            self.assertIn("::add-mask::AAAAAA-BBBBBB-CCCCCC", printed)
            self.assertIn(f"::add-mask::{EMAIL}", printed)
            self.assertEqual(
                env.read_text().splitlines(),
                ["TF_VAR_billing_account=AAAAAA-BBBBBB-CCCCCC", f"TF_VAR_alert_email={EMAIL}"],
            )

    def test_state_vars_refuses_a_value_with_a_line_break(self):
        state = json.loads(json.dumps(STATE))
        state["values"]["root_module"]["resources"][0]["values"]["billing_account"] = "A\nB"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "state.json")
            path.write_text(json.dumps(state))
            code, _ = self.run_main("state-vars", str(path), str(Path(tmp, "env")))
            self.assertEqual(code, 1)

    def test_errors_prints_only_error_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp, "plan.log")
            log.write_text(f"  + name = \"{CANARY}\"\n│ Error: nope\n")
            code, printed = self.run_main("errors", str(log))
            self.assertEqual(code, 0)
            self.assertEqual(printed.strip(), "Error: nope")

    def test_failure_writes_the_failure_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp, "body.md")
            code, _ = self.run_main("failure", str(body), "--sha", "abc1234", "--run-url", "u")
            self.assertEqual(code, 0)
            self.assertIn("failed", body.read_text())


class WorkflowTest(unittest.TestCase):
    """The workflow file keeps the properties the ticket promises (CHB-13)."""

    @classmethod
    def setUpClass(cls):
        full = (ROOT / ".github/workflows/terraform-plan.yml").read_text(encoding="utf-8")
        cls.text = "\n".join(line for line in full.splitlines() if not line.lstrip().startswith("#")) + "\n"

    def test_runs_on_pull_requests_that_change_infra_gcp_only(self):
        self.assertIn("pull_request:", self.text)
        self.assertRegex(self.text, r"paths:\s*\n\s*- infra/gcp/\*\*")
        self.assertNotIn("push:", self.text)
        self.assertNotIn("pull_request_target", self.text)

    def test_plans_without_a_lock_and_never_applies(self):
        self.assertIn("plan -lock=false", self.text)
        self.assertNotRegex(self.text, r"terraform (apply|destroy|import|state (rm|mv|push))")

    def test_the_plan_goes_to_a_file_and_nothing_prints_it(self):
        self.assertIn("-out=", self.text)
        for line in re.findall(r"terraform .*", self.text):
            if "terraform show" in line or "terraform plan" in line:
                self.assertRegex(line, r"> \"\$out/", line)
        self.assertNotRegex(self.text, r"terraform show(?! -json)")

    def test_every_action_is_one_that_ci_and_deploy_already_use(self):
        used = set()
        for name in ("ci.yml", "deploy.yml"):
            used |= set(re.findall(r"uses:\s*(\S+)@", (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")))
        mine = set(re.findall(r"uses:\s*(\S+)@", self.text))
        self.assertTrue(mine)
        self.assertLessEqual(mine, used)
        for line in re.findall(r"uses:\s*(\S+)", self.text):
            self.assertRegex(line, r"@[0-9a-f]{40}$")

    def test_terraform_is_checked_by_the_same_sha256_as_ci(self):
        ci = re.search(r"TERRAFORM_SHA256: ([0-9a-f]{64})", (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
        mine = re.search(r"TERRAFORM_SHA256: ([0-9a-f]{64})", self.text)
        self.assertTrue(ci and mine)
        self.assertEqual(ci.group(1), mine.group(1))
        self.assertIn("sha256sum -c", self.text)
        self.assertIn("infra/gcp/.terraform-version", self.text)

    def test_the_job_asks_for_the_least_it_needs(self):
        perms = re.search(r"\n    permissions:\n((?:      .*\n)+)", self.text)
        self.assertTrue(perms)
        self.assertEqual(
            sorted(line.split("#")[0].strip() for line in perms.group(1).splitlines()),
            ["contents: read", "id-token: write", "pull-requests: write"],
        )
        self.assertRegex(self.text, r"\npermissions: \{\}\n")

    def test_forks_are_skipped(self):
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", self.text)

    def test_authenticates_as_the_planner_through_the_pr_pool(self):
        self.assertIn("workloadIdentityPools/github-pr/providers/github-pr", self.text)
        self.assertIn("github-planner@", self.text)

    def test_the_checkout_keeps_no_token(self):
        self.assertIn("persist-credentials: false", self.text)

    def test_the_comment_uses_the_workflow_token(self):
        self.assertIn("GH_TOKEN: ${{ github.token }}", self.text)


if __name__ == "__main__":
    unittest.main()
