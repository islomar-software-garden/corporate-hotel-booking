import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_supply_chain
from check_supply_chain import (
    Evidence,
    changed_files,
    decide,
    gather,
    github_get,
    is_dependabot_commit,
    is_supply_chain_file,
    lockfile_update_type,
    main,
    owner_approved_head,
    parse_updated_dependencies,
    pr_update_risks,
    range_update_type,
    release_age_change,
    update_risks,
)
from git_sandbox import isolate_from_outer_repo

HEAD = "a" * 40
OLD = "b" * 40
OWNER = "islomar"


# Commit messages as Dependabot wrote them on PRs #2 and #3 (2026-11-05).
PR2_REQUIREMENT_UPDATE = (
    (
        "Update uvicorn[standard] requirement from >=0.40 to >=0.54.0 in /backend\n\n"
        "Updates the requirements on [uvicorn[standard]](https://github.com/Kludex/uvicorn)"
        " to permit the latest version.\n"
    )
    + """- [Release notes](https://github.com/Kludex/uvicorn/releases)
- [Changelog](https://github.com/Kludex/uvicorn/blob/main/docs/release-notes.md)
- [Commits](https://github.com/Kludex/uvicorn/compare/0.40.0...0.54.0)

---
updated-dependencies:
- dependency-name: uvicorn[standard]
  dependency-version: 0.54.0
  dependency-type: direct:production
...

Signed-off-by: dependabot[bot] <support@github.com>"""
)

PR3_MAJOR = """Bump jsdom from 29.1.1 to 30.1.3 in /frontend

Bumps [jsdom](https://github.com/jsdom/jsdom) from 29.1.1 to 30.1.3.
- [Release notes](https://github.com/jsdom/jsdom/releases)
- [Commits](https://github.com/jsdom/jsdom/compare/v29.1.1...v30.1.3)

---
updated-dependencies:
- dependency-name: jsdom
  dependency-version: 30.1.3
  dependency-type: direct:development
  update-type: version-update:semver-major
...

Signed-off-by: dependabot[bot] <support@github.com>"""

# PR #3's message with a safe update type: what a minor bump looks like.
SAFE_MINOR = PR3_MAJOR.replace("30.1.3", "29.2.0").replace("semver-major", "semver-minor")

# A grouped update: one entry per dependency, with the group name.
GROUP = """Bump the vite group in /frontend with 2 updates

---
updated-dependencies:
- dependency-name: vite
  dependency-version: 8.4.0
  dependency-type: direct:development
  update-type: version-update:semver-minor
  dependency-group: vite
- dependency-name: "@vitejs/plugin-react"
  dependency-version: 6.0.2
  dependency-type: direct:development
  update-type: version-update:semver-patch
  dependency-group: vite
...

Signed-off-by: dependabot[bot] <support@github.com>"""


# Commit message as Dependabot wrote it on PR #134 (2026-11-18): a Terraform provider bump.
PR134_TERRAFORM = """Bump hashicorp/google

Bumps the terraform-providers group with 1 update in the /infra/gcp directory: [hashicorp/google](https://github.com/hashicorp/terraform-provider-google).


Updates `hashicorp/google` from 8.10.0 to 8.11.0
- [Release notes](https://github.com/hashicorp/terraform-provider-google/releases)
- [Changelog](https://github.com/hashicorp/terraform-provider-google/blob/main/CHANGELOG.md)
- [Commits](https://github.com/hashicorp/terraform-provider-google/compare/v8.10.0...v8.11.0)

---
updated-dependencies:
- dependency-name: hashicorp/google
  dependency-version: 8.11.0
  dependency-type: direct:production
  update-type: version-update:semver-minor
  dependency-group: terraform-providers
...

Signed-off-by: dependabot[bot] <support@github.com>"""
PR134_FILES = ["infra/gcp/.terraform.lock.hcl", "infra/gcp/versions.tf"]
PR134_REF = "dependabot/terraform/infra/gcp/terraform-providers-6c8f9a2531"

# Commit message and range as Dependabot wrote them on PR #195 (2026-12-02): a version range,
# so the trailer has no update type (CHB-238). The rest of the manifest is shortened.
PR195_RANGE = """Update uv-build requirement in /backend

Updates the requirements on [uv-build](https://github.com/astral-sh/uv) to permit the latest version.
- [Release notes](https://github.com/astral-sh/uv/releases)
- [Changelog](https://github.com/astral-sh/uv/blob/main/CHANGELOG.md)
- [Commits](https://github.com/astral-sh/uv/compare/0.13.9...0.13.10)

---
updated-dependencies:
- dependency-name: uv-build
  dependency-version: 0.13.10
  dependency-type: direct:development
...

Signed-off-by: dependabot[bot] <support@github.com>"""
PR195_REF = "dependabot/uv/backend/uv-build-gte-0.13.10-and-lt-0.14.0"
PR195_BASE = """[project]
name = "backend"
dependencies = [
    "fastapi>=0.121.0",
]

[build-system]
requires = ["uv_build>=0.13.9,<0.14.0"]
build-backend = "uv_build"

[tool.uv]
exclude-newer = "7 days"
"""
PR195_HEAD = PR195_BASE.replace("uv_build>=0.13.9,<0.14.0", "uv_build>=0.13.10,<0.14.0")

# Commit message as Dependabot wrote it on PR #222 (2026-12-07): a transitive dependency, so
# the trailer has no update type and only the lockfile changes (CHB-245).
PR222_INDIRECT = """Bump minimatch from 11.0.9 to 11.0.10 in /backend-typescript

Bumps [minimatch](https://github.com/isaacs/minimatch) from 11.0.9 to 11.0.10.
- [Release notes](https://github.com/isaacs/minimatch/releases)
- [Changelog](https://github.com/isaacs/minimatch/blob/main/changelog.md)
- [Commits](https://github.com/isaacs/minimatch/compare/v11.0.9...v11.0.10)

---
updated-dependencies:
- dependency-name: minimatch
  dependency-version: 11.0.10
  dependency-type: indirect
...

Signed-off-by: dependabot[bot] <support@github.com>"""
PR222_REF = "dependabot/npm_and_yarn/backend-typescript/minimatch-11.0.10"
PR222_LOCK = "backend-typescript/package-lock.json"


