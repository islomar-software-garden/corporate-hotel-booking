"""Dependabot groups of `.github/dependabot.yml` (CHB-270).

The OpenTelemetry packages of `/backend` release together: one update can break the code across
all of them, so they must arrive as one pull request (#272, #273 and #279 could not pass alone).
Read as text: `python3 -I` has no YAML parser.
"""

import fnmatch
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def backend_block() -> str:
    text = (ROOT / ".github/dependabot.yml").read_text()
    blocks = re.split(r"\n  - package-ecosystem: ", text)
    [block] = [b for b in blocks if "\n    directory: /backend\n" in b]
    return block


def groups(block: str) -> list[tuple[str, list[str], list[str]]]:
    """(name, patterns, update-types) of each group, in file order."""
    found = []
    for match in re.finditer(
        r"^      ([\w-]+):\n        patterns: \[([^\]]*)\]\n        update-types: \[([^\]]*)\]",
        block,
        re.M,
    ):
        name, patterns, types = match.groups()
        found.append((name, [p.strip().strip('"') for p in patterns.split(",")], [t.strip() for t in types.split(",")]))
    return found


def otel_dependencies() -> list[str]:
    project = tomllib.loads((ROOT / "backend/pyproject.toml").read_text())["project"]
    names = [re.split(r"[<>=!~\[ ;]", dep, maxsplit=1)[0] for dep in project["dependencies"]]
    return [n for n in names if n.startswith("opentelemetry-")]


class BackendOpenTelemetryGroupTest(unittest.TestCase):
    def test_the_backend_has_opentelemetry_dependencies(self):
        self.assertGreaterEqual(len(otel_dependencies()), 2)

    def test_every_backend_group_is_parsed(self):
        # A group in another layout would be skipped and could hide an earlier match.
        block = backend_block()
        section = block.split("\n    groups:\n", 1)[1]
        headers = re.findall(r"^      ([\w-]+):$", section.split("\n    ignore:", 1)[0], re.M)
        self.assertEqual(headers, [name for name, _, _ in groups(block)])

    def test_every_opentelemetry_dependency_joins_the_first_matching_group_for_each_update_type(self):
        found = groups(backend_block())
        for update_type, group in [("minor", "opentelemetry"), ("patch", "opentelemetry"), ("major", "opentelemetry-major")]:
            for dependency in otel_dependencies():
                with self.subTest(dependency=dependency, update_type=update_type):
                    first = next(
                        (name for name, patterns, types in found
                         if update_type in types and any(fnmatch.fnmatch(dependency, p) for p in patterns)),
                        None,
                    )
                    self.assertEqual(first, group)


if __name__ == "__main__":
    unittest.main()
