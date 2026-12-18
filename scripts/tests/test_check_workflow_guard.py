"""CHB-265: the required check `workflow-guard` takes the code owner's place for `.github/`."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_workflow_guard
from check_workflow_guard import (
    Bump,
    Evidence,
    FileChange,
    bump_problems,
    bumps_in_diff,
    decide,
    file_problems,
    guarded_changes,
    guarded_diff,
    main,
    parse_uses,
)
from git_sandbox import isolate_from_outer_repo

HEAD = "a" * 40
HUMAN = "islomar"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
OLD_SHA = "949feb2413d6458794dcd2491c4babbbce0c15c1"
NEW_SHA = "8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce"
OTHER_SHA = "c" * 40

# The diff of PR #252 for actions/setup-node (2026-12-09), one hunk.
SETUP_NODE_DIFF = f"""diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
index abaebbe..df82617 100644
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -146 +146 @@ jobs:
-      - uses: actions/setup-node@{OLD_SHA} # v7.1.0
+      - uses: actions/setup-node@{NEW_SHA} # v7.2.0
"""
SETUP_NODE = Bump("actions", "setup-node", "", OLD_SHA, NEW_SHA, "v7.2.0")
WORKFLOW_CHANGE = FileChange(".github/workflows/ci.yml", "M", "100644", "100644")


def dependabot_commit(sha=HEAD):
    return {
        "sha": sha,
        "author": {"login": "dependabot[bot]"},
        "committer": {"login": "web-flow"},
        "commit": {"verification": {"verified": True}, "message": "Bump actions/setup-node"},
    }


def agent_commit(sha=HEAD):
    return {
        "sha": sha,
        "author": {"login": "chb-factory-agent[bot]"},
        "committer": {"login": "chb-factory-agent[bot]"},
        "commit": {"verification": {"verified": True}, "message": "CHB-1: change ci"},
    }


def approval(commit_id=HEAD, user=HUMAN, state="APPROVED"):
    return {"user": {"login": user}, "state": state, "commit_id": commit_id}


class FakeFacts:
    """What GitHub says about the action repositories: tag -> commit, tag -> release time."""

    def __init__(self, tags=None, releases=None):
        self.tags = {("actions", "setup-node", "v7.2.0"): NEW_SHA} if tags is None else tags
        self.releases = (
            {("actions", "setup-node", "v7.2.0"): NOW - timedelta(days=7, minutes=1)}
            if releases is None
            else releases
        )
        self.calls = []

    def tag_commit(self, publisher, repo, tag):
        self.calls.append(("tag", publisher, repo, tag))
        return self.tags.get((publisher, repo, tag))

    def release_published(self, publisher, repo, tag):
        self.calls.append(("release", publisher, repo, tag))
        return self.releases.get((publisher, repo, tag))


def evidence(**overrides):
    values = {
        "changes": [WORKFLOW_CHANGE],
        "diff": SETUP_NODE_DIFF,
        "pr_author": "dependabot[bot]",
        "pr_head_ref": "dependabot/github_actions/actions-343912b5c9",
        "pr_head_sha": HEAD,
        "pr_commit_count": 1,
        "commits": [dependabot_commit()],
        "reviews": [],
        "human": HUMAN,
        "head_sha": HEAD,
    }
    values.update(overrides)
    return Evidence(**values)


class ParseUsesTest(unittest.TestCase):
    def test_reads_a_pinned_step(self):
        uses = parse_uses(f"      - uses: actions/setup-node@{NEW_SHA} # v7.2.0")
        self.assertEqual(
            (uses.prefix, uses.publisher, uses.repo, uses.path, uses.sha, uses.tag),
            ("      - uses: ", "actions", "setup-node", "", NEW_SHA, "v7.2.0"),
        )

    def test_reads_a_path_inside_the_action_repository(self):
        uses = parse_uses(f"    uses: github/codeql-action/upload-sarif@{NEW_SHA} # v4.31.0")
        self.assertEqual((uses.publisher, uses.repo, uses.path), ("github", "codeql-action", "/upload-sarif"))

    def test_refuses_every_other_form(self):
        for line in [
            "      - uses: actions/setup-node@v7.2.0",  # a tag, not a SHA
            f"      - uses: actions/setup-node@{NEW_SHA}",  # no version comment
            f"      - uses: actions/setup-node@{NEW_SHA} # v7.2.0 extra",
            f"      - uses: actions/setup-node@{NEW_SHA[:39]} # v7.2.0",
            f"      - uses: actions/setup-node@{NEW_SHA.upper()} # v7.2.0",
            f"      - uses: ./.github/actions/local@{NEW_SHA} # v1",
            f"      - uses: docker://alpine@sha256:{NEW_SHA} # v1",
            f"      - uses: 'actions/setup-node@{NEW_SHA}' # v7.2.0",
            f"      - uses: actions/setup-node/../x@{NEW_SHA} # v7.2.0",
            f"      - run: echo actions/setup-node@{NEW_SHA} # v7.2.0",
            f"      - uses: actions/setup-node@{NEW_SHA} # v7.2.0 ",
        ]:
            with self.subTest(line=line):
                self.assertIsNone(parse_uses(line))


class BumpsInDiffTest(unittest.TestCase):
    def test_a_sha_and_comment_bump_is_one_bump(self):
        self.assertEqual(bumps_in_diff(SETUP_NODE_DIFF), ([SETUP_NODE], []))

    def test_a_changed_line_that_is_not_uses_is_refused(self):
        diff = SETUP_NODE_DIFF + "@@ -150 +150 @@\n-          cache: npm\n+          cache: pip\n"
        bumps, problems = bumps_in_diff(diff)
        self.assertEqual(bumps, [SETUP_NODE])
        self.assertEqual(len(problems), 1)
        self.assertIn("cache: pip", problems[0])

    def test_an_added_line_is_refused(self):
        diff = SETUP_NODE_DIFF + f"@@ -150,0 +151 @@\n+      - uses: actions/checkout@{NEW_SHA} # v7.0.1\n"
        _, problems = bumps_in_diff(diff)
        self.assertEqual(len(problems), 1)
        self.assertIn("adds or removes lines", problems[0])

    def test_a_removed_line_is_refused(self):
        diff = SETUP_NODE_DIFF + "@@ -150 +149,0 @@\n-          cache: npm\n"
        _, problems = bumps_in_diff(diff)
        self.assertEqual(len(problems), 1)

    def test_a_new_action_in_place_of_the_old_one_is_refused(self):
        diff = SETUP_NODE_DIFF.replace("+      - uses: actions/setup-node@", "+      - uses: evil/setup-node@")
        bumps, problems = bumps_in_diff(diff)
        self.assertEqual(bumps, [])
        self.assertIn("another action", problems[0])

    def test_another_path_of_the_same_repository_is_refused(self):
        diff = SETUP_NODE_DIFF.replace("+      - uses: actions/setup-node@", "+      - uses: actions/setup-node/x@")
        self.assertIn("another action", bumps_in_diff(diff)[1][0])

    def test_a_changed_indent_or_step_prefix_is_refused(self):
        for new in ["+        - uses: actions/setup-node@", "+        uses: actions/setup-node@"]:
            diff = SETUP_NODE_DIFF.replace("+      - uses: actions/setup-node@", new)
            with self.subTest(new=new):
                self.assertTrue(bumps_in_diff(diff)[1])

    def test_a_tag_moved_to_an_unpinned_ref_is_refused(self):
        diff = SETUP_NODE_DIFF.replace(f"@{NEW_SHA} # v7.2.0", "@v7.2.0")
        self.assertTrue(bumps_in_diff(diff)[1])

    def test_a_binary_or_unparsed_diff_line_is_refused(self):
        diff = SETUP_NODE_DIFF + "Binary files a/x and b/x differ\n"
        self.assertTrue(bumps_in_diff(diff)[1])

    def test_an_empty_diff_has_no_bump(self):
        self.assertEqual(bumps_in_diff(""), ([], ["no `uses:` line changed"]))


class FileProblemsTest(unittest.TestCase):
    def test_a_modified_workflow_or_composite_action_is_fine(self):
        for path in [".github/workflows/ci.yml", ".github/workflows/x.yaml", ".github/actions/setup/action.yml"]:
            with self.subTest(path=path):
                self.assertEqual(file_problems([FileChange(path, "M", "100644", "100644")]), [])

    def test_other_files_and_other_changes_are_refused(self):
        for change in [
            FileChange(".github/CODEOWNERS", "M", "100644", "100644"),
            FileChange(".github/dependabot.yml", "M", "100644", "100644"),
            FileChange(".github/workflows/new.yml", "A", "000000", "100644"),
            FileChange(".github/workflows/ci.yml", "D", "100644", "000000"),
            FileChange(".github/workflows/ci.yml", "M", "100644", "100755"),
            FileChange(".github/workflows/ci.yml", "T", "100644", "120000"),
            FileChange(".github/workflows/sub/ci.yml", "M", "100644", "100644"),
            FileChange(".github/actions/setup/run.sh", "M", "100644", "100644"),
        ]:
            with self.subTest(change=change):
                self.assertEqual(len(file_problems([change])), 1)


class BumpProblemsTest(unittest.TestCase):
    def test_an_allowed_publisher_with_a_matching_tag_and_an_old_release_passes(self):
        self.assertEqual(bump_problems(SETUP_NODE, FakeFacts(), NOW), [])

    def test_a_publisher_outside_the_list_waits_without_any_lookup(self):
        facts = FakeFacts()
        bump = Bump("danielroe", "provenance-action", "", OLD_SHA, NEW_SHA, "v1.0.0")
        problems = bump_problems(bump, facts, NOW)
        self.assertEqual(len(problems), 1)
        self.assertIn("danielroe", problems[0])
        self.assertEqual(facts.calls, [])

    def test_the_publisher_compares_without_case(self):
        bump = Bump("Actions", "setup-node", "", OLD_SHA, NEW_SHA, "v7.2.0")
        facts = FakeFacts(tags={("Actions", "setup-node", "v7.2.0"): NEW_SHA},
                          releases={("Actions", "setup-node", "v7.2.0"): NOW - timedelta(days=8)})
        self.assertEqual(bump_problems(bump, facts, NOW), [])

    def test_a_tag_that_points_elsewhere_fails(self):
        facts = FakeFacts(tags={("actions", "setup-node", "v7.2.0"): OTHER_SHA})
        problems = bump_problems(SETUP_NODE, facts, NOW)
        self.assertEqual(len(problems), 1)
        self.assertIn(OTHER_SHA, problems[0])

    def test_a_sha_outside_the_action_repository_fails(self):
        # An impostor commit lives in a fork: no tag of the action repository points to it.
        facts = FakeFacts(tags={})
        problems = bump_problems(SETUP_NODE, facts, NOW)
        self.assertIn("no tag v7.2.0", problems[0])

    def test_a_release_younger_than_seven_days_fails(self):
        facts = FakeFacts(releases={("actions", "setup-node", "v7.2.0"): NOW - timedelta(days=6, hours=23)})
        problems = bump_problems(SETUP_NODE, facts, NOW)
        self.assertEqual(len(problems), 1)
        self.assertIn("younger than 7 days", problems[0])

    def test_a_tag_without_a_published_release_fails(self):
        facts = FakeFacts(releases={})
        self.assertIn("no published release", bump_problems(SETUP_NODE, facts, NOW)[0])


class DecideTest(unittest.TestCase):
    def test_a_pr_without_github_changes_passes(self):
        verdict = decide(evidence(changes=[], diff="", pr_author="someone"), FakeFacts(), NOW)
        self.assertTrue(verdict.ok)
        self.assertIn("No .github/ file changed", verdict.message)

    def test_a_dependabot_sha_bump_of_an_allowed_publisher_passes(self):
        verdict = decide(evidence(), FakeFacts(), NOW)
        self.assertTrue(verdict.ok, verdict.message)

    def test_an_agent_change_fails_until_the_human_approves_its_head(self):
        agent = {"pr_author": "chb-factory-agent[bot]", "pr_head_ref": "CHB-1-x", "commits": [agent_commit()]}
        waiting = decide(evidence(**agent), FakeFacts(), NOW)
        self.assertFalse(waiting.ok)
        self.assertIn("Needs an approval from islomar on the head commit", waiting.message)
        approved = decide(evidence(**agent, reviews=[approval()]), FakeFacts(), NOW)
        self.assertTrue(approved.ok, approved.message)

    def test_an_approval_of_an_older_commit_or_a_later_dismissal_does_not_count(self):
        agent = {"pr_author": "chb-factory-agent[bot]", "pr_head_ref": "CHB-1-x", "commits": [agent_commit()]}
        for reviews in [[approval(commit_id="b" * 40)], [approval(), approval(state="DISMISSED")],
                        [approval(user="someone-else")]]:
            with self.subTest(reviews=reviews):
                self.assertFalse(decide(evidence(**agent, reviews=reviews), FakeFacts(), NOW).ok)

    def test_a_dependabot_pr_with_a_human_commit_fails(self):
        verdict = decide(evidence(commits=[dependabot_commit(), agent_commit()], pr_commit_count=2), FakeFacts(), NOW)
        self.assertFalse(verdict.ok)
        self.assertIn("Not a Dependabot-only PR", verdict.message)

    def test_a_dependabot_pr_of_another_ecosystem_that_touches_github_fails(self):
        verdict = decide(evidence(pr_head_ref="dependabot/npm_and_yarn/x"), FakeFacts(), NOW)
        self.assertFalse(verdict.ok)
        self.assertIn("dependabot/github_actions/", verdict.message)

    def test_each_refusal_fails_with_its_reason(self):
        cases = {
            "non-uses line": evidence(diff=SETUP_NODE_DIFF + "@@ -9 +9 @@\n-on: push\n+on: pull_request_target\n"),
            "new action": evidence(diff=SETUP_NODE_DIFF.replace("+      - uses: actions/", "+      - uses: evil/")),
            "other file": evidence(changes=[WORKFLOW_CHANGE, FileChange(".github/CODEOWNERS", "M", "100644", "100644")]),
            "head moved": evidence(pr_head_sha="b" * 40),
            "truncated commit list": evidence(pr_commit_count=2),
            "no commits": evidence(commits=[], pr_commit_count=0),
        }
        for name, case in cases.items():
            with self.subTest(name=name):
                verdict = decide(case, FakeFacts(), NOW)
                self.assertFalse(verdict.ok)
                self.assertIn("Needs an approval from islomar", verdict.message)
        facts_cases = {
            "sha outside the repository": FakeFacts(tags={}),
            "tag elsewhere": FakeFacts(tags={("actions", "setup-node", "v7.2.0"): OTHER_SHA}),
            "young release": FakeFacts(releases={("actions", "setup-node", "v7.2.0"): NOW - timedelta(days=1)}),
        }
        for name, facts in facts_cases.items():
            with self.subTest(name=name):
                self.assertFalse(decide(evidence(), facts, NOW).ok)

    def test_a_publisher_outside_the_list_fails(self):
        diff = SETUP_NODE_DIFF.replace("actions/setup-node", "danielroe/provenance-action")
        verdict = decide(evidence(diff=diff), FakeFacts(), NOW)
        self.assertFalse(verdict.ok)
        self.assertIn("danielroe", verdict.message)

    def test_one_action_bumped_in_several_places_is_looked_up_once(self):
        hunk = SETUP_NODE_DIFF.split("@@ -146 +146 @@ jobs:\n", 1)[1]
        diff = SETUP_NODE_DIFF + "@@ -194 +194 @@ jobs:\n" + hunk
        facts = FakeFacts()
        self.assertTrue(decide(evidence(diff=diff), facts, NOW).ok)
        self.assertEqual(len(facts.calls), 2)

    def test_the_human_approval_passes_whatever_the_diff(self):
        diff = SETUP_NODE_DIFF + "@@ -9 +9 @@\n-on: push\n+on: pull_request_target\n"
        verdict = decide(evidence(diff=diff, reviews=[approval()]), FakeFacts(), NOW)
        self.assertTrue(verdict.ok)


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)  # noqa: S603,S607


def rev(repo, name):
    result = subprocess.run(["git", "-C", str(repo), "rev-parse", name], check=True, capture_output=True, text=True)  # noqa: S603,S607
    return result.stdout.strip()


class GitTest(unittest.TestCase):
    """guarded_changes and guarded_diff read real git output."""

    def setUp(self):
        isolate_from_outer_repo(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / ".github/workflows").mkdir(parents=True)
        self.workflow = self.repo / ".github/workflows/ci.yml"
        self.workflow.write_text(f"jobs:\n  a:\n    steps:\n      - uses: actions/setup-node@{OLD_SHA} # v7.1.0\n")
        (self.repo / "README.md").write_text("x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "checkout", "-q", "-b", "pr")

    def commit(self):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "change")
        return rev(self.repo, "main"), rev(self.repo, "pr")

    def test_a_bump_reads_as_one_modified_workflow_and_one_bump(self):
        self.workflow.write_text(self.workflow.read_text().replace(f"{OLD_SHA} # v7.1.0", f"{NEW_SHA} # v7.2.0"))
        (self.repo / "README.md").write_text("y\n")
        base, head = self.commit()
        with contextlib.chdir(self.repo):
            self.assertEqual(guarded_changes(base, head), [WORKFLOW_CHANGE])
            self.assertEqual(bumps_in_diff(guarded_diff(base, head)), ([SETUP_NODE], []))

    def test_a_mode_change_and_a_new_file_are_listed(self):
        self.workflow.chmod(0o755)
        (self.repo / ".github/workflows/new.yml").write_text("x: 1\n")
        base, head = self.commit()
        with contextlib.chdir(self.repo):
            changes = guarded_changes(base, head)
        self.assertEqual(
            changes,
            [
                FileChange(".github/workflows/ci.yml", "M", "100644", "100755"),
                FileChange(".github/workflows/new.yml", "A", "000000", "100644"),
            ],
        )
        self.assertEqual(len(file_problems(changes)), 2)

    def test_a_change_outside_github_is_not_listed(self):
        (self.repo / "README.md").write_text("y\n")
        base, head = self.commit()
        with contextlib.chdir(self.repo):
            self.assertEqual(guarded_changes(base, head), [])
            self.assertEqual(guarded_diff(base, head), "")


class MainTest(unittest.TestCase):
    def test_a_pass_reads_the_reviews_again_and_a_dismissal_in_between_fails(self):
        agent = {"pr_author": "chb-factory-agent[bot]", "pr_head_ref": "CHB-1-x", "commits": [agent_commit()]}
        first = evidence(**agent, reviews=[approval()])
        second = evidence(**agent, reviews=[approval(), approval(state="DISMISSED")])
        with mock.patch.dict(os.environ, {"GH_TOKEN": "t"}), \
                mock.patch.object(check_workflow_guard, "gather", side_effect=[first, second]), \
                contextlib.redirect_stdout(io.StringIO()):
            code = main(["--repo", "o/r", "--pr", "1", "--base", HEAD, "--head", HEAD, "--owner", HUMAN])
        self.assertEqual(code, 1)

    def test_without_a_token_it_is_a_configuration_error(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"GH_TOKEN": ""}), contextlib.redirect_stdout(out):
            code = main(["--repo", "o/r", "--pr", "1", "--base", HEAD, "--head", HEAD, "--owner", HUMAN])
        self.assertEqual(code, 2)

    def test_an_approval_after_more_than_one_page_of_reviews_counts(self):
        # github_get follows every page, so the 151st review is read like the first.
        pr = {"user": {"login": "chb-factory-agent[bot]"}, "head": {"ref": "CHB-1-x", "sha": HEAD}, "commits": 1}
        reviews = [approval(state="COMMENTED")] * 150 + [approval()]
        reads = [pr, [agent_commit()], reviews] * 2
        with mock.patch.dict(os.environ, {"GH_TOKEN": "t"}), \
                mock.patch.object(check_workflow_guard, "guarded_changes", return_value=[WORKFLOW_CHANGE]), \
                mock.patch.object(check_workflow_guard, "guarded_diff", return_value=SETUP_NODE_DIFF), \
                mock.patch.object(check_workflow_guard, "github_get", side_effect=reads), \
                contextlib.redirect_stdout(io.StringIO()):
            code = main(["--repo", "o/r", "--pr", "1", "--base", HEAD, "--head", HEAD, "--owner", HUMAN])
        self.assertEqual(code, 0)

    def test_the_script_starts_under_python_isolated_mode_as_the_workflow_runs_it(self):
        # workflow-guard.yml runs `python3 -I scripts/check_workflow_guard.py`; -I leaves the
        # script's folder off sys.path, so its import of check_supply_chain must not rely on it.
        root = Path(__file__).resolve().parents[2]
        env = {k: v for k, v in os.environ.items() if k != "GH_TOKEN"}
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-I", "scripts/check_workflow_guard.py", "--repo", "o/r", "--pr", "1",
             "--base", HEAD, "--head", HEAD, "--owner", HUMAN],
            cwd=root, env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("Error", result.stderr)
        self.assertIn("GH_TOKEN is not set", result.stdout)

    def test_exit_code_follows_the_verdict(self):
        for ok, code in [(True, 0), (False, 1)]:
            with self.subTest(ok=ok), mock.patch.dict(os.environ, {"GH_TOKEN": "t"}), \
                    mock.patch.object(check_workflow_guard, "gather", return_value=evidence()), \
                    mock.patch.object(check_workflow_guard, "decide",
                                      return_value=check_workflow_guard.Verdict(ok, "m")), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(["--repo", "o/r", "--pr", "1", "--base", HEAD, "--head", HEAD, "--owner", HUMAN]), code
                )


class GitHubFactsTest(unittest.TestCase):
    """The API reads: an annotated tag is followed to its commit; a 404 is no answer, not an error."""

    def test_an_annotated_tag_is_followed_to_its_commit(self):
        responses = {
            "/repos/actions/checkout/git/ref/tags/v1": {"object": {"type": "tag", "sha": "t" * 40}},
            f"/repos/actions/checkout/git/tags/{'t' * 40}": {"object": {"type": "commit", "sha": NEW_SHA}},
        }
        facts = check_workflow_guard.GitHubFacts("token")
        with mock.patch.object(check_workflow_guard, "github_get", side_effect=lambda p, t: responses[p]):
            self.assertEqual(facts.tag_commit("actions", "checkout", "v1"), NEW_SHA)

    def test_a_lightweight_tag_is_its_commit(self):
        facts = check_workflow_guard.GitHubFacts("token")
        body = {"object": {"type": "commit", "sha": NEW_SHA}}
        with mock.patch.object(check_workflow_guard, "github_get", return_value=body):
            self.assertEqual(facts.tag_commit("actions", "setup-node", "v7.2.0"), NEW_SHA)

    def test_a_missing_tag_or_release_is_none(self):
        import urllib.error

        error = urllib.error.HTTPError("u", 404, "Not Found", {}, None)
        self.addCleanup(error.close)
        facts = check_workflow_guard.GitHubFacts("token")
        with mock.patch.object(check_workflow_guard, "github_get", side_effect=error):
            self.assertIsNone(facts.tag_commit("actions", "setup-node", "v9"))
            self.assertIsNone(facts.release_published("actions", "setup-node", "v9"))

    def test_another_http_error_is_raised(self):
        import urllib.error

        error = urllib.error.HTTPError("u", 500, "boom", {}, None)
        self.addCleanup(error.close)
        facts = check_workflow_guard.GitHubFacts("token")
        with mock.patch.object(check_workflow_guard, "github_get", side_effect=error), \
                self.assertRaises(urllib.error.HTTPError):
            facts.tag_commit("actions", "setup-node", "v9")

    def test_the_release_time_is_published_at(self):
        facts = check_workflow_guard.GitHubFacts("token")
        body = {"published_at": "2026-12-02T02:48:31Z", "draft": False}
        with mock.patch.object(check_workflow_guard, "github_get", return_value=body):
            self.assertEqual(
                facts.release_published("actions", "setup-node", "v7.2.0"),
                datetime(2026, 12, 2, 2, 48, 31, tzinfo=UTC),
            )

    def test_a_draft_or_a_prerelease_is_none(self):
        facts = check_workflow_guard.GitHubFacts("token")
        for flag in ("draft", "prerelease"):
            body = {"published_at": "2026-12-02T02:48:31Z", "draft": False, "prerelease": False, flag: True}
            with self.subTest(flag=flag), mock.patch.object(check_workflow_guard, "github_get", return_value=body):
                self.assertIsNone(facts.release_published("actions", "setup-node", "v7.2.0"))

    def test_a_tag_is_quoted_in_the_path(self):
        facts = check_workflow_guard.GitHubFacts("token")
        seen = []
        with mock.patch.object(check_workflow_guard, "github_get",
                               side_effect=lambda p, t: seen.append(p) or {"object": {"type": "commit", "sha": NEW_SHA}}):
            facts.tag_commit("actions", "setup-node", "v1+build")
        self.assertEqual(seen, ["/repos/actions/setup-node/git/ref/tags/v1%2Bbuild"])


class WorkflowFileTest(unittest.TestCase):
    """workflow-guard.yml runs the check again on a review, and re-runs its own failed runs.

    Read as text: `python3 -I` has no YAML parser. merge_group and the cancel rule are covered by
    test_required_check_workflows.py, which reads the required checks from infra/github.
    """

    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[2]
        cls.text = (root / ".github/workflows/workflow-guard.yml").read_text(encoding="utf-8")

    def test_a_review_submitted_or_dismissed_runs_the_check_again(self):
        self.assertRegex(self.text, r"(?m)^  pull_request_review:\n    types: \[submitted, dismissed\]$")

    def test_the_check_step_runs_on_review_events_too(self):
        step = self.text.split("- name: .github/ changes need", 1)[1].split("- name:", 1)[0]
        self.assertIn("if: github.event_name != 'merge_group'", step)
        self.assertIn("python3 -I scripts/check_workflow_guard.py", step)

    def test_a_passing_review_run_reruns_the_failed_runs_of_this_workflow(self):
        step = self.text.split("- name: Re-run the failed runs of this head", 1)[1]
        self.assertIn("if: success() && github.event_name == 'pull_request_review'", step)
        self.assertIn("--workflow workflow-guard.yml", step)

    def test_the_job_is_named_like_the_required_check(self):
        self.assertRegex(self.text, r"(?m)^  workflow-guard:$")


if __name__ == "__main__":
    unittest.main()