def package_lock(packages):
    """A package-lock.json (lockfile v3) with these `packages` keys and versions, shortened."""
    entries = {"": {"name": "backend-typescript", "version": "0.0.0"}}
    for key, version in packages.items():
        name = key.rpartition("node_modules/")[2]
        tarball = f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{version}.tgz"
        entries[key] = {"version": version, "resolved": tarball, "license": "ISC"}
    return json.dumps({"name": "backend-typescript", "lockfileVersion": 3, "packages": entries})


# A uv.lock as uv 0.13 writes it, shortened: the package name uses dashes, the trailer may not.
UV_LOCK = """version = 1
revision = 5
requires-python = ">=3.15"

[[package]]
name = "pydantic"
version = "2.13.0"
source = {{ registry = "https://pypi.org/simple" }}

[[package]]
name = "pydantic-core"
version = "{version}"
source = {{ registry = "https://pypi.org/simple" }}
sdist = {{ url = "https://files.pythonhosted.org/packages/ab/pydantic_core-{version}.tar.gz" }}
wheels = [
    {{ url = "https://files.pythonhosted.org/packages/cd/pydantic_core-{version}-py3-none-any.whl" }},
]
"""

PR222_BASE = package_lock({"node_modules/glob": "13.0.0", "node_modules/minimatch": "11.0.9"})
PR222_HEAD = package_lock({"node_modules/glob": "13.0.0", "node_modules/minimatch": "11.0.10"})


def dependabot_commit(sha=HEAD, message=SAFE_MINOR):
    """A commit as GitHub records it for Dependabot (PRs #1 to #4, 2026-11-05)."""
    return {
        "sha": sha,
        "author": {"login": "dependabot[bot]", "type": "Bot"},
        "committer": {"login": "web-flow", "type": "User"},
        "commit": {"message": message, "verification": {"verified": True, "reason": "valid"}},
    }


def review(state, login=OWNER, commit_id=HEAD):
    return {"user": {"login": login}, "state": state, "commit_id": commit_id}


def evidence(**overrides):
    values = {
        "changed_files": ["frontend/package-lock.json"],
        "release_age_files": [],
        "pr_author": "dependabot[bot]",
        "pr_head_ref": "dependabot/npm_and_yarn/frontend/jsdom-29.2.0",
        "pr_head_sha": HEAD,
        "pr_commit_count": 1,
        "commits": [dependabot_commit()],
        "reviews": [],
        "owner": OWNER,
        "head_sha": HEAD,
    }
    return Evidence(**(values | overrides))


class SupplyChainFileTest(unittest.TestCase):
    def test_manifests_lockfiles_images_and_pins_in_any_directory(self):
        for path in [
            "backend/pyproject.toml",
            "backend/uv.lock",
            "frontend/package.json",
            "e2e/package-lock.json",
            "new-app/package.json",
            "frontend/.npmrc",
            "Dockerfile",
            "compose.yaml",
            ".nvmrc",
            ".python-version",
            "tools/pnpm-lock.yaml",
            "backend/requirements-dev.txt",
            "backend/uv.toml",
            "pip.conf",
            "pnpm-workspace.yaml",
            ".yarnrc.yml",
            "infra/gcp/.terraform.lock.hcl",
            "infra/gcp/versions.tf",
            "infra/github/.terraform.lock.hcl",
            "infra/github/versions.tf",
            "modules/network/versions.tf",
        ]:
            with self.subTest(path=path):
                self.assertTrue(is_supply_chain_file(path))

    def test_image_and_compose_files_match_in_any_case(self):
        for path in [
            "app.Containerfile",
            "Compose.YAML",
            "backend/Docker-Compose.yml",
            "DOCKERFILE",
            "backend/dockerfile",
            "app.Dockerfile",
            "Dockerfile.dev",
            "Containerfile",
            "Containerfile.dev",
            "backend/containerfile",
        ]:
            with self.subTest(path=path):
                self.assertTrue(is_supply_chain_file(path))

    def test_source_docs_and_harness_files_are_not_supply_chain(self):
        for path in [
            "backend/src/app.py",
            "docs/decisions/ADR-ebe6-unattended-dependency-updates.md",
            ".github/workflows/ci.yml",
            "scripts/check_release_age.py",
            "docs/dockerfile-notes.md",
            "infra/gcp/state.tf",
            "infra/github/ruleset.tf",
            "infra/gcp/versions.tf.bak",
        ]:
            with self.subTest(path=path):
                self.assertFalse(is_supply_chain_file(path))


class ReleaseAgeTest(unittest.TestCase):
    PYPROJECT = (
        '[project]\ndependencies = ["fastapi>=0.120"]\n\n[tool.uv]\nexclude-newer = "7 days"\n'
    )

    def test_a_dependency_floor_bump_keeps_the_settings(self):
        head = self.PYPROJECT.replace("0.120", "0.121")
        self.assertIsNone(release_age_change("backend/pyproject.toml", self.PYPROJECT, head))

    def test_changed_window_or_new_exemption_in_pyproject(self):
        for head in [
            self.PYPROJECT.replace("7 days", "1 day"),
            self.PYPROJECT + "exclude-newer-package = { fastapi = false }\n",
            self.PYPROJECT.replace('exclude-newer = "7 days"\n', ""),
            "not toml [",
        ]:
            with self.subTest(head=head):
                self.assertIsNotNone(
                    release_age_change("backend/pyproject.toml", self.PYPROJECT, head)
                )

    def test_pyproject_added_with_settings_counts_as_a_change(self):
        self.assertIsNotNone(release_age_change("new/pyproject.toml", None, self.PYPROJECT))
        self.assertIsNone(release_age_change("new/pyproject.toml", None, "[project]\n"))

    def test_npmrc_window_and_exemptions(self):
        base = "# comment\nmin-release-age=7\n"
        self.assertIsNone(release_age_change("frontend/.npmrc", base, base + "# more\n"))
        self.assertIsNotNone(release_age_change("frontend/.npmrc", base, "min-release-age=1\n"))
        self.assertIsNotNone(
            release_age_change("frontend/.npmrc", base, base + "min-release-age-exclude[]=vite\n")
        )
        self.assertIsNotNone(release_age_change("frontend/.npmrc", base, None))
        self.assertIsNotNone(release_age_change("new/.npmrc", None, ""))

    def test_uv_toml_compares_top_level_settings(self):
        base = 'exclude-newer = "7 days"\n'
        self.assertIsNone(release_age_change("backend/uv.toml", base, base + "# note\n"))
        self.assertIsNotNone(
            release_age_change("backend/uv.toml", base, 'exclude-newer = "1 day"\n')
        )
        self.assertIsNotNone(release_age_change("uv.toml", None, base))
        self.assertIsNotNone(
            release_age_change("uv.toml", base, base + "[exclude-newer-package]\nvite = false\n")
        )

    def test_unexpected_pyproject_shape_counts_as_a_change(self):
        for head in ["tool = 1\n", "[tool]\nuv = 1\n"]:
            with self.subTest(head=head):
                self.assertIsNotNone(
                    release_age_change("backend/pyproject.toml", self.PYPROJECT, head)
                )

    def test_any_change_to_pnpm_yarn_or_bun_settings_counts(self):
        for path in ["pnpm-workspace.yaml", "tools/.yarnrc.yml", "backend/bunfig.toml"]:
            with self.subTest(path=path):
                self.assertIsNone(release_age_change(path, "a: 1\n", "a: 1\n"))
                self.assertIsNotNone(release_age_change(path, "a: 1\n", "a: 2\n"))
                self.assertIsNotNone(release_age_change(path, None, "a: 1\n"))
                self.assertIsNotNone(release_age_change(path, "a: 1\n", None))

    def test_other_files_never_change_release_age(self):
        self.assertIsNone(release_age_change("frontend/package.json", "{}", '{"a": 1}'))


