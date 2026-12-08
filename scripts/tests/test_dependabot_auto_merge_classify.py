"""The `Classify the update` step of dependabot-auto-merge.yml holds only what update_risks holds (CHB-262).

The test runs the step's own jq program on fetch-metadata's `updated-dependencies-json` shape.
Human decision 2026-12-08: majors and Playwright updates merge when the required checks pass.
"""

import json
import re
import subprocess
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "dependabot-auto-merge.yml"


def classify_program() -> str:
    text = WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"reasons=\$\(jq -r '(.*?)' <<<\"\$DEPENDENCIES\"\)", text, re.DOTALL)
    if not match:
        raise AssertionError(f"no jq program in {WORKFLOW.name}")
    return match.group(1)


def reasons(dependencies: list[dict]) -> list[str]:
    result = subprocess.run(
        ["jq", "-r", classify_program()],
        input=json.dumps(dependencies),
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def entry(update_type: str | None, name: str = "jsdom", ecosystem: str = "npm_and_yarn") -> dict:
    return {
        "dependencyName": name,
        "updateType": update_type,
        "packageEcosystem": ecosystem,
        "prevVersion": "29.1.1",
        "newVersion": "30.1.3",
    }


class ClassifyTest(unittest.TestCase):
    def test_majors_minors_patches_and_playwright_are_safe(self):
        for name, dependency in {
            "major": entry("version-update:semver-major"),
            "minor": entry("version-update:semver-minor"),
            "patch": entry("version-update:semver-patch"),
            "playwright patch": entry("version-update:semver-patch", "@playwright/test"),
            "playwright major": entry("version-update:semver-major", "@playwright/test"),
            "actions bump": entry(None, "actions/checkout", "github_actions"),
        }.items():
            with self.subTest(name):
                self.assertEqual(reasons([dependency]), [])

    def test_an_unknown_or_missing_type_needs_a_human(self):
        for name, dependencies in {
            "unknown": [entry("version-update:semver-other")],
            "missing outside actions": [entry(None)],
            "no metadata": [],
        }.items():
            with self.subTest(name):
                self.assertNotEqual(reasons(dependencies), [])
