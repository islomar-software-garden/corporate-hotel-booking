"""The skills this repository turns off (CHB-156, the human's decision of 2026-12-08).

Each one adds its description to every session, overlaps another skill, or clashes with a rule here.
Plugins are turned off with `enabledPlugins` (`false`); personal skills with `skillOverrides` (`"off"`),
which does not reach plugin skills (https://code.claude.com/docs/en/settings-reference).
"""

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PLUGINS_OFF = {
    "story-mapping@story-mapping",  # 16 skills, 45% of the skill text; no product mapping in this repository
    "open-code-review@open-code-review",  # a second code review next to the reviewer bot
    "code-review@anthropic-plugin-directory",  # a third code review
}
SKILLS_OFF = {
    "anatomy",  # isometric figures; no use here
    "commit-and-push",  # commits on main; here commits go through factory/bin/as-agent on a branch with a PR
    "security-audit",  # repeats claude-security and /security-review
}


class SkillSettingsTest(unittest.TestCase):
    def setUp(self):
        self.settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))

    def test_the_plugins_are_off(self):
        plugins = self.settings.get("enabledPlugins", {})
        for key in sorted(PLUGINS_OFF):
            with self.subTest(plugin=key):
                self.assertIs(plugins.get(key), False)

    def test_the_personal_skills_are_off(self):
        overrides = self.settings.get("skillOverrides", {})
        for key in sorted(SKILLS_OFF):
            with self.subTest(skill=key):
                self.assertEqual(overrides.get(key), "off")

    def test_no_plugin_is_turned_on_here(self):
        # Turning a plugin on in a committed file installs nothing but changes every clone's tools.
        self.assertNotIn(True, self.settings.get("enabledPlugins", {}).values())


if __name__ == "__main__":
    unittest.main()