class DependabotCommitTest(unittest.TestCase):
    def test_dependabot_commit_signed_by_github(self):
        self.assertTrue(is_dependabot_commit(dependabot_commit()))

    def test_rejects_other_authors_committers_and_unverified_signatures(self):
        cases = {
            "person": {"author": {"login": "islomar"}},
            "unknown author": {"author": None},
            "pushed with git": {"committer": {"login": "dependabot[bot]"}},
            "unsigned": {"commit": {"verification": {"verified": False}}},
            "no verification": {"commit": {}},
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertFalse(is_dependabot_commit(dependabot_commit() | change))


class OwnerApprovalTest(unittest.TestCase):
    def test_approval_on_the_head_commit(self):
        self.assertTrue(owner_approved_head([review("APPROVED")], OWNER, HEAD))

    def test_approval_on_an_older_commit_does_not_count(self):
        self.assertFalse(owner_approved_head([review("APPROVED", commit_id=OLD)], OWNER, HEAD))

    def test_later_comment_keeps_the_approval(self):
        reviews = [review("APPROVED"), review("COMMENTED")]
        self.assertTrue(owner_approved_head(reviews, OWNER, HEAD))

    def test_later_change_request_or_dismissal_cancels_it(self):
        for state in ["CHANGES_REQUESTED", "DISMISSED"]:
            with self.subTest(state):
                self.assertFalse(
                    owner_approved_head([review("APPROVED"), review(state)], OWNER, HEAD)
                )

    def test_approvals_by_others_do_not_count(self):
        reviews = [review("APPROVED", login="chb-factory-agent[bot]")]
        self.assertFalse(owner_approved_head(reviews, OWNER, HEAD))


class DecideTest(unittest.TestCase):
    def test_passes_when_no_supply_chain_file_changed(self):
        verdict = decide(evidence(changed_files=["backend/src/app.py"], commits=[], pr_author="x"))
        self.assertTrue(verdict.ok)

    def test_passes_a_dependabot_only_pr(self):
        self.assertTrue(decide(evidence()).ok)

    def test_fails_when_someone_else_pushed_a_commit(self):
        commits = [
            dependabot_commit(OLD),
            dependabot_commit() | {"author": {"login": "chb-factory-agent[bot]"}},
        ]
        verdict = decide(evidence(commits=commits, pr_commit_count=2))
        self.assertFalse(verdict.ok)
        self.assertIn("chb-factory-agent[bot]", verdict.message)

    def test_fails_when_the_pr_author_is_not_dependabot(self):
        self.assertFalse(decide(evidence(pr_author="chb-factory-agent[bot]")).ok)

    def test_owner_approval_on_head_passes_any_pr(self):
        verdict = decide(
            evidence(
                pr_author="chb-factory-agent[bot]",
                commits=[dependabot_commit() | {"author": {"login": "chb-factory-agent[bot]"}}],
                release_age_files=["frontend/.npmrc"],
                reviews=[review("APPROVED")],
            )
        )
        self.assertTrue(verdict.ok)

    def test_release_age_change_needs_the_owner_even_from_dependabot(self):
        verdict = decide(evidence(release_age_files=["backend/pyproject.toml"]))
        self.assertFalse(verdict.ok)
        self.assertIn("backend/pyproject.toml", verdict.message)

    def test_fails_closed_when_the_commit_list_is_incomplete_or_stale(self):
        self.assertFalse(decide(evidence(pr_commit_count=300)).ok)
        self.assertFalse(decide(evidence(pr_head_sha=OLD)).ok)
        self.assertFalse(decide(evidence(commits=[])).ok)


class UpdatedDependenciesTest(unittest.TestCase):
    def test_parses_the_trailer_of_real_dependabot_commits(self):
        self.assertEqual(
            parse_updated_dependencies(PR3_MAJOR),
            [
                {
                    "dependency-name": "jsdom",
                    "dependency-version": "30.1.3",
                    "dependency-type": "direct:development",
                    "update-type": "version-update:semver-major",
                }
            ],
        )
        self.assertEqual(
            parse_updated_dependencies(PR2_REQUIREMENT_UPDATE)[0]["dependency-name"],
            "uvicorn[standard]",
        )

    def test_parses_groups_and_quoted_names(self):
        names = [d["dependency-name"] for d in parse_updated_dependencies(GROUP)]
        self.assertEqual(names, ["vite", "@vitejs/plugin-react"])

    def test_a_message_without_a_valid_trailer_gives_none(self):
        for message in [
            "Bump x",
            "---\nupdated-dependencies:\n...\n",
            "---\nupdated-dependencies:\n- dependency-name: x\n  oops\n...\n",
            "---\nupdated-dependencies:\n- dependency-name: x\n",
        ]:
            with self.subTest(message=message):
                self.assertIsNone(parse_updated_dependencies(message))


class UpdateRisksTest(unittest.TestCase):
    def entry(self, update_type, version="2.3.4", name="lib"):
        entry = {"dependency-name": name, "dependency-version": version}
        if update_type:
            entry["update-type"] = f"version-update:semver-{update_type}"
        return entry

    def test_patch_and_minor_from_one_up_are_safe(self):
        self.assertEqual(
            update_risks([self.entry("patch"), self.entry("minor")], "npm_and_yarn"), []
        )
        self.assertEqual(update_risks(parse_updated_dependencies(GROUP), "npm_and_yarn"), [])

    def test_a_patch_of_a_zero_x_version_is_safe(self):
        self.assertEqual(update_risks([self.entry("patch", "0.54.1")], "uv"), [])

    def test_a_minor_of_a_zero_x_version_is_safe(self):
        # Human decision 2026-11-19 (CHB-206): CI is the gate for 0.x minors.
        self.assertEqual(update_risks([self.entry("minor", "0.55.0")], "uv"), [])

    def test_majors_and_playwright_are_safe(self):
        # Human decision 2026-12-08 (CHB-262): the checks decide. A Playwright update without its
        # image fails `e2e` (scripts/check_playwright_image.py), so it cannot merge.
        cases = {
            "major": [self.entry("major")],
            "zero-x major": [self.entry("major", "1.0.0")],
            "zero-x playwright minor": [self.entry("minor", "0.55.0", name="@playwright/test")],
            "playwright": [self.entry("patch", name="@playwright/test")],
            "playwright major": [self.entry("major", name="@playwright/test")],
            "real major": parse_updated_dependencies(PR3_MAJOR),
        }
        for name, dependencies in cases.items():
            with self.subTest(name):
                self.assertEqual(update_risks(dependencies, "npm_and_yarn"), [])

    def test_unknown_types_need_a_human(self):
        # An unknown type also stands for what the readers refuse: another package that moves,
        # an install script, a file from outside the registry (CHB-245, CHB-238).
        unknown = {**self.entry("minor"), "update-type": "version-update:semver-other"}
        cases = {
            "unknown update type": [unknown],
            "no update type": parse_updated_dependencies(PR2_REQUIREMENT_UPDATE),
            "no dependencies": [],
            "unparsed": None,
        }
        for name, dependencies in cases.items():
            with self.subTest(name):
                self.assertNotEqual(update_risks(dependencies, "npm_and_yarn"), [])

    def test_github_actions_bumps_without_a_type_are_safe(self):
        self.assertEqual(update_risks([self.entry(None)], "github_actions"), [])
        self.assertNotEqual(update_risks([self.entry(None)], "npm_and_yarn"), [])


class DependabotUpdateTypeTest(unittest.TestCase):
    def test_a_dependabot_major_passes_unattended(self):
        verdict = decide(evidence(commits=[dependabot_commit(message=PR3_MAJOR)]))
        self.assertTrue(verdict.ok, verdict.message)

    def test_owner_approval_lets_an_unknown_type_through(self):
        unknown = PR3_MAJOR.replace("semver-major", "semver-other")
        self.assertFalse(decide(evidence(commits=[dependabot_commit(message=unknown)])).ok)
        verdict = decide(
            evidence(commits=[dependabot_commit(message=unknown)], reviews=[review("APPROVED")])
        )
        self.assertTrue(verdict.ok)

    def test_commits_that_disagree_need_the_owner(self):
        commits = [dependabot_commit(OLD), dependabot_commit(message=GROUP)]
        self.assertFalse(decide(evidence(commits=commits, pr_commit_count=2)).ok)

    def test_ecosystem_comes_from_the_dependabot_branch(self):
        actions = dependabot_commit(
            message=SAFE_MINOR.replace("  update-type: version-update:semver-minor\n", "")
        )
        self.assertFalse(decide(evidence(commits=[actions])).ok)
        ref = "dependabot/github_actions/actions/checkout-7.1.0"
        self.assertTrue(decide(evidence(commits=[actions], pr_head_ref=ref)).ok)

    def test_a_dependabot_zero_x_minor_passes(self):
        message = PR2_REQUIREMENT_UPDATE.replace(
            "  dependency-type: direct:production\n",
            "  dependency-type: direct:production\n  update-type: version-update:semver-minor\n",
        )
        ref = "dependabot/uv/backend/uvicorn-0.54.0"
        verdict = decide(evidence(commits=[dependabot_commit(message=message)], pr_head_ref=ref))
        self.assertTrue(verdict.ok, verdict.message)

    def test_no_commits_is_a_risk_not_a_crash(self):
        # Defensive: decide() stops at _dependabot_problems before this when commits is empty.
        self.assertEqual(pr_update_risks(evidence(commits=[])), ["no commits"])


class RangeUpdateTest(unittest.TestCase):
    """CHB-238: Dependabot writes no update type for a version range."""

    def pyproject(self, requirement):
        return PR195_BASE.replace("uv_build>=0.13.9,<0.14.0", requirement)

    def range_type(self, old, new, version):
        manifests = {"backend/pyproject.toml": (self.pyproject(old), self.pyproject(new))}
        return range_update_type("uv-build", version, manifests)

    def decide_195(self, message=PR195_RANGE, base=PR195_BASE, head=PR195_HEAD):
        return decide(
            evidence(
                changed_files=["backend/pyproject.toml"],
                pr_head_ref=PR195_REF,
                commits=[dependabot_commit(message=message)],
                manifests={"backend/pyproject.toml": (base, head)},
            )
        )

    def test_pr_195_passes_unattended(self):
        verdict = self.decide_195()
        self.assertTrue(verdict.ok, verdict.message)

    def test_a_range_update_to_a_new_major_passes_unattended(self):
        verdict = self.decide_195(
            message=PR195_RANGE.replace("dependency-version: 0.13.10", "dependency-version: 1.0.0"),
            head=self.pyproject("uv_build>=1.0.0,<2.0.0"),
        )
        self.assertTrue(verdict.ok, verdict.message)

    def test_an_unreadable_old_or_new_version_needs_the_human(self):
        unreadable = self.pyproject("uv_build~=0.13.9")
        for name, texts in {
            "old": {"base": unreadable},
            "new": {"head": unreadable},
            "old file missing": {"base": None},
            "new file missing": {"head": None},
            "not TOML": {"head": "[project"},
        }.items():
            with self.subTest(name):
                verdict = self.decide_195(**texts)
                self.assertFalse(verdict.ok)
                self.assertIn("uv-build: unknown update type none", verdict.message)

    def test_a_playwright_range_update_passes_unattended(self):
        verdict = self.decide_195(
            message=PR195_RANGE.replace("name: uv-build", "name: playwright"),
            base=self.pyproject("playwright>=0.13.9,<0.14.0"),
            head=self.pyproject("playwright>=0.13.10,<0.14.0"),
        )
        self.assertTrue(verdict.ok, verdict.message)

    def test_minor_and_patch_ranges(self):
        for old, new, version in [
            ("uv_build>=0.13.9,<0.14.0", "uv_build>=0.14.1,<0.15.0", "0.14.1"),
            ("uv_build<0.14.0,>=0.13.9", "uv_build >= 0.13.10, < 0.14", "0.13.10"),
            ("uv_build[x]>=1.2", "uv_build[x]>=1.3.0", "1.3.0"),
        ]:
            with self.subTest(new):
                self.assertEqual(self.range_type(old, new, version), "minor")

    def test_a_trailer_name_with_extras_finds_its_requirement(self):
        # Dependabot writes the extras in the trailer: PR #2, `uvicorn[standard]`.
        texts = [self.pyproject(f"uvicorn[standard]>={v}") for v in ("0.40", "0.54.0")]
        manifests = {"backend/pyproject.toml": (texts[0], texts[1])}
        dependencies = parse_updated_dependencies(PR2_REQUIREMENT_UPDATE)
        self.assertEqual(update_risks(dependencies, "uv", manifests), [])

    def test_a_ceiling_that_moves_to_a_new_major_is_a_major(self):
        self.assertEqual(
            self.range_type("uv_build>=0.13.9,<0.14.0", "uv_build>=0.13.10,<1.0.0", "0.13.10"),
            "major",
        )

    def test_ranges_it_cannot_judge_have_no_type(self):
        old = "uv_build>=0.13.9,<0.14.0"
        for reason, new, version in [
            ("the floor is not the trailer's version", "uv_build>=0.13.10,<0.14.0", "0.13.11"),
            ("the floor goes down", "uv_build>=0.13.8,<0.14.0", "0.13.8"),
            ("nothing changed", old, "0.13.9"),
            ("the ceiling is gone", "uv_build>=0.13.10", "0.13.10"),
            ("the ceiling goes down", "uv_build>=0.13.10,<0.13.12", "0.13.10"),
            ("no floor", "uv_build<0.14.0", "0.13.10"),
            ("a pre-release", "uv_build>=0.13.10rc1,<0.14.0", "0.13.10rc1"),
            ("an exclusion", "uv_build>=0.13.10,<0.14.0,!=0.13.11", "0.13.10"),
            ("a marker", "uv_build>=0.13.10,<0.14.0; python_version<'4'", "0.13.10"),
            ("a URL", "uv_build @ https://example.com/uv_build.whl", "0.13.10"),
            ("listed twice", 'uv_build>=0.13.10,<0.14.0", "uv-build>=0.13.10', "0.13.10"),
        ]:
            with self.subTest(reason):
                self.assertIsNone(self.range_type(old, new, version))

    def test_a_second_manifest_that_changes_or_cannot_be_read_gives_no_type(self):
        good = (PR195_BASE, PR195_HEAD)
        unreadable = (self.pyproject("uv_build~=0.13.9"), self.pyproject("uv_build~=1.0"))
        for other in (good, unreadable):
            manifests = {"a/pyproject.toml": good, "b/pyproject.toml": other}
            self.assertIsNone(range_update_type("uv-build", "0.13.10", manifests))


class IndirectUpdateTest(unittest.TestCase):
    """CHB-245: Dependabot writes no update type for a transitive dependency."""

    def decide_222(self, message=PR222_INDIRECT, lockfiles=None, ref=PR222_REF):
        lockfiles = {PR222_LOCK: (PR222_BASE, PR222_HEAD)} if lockfiles is None else lockfiles
        return decide(
            evidence(
                changed_files=list(lockfiles) or [PR222_LOCK],
                pr_head_ref=ref,
                commits=[dependabot_commit(message=message)],
                lockfiles=lockfiles,
            )
        )

    def test_pr_222_passes_unattended(self):
        verdict = self.decide_222()
        self.assertTrue(verdict.ok, verdict.message)

    def lock(self, versions):
        """A package-lock.json with minimatch at these `packages` keys and versions."""
        return package_lock({"node_modules/glob": "13.0.0"} | versions)

    def npm_type(self, before, after, version="11.0.10", path=PR222_LOCK):
        lockfiles = {path: (self.lock(before), self.lock(after))}
        return lockfile_update_type("minimatch", version, "npm_and_yarn", lockfiles)

    def test_an_indirect_major_passes_unattended(self):
        verdict = self.decide_222(
            lockfiles={
                PR222_LOCK: (
                    self.lock({"node_modules/minimatch": "9.0.5"}),
                    self.lock({"node_modules/minimatch": "11.0.10"}),
                )
            }
        )
        self.assertTrue(verdict.ok, verdict.message)

    def edited(self, text, key, **fields):
        """`text` with these fields set on one `packages` entry (None removes the field)."""
        document = json.loads(text)
        for field_name, value in fields.items():
            if value is None:
                document["packages"][key].pop(field_name)
            else:
                document["packages"][key][field_name] = value
        return json.dumps(document)

    def test_updates_it_cannot_judge_need_the_human(self):
        old = self.lock({"node_modules/minimatch": "11.0.9"})
        new = self.lock({"node_modules/minimatch": "11.0.10"})
        copy = "node_modules/minimatch"
        v2 = json.loads(new) | {"lockfileVersion": 2}
        # Each case: the trailer's version, the head lockfile.
        cases = {
            "a copy added, none removed": (
                "11.0.10",
                self.lock({copy: "11.0.9", "node_modules/x/node_modules/minimatch": "11.0.10"}),
            ),
            "another version enters": ("11.0.10", self.lock({copy: "11.0.11"})),
            "a pre-release": ("11.0.10-rc.1", self.lock({copy: "11.0.10-rc.1"})),
            "nothing changed": ("11.0.10", old),
            # `npm install minimatch@npm:other`: the key says minimatch, the code is other.
            "an alias": ("11.0.10", self.edited(new, copy, name="other")),
            "a lockfile v2": ("11.0.10", json.dumps(v2)),
            "a git source": ("11.0.10", self.edited(new, copy, resolved="git+ssh://git@x/m.git")),
            "another registry": (
                "11.0.10",
                self.edited(new, copy, resolved="https://registry.example.com/m-11.0.10.tgz"),
            ),
            "no source": ("11.0.10", self.edited(new, copy, resolved=None)),
            "another package's tarball": (
                "11.0.10",
                self.edited(new, copy, resolved="https://registry.npmjs.org/evil/-/evil-1.0.0.tgz"),
            ),
            "another version's tarball": (
                "11.0.10",
                self.edited(
                    new, copy, resolved="https://registry.npmjs.org/minimatch/-/minimatch-11.0.9.tgz"
                ),
            ),
            "an install script": ("11.0.10", self.edited(new, copy, hasInstallScript=True)),
        }
        for reason, (version, head) in cases.items():
            with self.subTest(reason):
                lockfiles = {PR222_LOCK: (old, head)}
                self.assertIsNone(
                    lockfile_update_type("minimatch", version, "npm_and_yarn", lockfiles)
                )
        downgrade = {PR222_LOCK: (self.lock({copy: "11.0.11"}), new)}
        self.assertIsNone(lockfile_update_type("minimatch", "11.0.10", "npm_and_yarn", downgrade))

    def test_no_changed_lockfile_names_the_dependency_needs_the_human(self):
        verdict = self.decide_222(lockfiles={PR222_LOCK: (PR222_BASE, PR222_BASE)})
        self.assertFalse(verdict.ok)
        self.assertIn("minimatch: unknown update type none", verdict.message)
        self.assertFalse(self.decide_222(lockfiles={}).ok)

    def test_unreadable_or_missing_lockfiles_need_the_human(self):
        for reason, texts in {
            "not JSON": (PR222_BASE, "{"),
            "lockfile v1": (PR222_BASE, json.dumps({"lockfileVersion": 1, "dependencies": {}})),
            "added in this PR": (None, PR222_HEAD),
            "deleted in this PR": (PR222_BASE, None),
        }.items():
            with self.subTest(reason):
                self.assertFalse(self.decide_222(lockfiles={PR222_LOCK: texts}).ok)

    def test_nested_copies_count_one_by_one(self):
        nested = "node_modules/glob/node_modules/minimatch"
        both_old = {"node_modules/minimatch": "11.0.9", nested: "11.0.9"}
        self.assertEqual(self.npm_type(both_old, {**both_old, nested: "11.0.10"}), "minor")
        self.assertEqual(
            self.npm_type({nested: "9.0.5"}, {nested: "11.0.10"}), "major"
        )

    def test_a_scoped_package_with_the_same_last_name_is_another_package(self):
        # `@x/minimatch` is not `minimatch`: it leaving the lockfile is a change of the rest.
        self.assertIsNone(self.npm_type({"node_modules/@x/minimatch": "1.0.0"}, {}))

    def test_a_copy_whose_own_dependencies_change_passes(self):
        # A new dependency of the copy that enters the lockfile fails the rest comparison
        # (test_any_other_change_in_the_lockfile_needs_the_human); a changed range alone passes.
        old = self.lock({"node_modules/minimatch": "11.0.9"})
        new = self.edited(
            self.lock({"node_modules/minimatch": "11.0.10"}),
            "node_modules/minimatch",
            dependencies={"brace-expansion": "^5.0.1"},
        )
        lockfiles = {PR222_LOCK: (old, new)}
        self.assertEqual(
            lockfile_update_type("minimatch", "11.0.10", "npm_and_yarn", lockfiles), "minor"
        )

    def test_a_lockfile_of_another_ecosystem_never_answers(self):
        verdict = self.decide_222(ref="dependabot/uv/backend-typescript/minimatch-11.0.10")
        self.assertFalse(verdict.ok)

    def test_any_other_change_in_the_lockfile_needs_the_human(self):
        old = {"node_modules/minimatch": "11.0.9"}
        new = {"node_modules/minimatch": "11.0.10"}
        cases = {
            "another package moves": {"node_modules/glob": "13.0.1"},
            "a package enters": {"node_modules/evil": "1.0.0"},
        }
        for reason, extra in cases.items():
            with self.subTest(reason):
                self.assertIsNone(self.npm_type(old, new | extra))
        document = json.loads(self.lock(new))
        document["packages"]["node_modules/glob"]["resolved"] = "https://example.com/glob.tgz"
        lockfiles = {PR222_LOCK: (self.lock(old), json.dumps(document))}
        self.assertIsNone(lockfile_update_type("minimatch", "11.0.10", "npm_and_yarn", lockfiles))

    def test_unreadable_uv_locks_give_no_type(self):
        base = UV_LOCK.format(version="2.4.1")
        no_version = UV_LOCK.format(version="2.4.2").replace('version = "2.4.2"\n', "")
        two_copies = UV_LOCK.format(version="2.4.2") + UV_LOCK.format(version="2.4.2").split(
            "\n\n", 1
        )[1]
        for reason, head in {
            "not TOML": "[[package",
            "a package without a version": no_version,
            "a package without a name": base.replace('name = "pydantic"\n', ""),
            "a second copy of every package enters": two_copies,
            "another package moves": UV_LOCK.format(version="2.4.2").replace(
                'version = "2.13.0"', 'version = "2.13.1"'
            ),
            "a wheel from another host": UV_LOCK.format(version="2.4.2").replace(
                "https://files.pythonhosted.org/packages/cd/", "https://example.com/"
            ),
            "an sdist from another host": UV_LOCK.format(version="2.4.2").replace(
                "https://files.pythonhosted.org/packages/ab/", "https://example.com/"
            ),
            "a git source": UV_LOCK.format(version="2.4.2").replace(
                'name = "pydantic-core"\nversion = "2.4.2"\nsource = { registry = "https://pypi.org/simple" }',
                'name = "pydantic-core"\nversion = "2.4.2"\nsource = { git = "https://example.com/x.git" }',
            ),
        }.items():
            with self.subTest(reason):
                self.assertIsNone(
                    lockfile_update_type("pydantic-core", "2.4.2", "uv", {"uv.lock": (base, head)})
                )

    def test_two_lockfiles_that_change_it_give_no_type(self):
        pair = (PR222_BASE, PR222_HEAD)
        lockfiles = {PR222_LOCK: pair, "frontend/package-lock.json": pair}
        self.assertIsNone(
            lockfile_update_type("minimatch", "11.0.10", "npm_and_yarn", lockfiles)
        )

    def test_a_direct_entry_without_a_type_still_needs_the_human(self):
        # Only `indirect` entries read the lockfile; a direct one keeps the CHB-238 range rule.
        message = PR222_INDIRECT.replace("dependency-type: indirect", "dependency-type: direct:production")
        self.assertFalse(self.decide_222(message=message).ok)

    def test_a_uv_lock_patch_passes(self):
        base = UV_LOCK.format(version="2.4.1")
        head = UV_LOCK.format(version="2.4.2")
        message = PR222_INDIRECT.replace("minimatch", "Pydantic_Core").replace("11.0.10", "2.4.2")
        verdict = self.decide_222(
            message=message,
            lockfiles={"backend/uv.lock": (base, head)},
            ref="dependabot/uv/backend/pydantic-core-2.4.2",
        )
        self.assertTrue(verdict.ok, verdict.message)
        major = UV_LOCK.format(version="3.0.0")
        self.assertEqual(
            lockfile_update_type("pydantic-core", "3.0.0", "uv", {"uv.lock": (base, major)}),
            "major",
        )


class TerraformTest(unittest.TestCase):
    """CHB-207: Terraform provider pins pass through the supply-chain check, not CODEOWNERS."""

    def test_pr_134_passes_unattended(self):
        verdict = decide(
            evidence(
                changed_files=PR134_FILES,
                pr_head_ref=PR134_REF,
                commits=[dependabot_commit(message=PR134_TERRAFORM)],
            )
        )
        self.assertTrue(verdict.ok, verdict.message)
        self.assertIn("infra/gcp/versions.tf", verdict.message)

    def test_a_terraform_provider_major_passes_unattended(self):
        # CHB-262: the merge only changes the pins; Google Cloud changes after the human approves
        # the "Infra apply" run (ADR-48ca).
        message = PR134_TERRAFORM.replace("semver-minor", "semver-major")
        verdict = decide(
            evidence(
                changed_files=PR134_FILES,
                pr_head_ref=PR134_REF,
                commits=[dependabot_commit(message=message)],
            )
        )
        self.assertTrue(verdict.ok, verdict.message)

    def test_an_agent_edit_of_a_terraform_pin_needs_the_owner_on_the_head_commit(self):
        agent = "chb-factory-agent[bot]"
        for path in PR134_FILES:
            values = {
                "changed_files": [path],
                "pr_author": agent,
                "pr_head_ref": "CHB-999-provider-pin",
                "commits": [dependabot_commit() | {"author": {"login": agent}}],
            }
            with self.subTest(path=path):
                self.assertFalse(decide(evidence(**values)).ok)
                stale = [review("APPROVED", commit_id=OLD)]
                self.assertFalse(decide(evidence(**values, reviews=stale)).ok)
                self.assertTrue(decide(evidence(**values, reviews=[review("APPROVED")])).ok)


class MainTest(unittest.TestCase):
    ARGS = ("--repo", "o/r", "--pr", "7", "--base", OLD, "--head", HEAD, "--owner", OWNER)

    def run_main(self, gather_result=None, error=None, token="t", later=()):  # noqa: S107
        results = [gather_result, *later]

        def fake_gather(args, token):
            if error:
                raise error
            return results.pop(0) if len(results) > 1 else results[0]

        env = {"GH_TOKEN": token} if token else {}
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(check_supply_chain, "gather", fake_gather),
            contextlib.redirect_stdout(out),
        ):
            code = main(list(self.ARGS))
        return code, out.getvalue()

    def test_pass_exits_zero(self):
        self.assertEqual(self.run_main(evidence())[0], 0)

    def test_a_dismissal_during_the_run_fails_it(self):
        # CHB-184: a re-run that read an approval must not finish green after a dismissal.
        approved = evidence(pr_author="someone", reviews=[review("APPROVED")])
        dismissed = evidence(pr_author="someone", reviews=[review("APPROVED"), review("DISMISSED")])
        self.assertEqual(self.run_main(approved)[0], 0)
        code, out = self.run_main(approved, later=[dismissed])
        self.assertEqual(code, 1)
        self.assertIn("::error::supply-chain:", out)

    def test_failing_verdict_exits_one_with_an_error_annotation(self):
        code, out = self.run_main(evidence(pr_author="someone"))
        self.assertEqual(code, 1)
        self.assertIn("::error::supply-chain:", out)

    def test_missing_token_exits_two(self):
        code, out = self.run_main(evidence(), token=None)
        self.assertEqual(code, 2)
        self.assertIn("GH_TOKEN", out)

    def test_git_and_api_errors_exit_two(self):
        for error in [
            check_supply_chain.CheckError("git diff failed"),
            OSError("network down"),
            KeyError("head"),
            ValueError("bad JSON"),
        ]:
            with self.subTest(error=repr(error)):
                code, out = self.run_main(error=error)
                self.assertEqual(code, 2)
                self.assertIn("could not run", out)


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: S603,S607


def rev(repo, ref):
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "rev-parse", ref],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class GitRepoTest(unittest.TestCase):
    """A real repository: base commit on main, head commit on a branch."""

    def setUp(self):
        # Ignore the developer's git config (global hooks would run on every test commit)
        # and the GIT_DIR of a worktree hook (git would write to the outer repository).
        isolate_from_outer_repo(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / "backend").mkdir()
        (self.repo / "backend/pyproject.toml").write_text('[tool.uv]\nexclude-newer = "7 days"\n')
        (self.repo / "README.md").write_text("x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        self.base = rev(self.repo, "HEAD")
        git(self.repo, "checkout", "-q", "-b", "pr")

    def commit_head(self, files):
        for path, text in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "head")
        return rev(self.repo, "HEAD")

    def test_non_ascii_and_quoted_paths_are_listed_unquoted(self):
        head = self.commit_head({"dép/package.json": "{}", 'we"ird/Dockerfile': "FROM x\n"})
        with contextlib.chdir(self.repo):
            files = changed_files(self.base, head)
        self.assertEqual(sorted(files), ["dép/package.json", 'we"ird/Dockerfile'])
        self.assertTrue(all(is_supply_chain_file(f) for f in files))

    def gather_dependabot_pr(self, head, ref="dependabot/uv/backend/fastapi-0.121.0"):
        """gather() for a Dependabot PR with one safe commit at head."""
        responses = {
            "/repos/o/r/pulls/7": {
                "user": {"login": "dependabot[bot]"},
                "head": {"sha": head, "ref": ref},
                "commits": 1,
            },
            "/repos/o/r/pulls/7/commits?per_page=100": [dependabot_commit(head)],
            "/repos/o/r/pulls/7/reviews?per_page=100": [],
        }
        args = argparse.Namespace(repo="o/r", pr=7, base=self.base, head=head, owner=OWNER)
        with (
            contextlib.chdir(self.repo),
            contextlib.redirect_stdout(io.StringIO()),
            mock.patch.object(
                check_supply_chain, "github_get", lambda path, token: responses[path]
            ),
        ):
            return gather(args, token="t")  # noqa: S106

    def test_gather_reads_git_and_the_api(self):
        head = self.commit_head(
            {
                "dép/package.json": "{}",
                "backend/pyproject.toml": '[tool.uv]\nexclude-newer = "1 day"\n',
            }
        )
        found = self.gather_dependabot_pr(head)
        self.assertEqual(
            sorted(found.changed_files), ["backend/pyproject.toml", "dép/package.json"]
        )
        self.assertEqual(found.release_age_files, ["backend/pyproject.toml"])
        self.assertEqual(found.pr_author, "dependabot[bot]")
        self.assertEqual(found.pr_head_ref, "dependabot/uv/backend/fastapi-0.121.0")
        verdict = decide(found)
        self.assertFalse(verdict.ok)
        self.assertIn("Release-age settings changed", verdict.message)

    def test_gather_reads_the_pyproject_before_and_after(self):
        # CHB-238: the update type of a version range comes from both texts.
        (self.repo / "backend/pyproject.toml").write_text(PR195_BASE)
        git(self.repo, "commit", "-q", "-am", "range")
        self.base = rev(self.repo, "HEAD")
        head = self.commit_head({"backend/pyproject.toml": PR195_HEAD})
        found = self.gather_dependabot_pr(head, PR195_REF)
        self.assertEqual(found.manifests, {"backend/pyproject.toml": (PR195_BASE, PR195_HEAD)})

    def test_gather_reads_the_lockfile_before_and_after(self):
        # CHB-245: the update type of a transitive dependency comes from both texts.
        (self.repo / "backend-typescript").mkdir()
        (self.repo / PR222_LOCK).write_text(PR222_BASE)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "lock")
        self.base = rev(self.repo, "HEAD")
        head = self.commit_head({PR222_LOCK: PR222_HEAD, "README.md": "y\n"})
        found = self.gather_dependabot_pr(head, PR222_REF)
        self.assertEqual(found.lockfiles, {PR222_LOCK: (PR222_BASE, PR222_HEAD)})

    def test_gather_reads_a_lockfile_that_is_not_utf8_as_missing(self):
        # CHB-245 review: like CHB-161, a lockfile that is not UTF-8 must not crash the run.
        (self.repo / "frontend").mkdir()
        (self.repo / "frontend/package-lock.json").write_bytes(b'{"x": "\xff\xfe"}')
        head = self.commit_head({})
        found = self.gather_dependabot_pr(head)
        self.assertEqual(found.lockfiles, {"frontend/package-lock.json": (None, None)})

    def test_gather_skips_the_content_of_binary_files(self):
        # CHB-161: a PNG in a PR made the check crash with a UnicodeDecodeError.
        (self.repo / "docs").mkdir()
        (self.repo / "docs/avatar.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff\xfe")
        head = self.commit_head({})
        found = self.gather_dependabot_pr(head)
        self.assertEqual(found.changed_files, ["docs/avatar.png"])
        self.assertEqual(found.release_age_files, [])

    def test_a_dependabot_pr_that_touches_pnpm_yarn_or_bun_settings_needs_the_owner(self):
        for path in ["pnpm-workspace.yaml", "e2e/.yarnrc.yml", "bunfig.toml"]:
            with self.subTest(path=path):
                git(self.repo, "checkout", "-q", "-B", "pr", self.base)
                head = self.commit_head({path: f"# {path}\n"})
                found = self.gather_dependabot_pr(head, "dependabot/npm_and_yarn/vite-8.4.0")
                self.assertEqual(found.release_age_files, [path])
                verdict = decide(found)
                self.assertFalse(verdict.ok)
                self.assertIn(f"Release-age settings changed in {path}", verdict.message)


class FakeResponse(io.BytesIO):
    def __init__(self, body, link=""):
        super().__init__(json.dumps(body).encode())
        self.headers = {"Link": link} if link else {}


class GithubGetTest(unittest.TestCase):
    def test_follows_next_links_across_pages(self):
        pages = {
            "https://api.github.com/x?per_page=1": FakeResponse(
                [1],
                '<https://api.github.com/x?page=2>; rel="next", '
                '<https://api.github.com/x?page=3>; rel="last"',
            ),
            "https://api.github.com/x?page=2": FakeResponse(
                [2], '<https://api.github.com/x?page=3>; rel="next"'
            ),
            "https://api.github.com/x?page=3": FakeResponse([3]),
        }
        opened = []

        def urlopen(request, timeout):
            opened.append(request.full_url)
            return pages[request.full_url]

        with mock.patch("urllib.request.urlopen", urlopen):
            self.assertEqual(github_get("/x?per_page=1", "t"), [1, 2, 3])
        self.assertEqual(len(opened), 3)

    def test_returns_an_object_as_is(self):
        with mock.patch("urllib.request.urlopen", lambda request, timeout: FakeResponse({"a": 1})):
            self.assertEqual(github_get("/y", "t"), {"a": 1})


class WorkflowOwnerTest(unittest.TestCase):
    """CHB-218: the approving human is a fixed login, not the repository owner (an organization after CHB-204)."""

    def test_the_workflow_passes_the_human_login(self):
        workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/supply-chain.yml").read_text()

        self.assertNotIn("${{ github.repository_owner }}", workflow)
        self.assertIn(f"OWNER: {OWNER}\n", workflow)
        self.assertIn('--owner "$OWNER"', workflow)


if __name__ == "__main__":
    unittest.main()
