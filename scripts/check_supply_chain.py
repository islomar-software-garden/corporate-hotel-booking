#!/usr/bin/env python3
"""Fail when a PR changes supply-chain files without Dependabot or the human behind it.

Supply-chain files (manifests, lockfiles, resolver settings, images, runtime pins) have
no code owner, so Dependabot PRs can merge unattended. This check takes the code owner's
place for them (ADR-ebe6). A PR passes when:

- it changes no supply-chain file; or
- the human's latest review is an approval of the current head commit; or
- the PR author is `dependabot[bot]`, every commit is Dependabot's (author
  `dependabot[bot]`, committer `web-flow`, a signature GitHub verified: GitHub records
  Dependabot commits this way), and the update is safe: patch or minor, read from the
  commits' `updated-dependencies` trailer (see update_risks). For a version range the
  trailer has no update type: range_update_type compares the range in `pyproject.toml`
  before and after (CHB-238). For a transitive (`indirect`) dependency it has none either:
  lockfile_update_type compares its versions in `package-lock.json` or `uv.lock` before
  and after (CHB-245). A release-age
  change (`min-release-age*` in `.npmrc`, `exclude-newer*` in `uv.toml` or
  `pyproject.toml`, any change to `pnpm-workspace.yaml`, `.yarnrc.yml` or
  `bunfig.toml`) rules this path out. The `dependabot-branches` ruleset lets only
  Dependabot push to `dependabot/**` branches.

Changed files come from `git diff --no-renames --name-only -z BASE...HEAD`. Commits and
reviews come from the GitHub API. PR title, body and labels are never read.

Usage: check_supply_chain.py --repo OWNER/NAME --pr N --base SHA --head SHA --owner LOGIN
Environment: GH_TOKEN, a token that can read the pull request.
Exit codes: 0 pass, 1 fail, 2 configuration, git or API error.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath

API = "https://api.github.com"
DEPENDABOT = "dependabot[bot]"
# GitHub commits Dependabot's changes and signs them with its web-flow key.
GITHUB_COMMITTER = "web-flow"

SUPPLY_CHAIN_NAMES = (
    # Python: manifests, lockfiles and resolver settings (uv.toml overrides [tool.uv]).
    "pyproject.toml",
    "uv.lock",
    "uv.toml",
    "requirements*.txt",
    "constraints*.txt",
    "Pipfile",
    "Pipfile.lock",
    "poetry.lock",
    "pip.conf",
    "pip.ini",
    # JavaScript: manifests, lockfiles and resolver settings.
    "package.json",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    ".pnpmfile.cjs",
    "bun.lock",
    "bun.lockb",
    "bunfig.toml",
    ".npmrc",
    ".yarnrc",
    ".yarnrc.yml",
    # Runtime pins.
    ".nvmrc",
    ".node-version",
    ".python-version",
    # Terraform: provider lockfile and version constraints (CHB-207). `versions.tf` holds
    # only `required_version` and `required_providers`; the backend and the provider
    # block live in code-owned files (scripts/tests/test_codeowners.py checks it).
    ".terraform.lock.hcl",
    "versions.tf",
)

# Image build and compose files, matched in any case: Docker and Podman accept any name
# with -f, and macOS and Windows file systems ignore case. `containerfile*` is wider than
# the Dockerfile patterns on purpose: Podman variants have no fixed suffix convention.
ANY_CASE_NAMES = (
    "dockerfile",
    "dockerfile.*",
    "*.dockerfile",
    "containerfile*",
    "*.containerfile",
    "compose.yaml",
    "compose.yml",
    "docker-compose.yaml",
    "docker-compose.yml",
)


# Files that can hold a release-age setting the script does not parse: pnpm
# `minimumReleaseAge*`, Yarn `npmMinimalAgeGate`/`npmPreapprovedPackages`, Bun
# `install.minimumReleaseAge*`. Any change to them counts as a release-age change.
OPAQUE_RELEASE_AGE_NAMES = ("pnpm-workspace.yaml", ".yarnrc.yml", "bunfig.toml")


class CheckError(Exception):
    pass


class SettingsError(Exception):
    pass


def is_supply_chain_file(path: str) -> bool:
    name = PurePosixPath(path).name
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in SUPPLY_CHAIN_NAMES) or any(
        fnmatch.fnmatchcase(name.lower(), pattern) for pattern in ANY_CASE_NAMES
    )


# Release-age settings


def _npmrc_settings(text: str) -> list[tuple[str, str]]:
    settings = []
    for raw in text.splitlines():
        line = raw.strip()
        if "=" in line and not line.startswith(("#", ";")):
            key, value = (part.strip() for part in line.split("=", 1))
            if key.startswith("min-release-age"):
                settings.append((key, value))
    return sorted(settings)


def _exclude_newer(table: object) -> dict[str, object]:
    if not isinstance(table, dict):
        raise SettingsError("expected a TOML table")
    return {key: value for key, value in table.items() if key.startswith("exclude-newer")}


def _uv_settings(name: str, text: str | None) -> dict[str, object]:
    """exclude-newer* keys: top level in uv.toml, under [tool.uv] in pyproject.toml."""
    if text is None:
        return {}
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise SettingsError(f"not valid TOML: {error}") from error
    if name == "uv.toml":
        return _exclude_newer(document)
    tool = document.get("tool", {})
    if not isinstance(tool, dict):
        raise SettingsError("`tool` is not a table")
    return _exclude_newer(tool.get("uv", {}))


RELEASE_AGE_NAMES = (".npmrc", "pyproject.toml", "uv.toml", *OPAQUE_RELEASE_AGE_NAMES)


def has_release_age_settings(path: str) -> bool:
    """True for the files release_age_change() reads. gather() reads no other content (CHB-161)."""
    return PurePosixPath(path).name in RELEASE_AGE_NAMES


def release_age_change(path: str, base_text: str | None, head_text: str | None) -> str | None:
    """Why the release-age settings of a file differ between base and head, or None.

    None as text means the file does not exist on that side. A file that does not parse,
    or has an unexpected shape, counts as a change: the check fails closed. pnpm, Yarn
    and Bun settings are not parsed: any change to those files counts.
    """
    name = PurePosixPath(path).name
    if name == ".npmrc":
        if base_text is None or head_text is None:
            return "file added or deleted"
        if _npmrc_settings(base_text) != _npmrc_settings(head_text):
            return "min-release-age settings differ"
        return None
    if name in ("pyproject.toml", "uv.toml"):
        try:
            base = _uv_settings(name, base_text)
            head = _uv_settings(name, head_text)
        except SettingsError as error:
            return f"cannot read the settings ({error})"
        return "exclude-newer settings differ" if base != head else None
    if name in OPAQUE_RELEASE_AGE_NAMES:
        return "file changed (not parsed: any change counts)" if base_text != head_text else None
    return None


# Commits and reviews


def _login(user: dict | None) -> str | None:
    return user.get("login") if user else None


def is_dependabot_commit(commit: dict) -> bool:
    verification = commit.get("commit", {}).get("verification") or {}
    return (
        _login(commit.get("author")) == DEPENDABOT
        and _login(commit.get("committer")) == GITHUB_COMMITTER
        and verification.get("verified") is True
    )


def owner_approved_head(reviews: list[dict], owner: str, head_sha: str) -> bool:
    """The human's latest deciding review approves the head commit.

    Comments do not change a decision. A dismissal or a change request cancels it.
    """
    decisions = [
        r
        for r in reviews
        if _login(r.get("user")) == owner
        and r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
    ]
    if not decisions:
        return False
    latest = decisions[-1]
    return latest["state"] == "APPROVED" and latest.get("commit_id") == head_sha


# Update type, from the `updated-dependencies` trailer Dependabot writes in its commits


def parse_updated_dependencies(message: str) -> list[dict[str, str]] | None:
    """The entries of the YAML trailer between `---` and `...`, or None if it is malformed.

    Dependabot writes a fixed subset of YAML: `- key: value` starts an entry, `  key: value`
    continues it. Anything else is rejected rather than guessed.
    """
    lines = message.splitlines()
    try:
        start = lines.index("updated-dependencies:")
    except ValueError:
        return None
    if start == 0 or lines[start - 1] != "---":
        return None
    entries: list[dict[str, str]] = []
    for line in lines[start + 1 :]:
        if line == "...":
            ok = entries and all("dependency-name" in e for e in entries)
            return entries if ok else None
        if line.startswith("- "):
            entries.append({})
            body = line[2:]
        elif line.startswith("  ") and entries:
            body = line[2:]
        else:
            return None
        key, sep, value = body.partition(": ")
        if not sep or not key or key.startswith(" "):
            return None
        entries[-1][key] = value.strip().strip("\"'")
    return None


# Update type of a version range (CHB-238). Dependabot writes no `update-type` for a range
# such as `uv_build>=0.13.9,<0.14.0`, so it comes from the range before and after.

# Path of a changed `pyproject.toml`: its text at the fork point and at the head.
Manifests = dict[str, tuple[str | None, str | None]]
Version = tuple[int, ...]

REQUIREMENT = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?(.*)", re.DOTALL)
RANGE_CLAUSE = re.compile(r"\s*(>=|<)\s*([0-9.]+)\s*")


def _normalized(name: str) -> str:
    """PEP 503, without extras: the trailer says `uv-build`, the manifest `uv_build`."""
    return re.sub(r"[-_.]+", "-", name.partition("[")[0].strip()).lower()


def _version(text: str) -> Version:
    """`0.14` as (0, 14, 0). Raises SettingsError for anything but one to three numbers."""
    if not re.fullmatch(r"[0-9]+(\.[0-9]+){0,2}", text):
        raise SettingsError(f"not a plain version: {text}")
    parts = [int(part) for part in text.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


def _requirements(text: str) -> list[str]:
    """Every requirement string of a pyproject.toml. Raises SettingsError on another shape."""
    try:
        document = tomllib.loads(text)
        project = document.get("project", {})
        groups = [
            document.get("build-system", {}).get("requires", []),
            project.get("dependencies", []),
            *project.get("optional-dependencies", {}).values(),
            *document.get("dependency-groups", {}).values(),
        ]
    except (tomllib.TOMLDecodeError, AttributeError) as error:
        raise SettingsError(str(error)) from error
    if not all(isinstance(group, list) for group in groups):
        raise SettingsError("a requirement list is not a list")
    return [entry for group in groups for entry in group if isinstance(entry, str)]


def _range_of(name: str, text: str | None) -> tuple[Version, Version | None] | None:
    """(floor, ceiling) of the requirement on `name`: `>=X` or `>=X,<Y`, in any order.

    None when the manifest does not name it. Raises SettingsError when the manifest names it
    twice, writes it in any other form or does not parse.
    """
    matches = [m for m in map(REQUIREMENT.fullmatch, _requirements(text or "")) if m]
    specifiers = [m[2] for m in matches if _normalized(m[1]) == _normalized(name)]
    if not specifiers:
        return None
    if len(specifiers) > 1:
        raise SettingsError(f"{name} is listed more than once")
    bounds: dict[str, Version] = {}
    for clause in specifiers[0].split(","):
        match = RANGE_CLAUSE.fullmatch(clause)
        if not match or match[1] in bounds:
            raise SettingsError(f"{name}: not a plain range: {specifiers[0]}")
        bounds[match[1]] = _version(match[2])
    if ">=" not in bounds:
        raise SettingsError(f"{name}: no lower bound")
    return bounds[">="], bounds.get("<")


def range_update_type(name: str, version: str, manifests: Manifests) -> str | None:
    """`major` or `minor` (patch included) for a range update, None when it cannot tell.

    Both ends of the range count: a ceiling that moves to a new major lets that major in
    later, with no further change to the range. None means a human decides.
    """
    try:
        target = _version(version)
        ranges = [(_range_of(name, base), _range_of(name, head)) for base, head in manifests.values()]
    except SettingsError:
        return None
    changed = [(base, head) for base, head in ranges if base != head]
    if len(changed) != 1:
        return None
    base, head = changed[0]
    if base is None or head is None:
        return None
    (old, old_ceiling), (new, new_ceiling) = base, head
    if new != target or new <= old:
        return None
    if old_ceiling is None or new_ceiling is None:
        if old_ceiling != new_ceiling:
            return None
    elif new_ceiling < old_ceiling or new_ceiling <= new:
        return None
    elif new_ceiling[0] != old_ceiling[0]:
        return "major"
    return "major" if new[0] != old[0] else "minor"


# Update type of a transitive dependency (CHB-245). Dependabot writes no `update-type` for an
# `indirect` entry, and only a lockfile changes, so it comes from the lockfile before and after.

# Where a copy of the updated dependency must come from, before and after.
NPM_REGISTRY = "https://registry.npmjs.org/"
UV_REGISTRY = {"registry": "https://pypi.org/simple"}
PYPI_FILES = "https://files.pythonhosted.org/"


def _npm_lock(name: str, text: str) -> tuple[list[str], dict[str, object]]:
    """The versions of `name` in a package-lock.json (v3), one per copy, and the rest.

    A copy is a `packages` key that ends in `node_modules/<name>`, nested ones included. The
    rest is the document without those copies. Version 2 also records versions in a legacy
    `dependencies` tree, so its rest always differs: only v3 is read. A copy's own
    `dependencies` may change: a package they add enters the rest and fails there. Raises
    SettingsError on another lockfile version, an alias, a copy without a version, a copy
    whose `resolved` is not its npm registry tarball, or a copy with an install script.
    """
    document = json.loads(text)
    if not isinstance(document, dict) or document.get("lockfileVersion") != 3:
        raise SettingsError("not a package-lock.json of version 3")
    packages = document.get("packages")
    if not isinstance(packages, dict):
        raise SettingsError("no `packages` object")
    versions, others = [], {}
    for key, entry in packages.items():
        _, sep, package = key.rpartition("node_modules/")
        if not sep or package != name:
            others[key] = entry
            continue
        if not isinstance(entry, dict) or entry.get("name", name) != name:
            raise SettingsError(f"{key}: an alias or not an object")
        version = entry.get("version")
        if not isinstance(version, str):
            raise SettingsError(f"{key}: no version")
        # npm installs what `resolved` names: it must be this package's registry tarball.
        tarball = f"{NPM_REGISTRY}{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"
        if entry.get("resolved") != tarball:
            raise SettingsError(f"{key}: `resolved` is not {tarball}")
        if entry.get("hasInstallScript"):
            raise SettingsError(f"{key}: runs an install script")
        versions.append(version)
    return versions, {**document, "packages": others}


def _uv_lock(name: str, text: str) -> tuple[list[str], dict[str, object]]:
    """The versions of `name` in a uv.lock, one per `[[package]]` entry, and the rest.

    Raises SettingsError on an entry without a name, or a copy without a version, with
    another source than PyPI, or with an sdist or wheel URL outside files.pythonhosted.org.
    """
    document = tomllib.loads(text)
    packages = document.get("package", [])
    if not isinstance(packages, list):
        raise SettingsError("`package` is not a list")
    versions, others = [], []
    for package in packages:
        if not isinstance(package, dict) or not isinstance(package.get("name"), str):
            raise SettingsError("a package without a name")
        if _normalized(package["name"]) != _normalized(name):
            others.append(package)
            continue
        version = package.get("version")
        if not isinstance(version, str):
            raise SettingsError(f"{package['name']}: no version")
        if package.get("source") != UV_REGISTRY:
            raise SettingsError(f"{package['name']}: not from {UV_REGISTRY['registry']}")
        # uv downloads from these URLs, not from the source registry.
        wheels = package.get("wheels", [])
        if not isinstance(wheels, list):
            raise SettingsError(f"{package['name']}: `wheels` is not a list")
        files = [package["sdist"], *wheels] if "sdist" in package else wheels
        for file in files:
            url = file.get("url") if isinstance(file, dict) else None
            if not isinstance(url, str) or not url.startswith(PYPI_FILES):
                raise SettingsError(f"{package['name']}: a file not from {PYPI_FILES}")
        versions.append(version)
    return versions, {**document, "package": others}


# The lockfile each ecosystem writes, and its reader.
LOCKFILES = {"npm_and_yarn": ("package-lock.json", _npm_lock), "uv": ("uv.lock", _uv_lock)}


def is_lockfile(path: str) -> bool:
    """True for the lockfiles lockfile_update_type() reads. gather() reads their content too,
    besides the release-age files (CHB-161)."""
    return PurePosixPath(path).name in {lock_name for lock_name, _ in LOCKFILES.values()}


def lockfile_update_type(name: str, version: str, ecosystem: str, lockfiles: Manifests) -> str | None:
    """`major` or `minor` (patch included) for a transitive update, None when it cannot tell.

    The PR changes exactly one lockfile, of its ecosystem, and in it only the copies of `name`:
    any other package that moves, enters or leaves needs a human. The trailer's version is the
    only one that enters, at least one version leaves, and every version that leaves is older.
    Copies count (a Counter): one of two copies that moves still shows. None means a human
    decides.
    """
    if ecosystem not in LOCKFILES or len(lockfiles) != 1:
        return None
    lock_name, read = LOCKFILES[ecosystem]
    path, (base, head) = next(iter(lockfiles.items()))  # the only one: checked above
    if PurePosixPath(path).name != lock_name or base is None or head is None:
        return None
    try:
        target = _version(version)
        (old_versions, old_rest), (new_versions, new_rest) = read(name, base), read(name, head)
        if old_rest != new_rest:
            return None
        before, after = Counter(old_versions), Counter(new_versions)
        entered = {_version(v) for v in after - before}
        left = [_version(v) for v in before - after]
    except (SettingsError, ValueError):  # JSON and TOML decode errors are ValueErrors
        return None
    if entered != {target} or not left or any(old >= target for old in left):
        return None
    return "major" if any(old[0] != target[0] for old in left) else "minor"


# A Playwright update without its image fails `e2e` (scripts/check_playwright_image.py).
SAFE_UPDATE_TYPES = (
    "version-update:semver-major",
    "version-update:semver-minor",
    "version-update:semver-patch",
)


def update_risks(
    dependencies: list[dict[str, str]] | None,
    ecosystem: str,
    manifests: Manifests | None = None,
    lockfiles: Manifests | None = None,
) -> list[str]:
    """Reasons an update needs a human. An empty list means safe.

    Same rules as the `decide` step of .github/workflows/dependabot-auto-merge.yml: safe are
    major, minor and patch updates, 0.x and Playwright included (human decisions 2026-11-19,
    CHB-206, and 2026-12-08, CHB-262: the checks decide), and GitHub Actions bumps without an
    update type. An unknown type needs a human: range_update_type and lockfile_update_type also
    answer None for another package that moves, an install script or a file outside the registry. That step reads the update type from
    `dependabot/fetch-metadata`, which also has one for a version range and a transitive
    dependency. This function works it out from the manifests (range_update_type) or, for
    a transitive dependency, from the lockfiles (lockfile_update_type).
    """
    if not dependencies:
        return ["no dependency metadata"]
    reasons = []
    for dependency in dependencies:
        name = dependency.get("dependency-name", "?")
        version = dependency.get("dependency-version", "")
        update_type = dependency.get("update-type", "")
        if not update_type and ecosystem != "github_actions":
            if dependency.get("dependency-type") == "indirect":
                found = lockfile_update_type(name, version, ecosystem, lockfiles or {})
            else:
                found = range_update_type(name, version, manifests or {})
            update_type = f"version-update:semver-{found}" if found else ""
        if update_type in SAFE_UPDATE_TYPES or (
            not update_type and ecosystem == "github_actions"
        ):
            continue
        else:
            reasons.append(f"{name}: unknown update type {update_type or 'none'}")
    return reasons


def dependabot_ecosystem(head_ref: str) -> str:
    """`dependabot/<ecosystem>/...`. Only Dependabot can create these branches."""
    parts = head_ref.split("/")
    return parts[1] if len(parts) > 2 and parts[0] == "dependabot" else ""


# Decision


@dataclass(frozen=True)
class Evidence:
    changed_files: list[str]
    release_age_files: list[str]
    pr_author: str | None
    pr_head_ref: str
    pr_head_sha: str
    pr_commit_count: int
    commits: list[dict]
    reviews: list[dict]
    owner: str
    head_sha: str
    manifests: Manifests = field(default_factory=dict)
    # Changed lockfiles (is_lockfile): their text at the fork point and at the head (CHB-245).
    lockfiles: Manifests = field(default_factory=dict)


@dataclass(frozen=True)
class Verdict:
    ok: bool
    message: str


def pr_update_risks(evidence: Evidence) -> list[str]:
    if not evidence.commits:
        return ["no commits"]
    trailers = [
        parse_updated_dependencies(c.get("commit", {}).get("message", "")) for c in evidence.commits
    ]
    if any(t != trailers[0] for t in trailers):
        return ["the commits disagree on `updated-dependencies`"]
    return update_risks(
        trailers[0],
        dependabot_ecosystem(evidence.pr_head_ref),
        evidence.manifests,
        evidence.lockfiles,
    )


def _dependabot_problems(evidence: Evidence) -> list[str]:
    problems = []
    if evidence.pr_author != DEPENDABOT:
        problems.append(f"the PR author is {evidence.pr_author}, not {DEPENDABOT}")
    if evidence.pr_head_sha != evidence.head_sha:
        problems.append(f"the PR head moved to {evidence.pr_head_sha}; a newer run decides")
    if not evidence.commits or len(evidence.commits) != evidence.pr_commit_count:
        problems.append(
            f"the API listed {len(evidence.commits)} of {evidence.pr_commit_count} commits"
        )
    for commit in evidence.commits:
        if not is_dependabot_commit(commit):
            verification = commit.get("commit", {}).get("verification") or {}
            problems.append(
                f"commit {commit.get('sha', '?')[:12]}: author {_login(commit.get('author'))}, "
                f"committer {_login(commit.get('committer'))}, "
                f"verified signature {verification.get('verified', False)}"
            )
    return problems


def decide(evidence: Evidence) -> Verdict:
    supply_chain = [f for f in evidence.changed_files if is_supply_chain_file(f)]
    if not supply_chain:
        return Verdict(True, "No supply-chain file changed.")
    listing = "Supply-chain files changed:\n" + "\n".join(f"- {f}" for f in supply_chain)
    if owner_approved_head(evidence.reviews, evidence.owner, evidence.head_sha):
        return Verdict(True, f"{listing}\nThe human {evidence.owner} approved the head commit.")
    ask = f"Needs an approval from {evidence.owner} on the head commit."
    if evidence.release_age_files:
        files = ", ".join(evidence.release_age_files)
        return Verdict(False, f"{listing}\nRelease-age settings changed in {files}. {ask}")
    problems = _dependabot_problems(evidence)
    if problems:
        reasons = "\n".join(f"- {p}" for p in problems)
        return Verdict(False, f"{listing}\nNot a Dependabot-only PR:\n{reasons}\n{ask}")
    risks = pr_update_risks(evidence)
    if risks:
        reasons = "\n".join(f"- {r}" for r in risks)
        return Verdict(False, f"{listing}\nDependabot update that needs a human:\n{reasons}\n{ask}")
    return Verdict(True, f"{listing}\nEvery commit is Dependabot's, signed by GitHub; safe update.")


# Git and GitHub


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)  # noqa: S603,S607


def changed_files(base: str, head: str) -> list[str]:
    # -z: paths are NUL-separated and never C-quoted. Without it, git quotes non-ASCII
    # paths ("d\303\251p/package.json") and the file-name match misses them.
    result = _git("diff", "--no-renames", "--name-only", "-z", f"{base}...{head}")
    if result.returncode != 0:
        raise CheckError(f"git diff failed: {result.stderr.strip()}")
    return [path for path in result.stdout.split("\0") if path]


def file_at(ref: str, path: str) -> str | None:
    result = _git("show", f"{ref}:{path}")
    return result.stdout if result.returncode == 0 else None


def _text_at(ref: str, path: str) -> str | None:
    """file_at, but None for a file that is not UTF-8: every PR reads its lockfiles (CHB-245),
    and one that is not text must not crash the run (CHB-161). None makes a human decide."""
    try:
        return file_at(ref, path)
    except UnicodeDecodeError:
        return None


def merge_base(base: str, head: str) -> str:
    result = _git("merge-base", base, head)
    if result.returncode != 0:
        raise CheckError(f"git merge-base failed: {result.stderr.strip()}")
    return result.stdout.strip()


def github_get(path: str, token: str) -> list | dict:
    """GET an API path. Lists are followed through every page."""
    url: str | None = f"{API}{path}"
    pages: list = []
    while url:
        request = urllib.request.Request(  # noqa: S310 - fixed https host
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            body = json.load(response)
            link = response.headers.get("Link", "")
        if not isinstance(body, list):
            return body
        pages.extend(body)
        match = re.search(r'<([^>]+)>;\s*rel="next"', link)
        url = match.group(1) if match else None
    return pages


def gather(args: argparse.Namespace, token: str) -> Evidence:
    files = changed_files(args.base, args.head)
    fork_point = merge_base(args.base, args.head)
    release_age_files = []
    manifests: Manifests = {}
    for path in filter(has_release_age_settings, files):
        base_text, head_text = file_at(fork_point, path), file_at(args.head, path)
        if PurePosixPath(path).name == "pyproject.toml":
            manifests[path] = (base_text, head_text)
        reason = release_age_change(path, base_text, head_text)
        if reason:
            print(f"{path}: release-age settings: {reason}")
            release_age_files.append(path)
    lockfiles: Manifests = {
        path: (_text_at(fork_point, path), _text_at(args.head, path))
        for path in filter(is_lockfile, files)
    }
    pr_path =f"/repos/{args.repo}/pulls/{args.pr}"
    pr = github_get(pr_path, token)
    if not isinstance(pr, dict):
        raise CheckError("unexpected pull request response")
    commits = github_get(f"{pr_path}/commits?per_page=100", token)
    reviews = github_get(f"{pr_path}/reviews?per_page=100", token)
    return Evidence(
        changed_files=files,
        release_age_files=release_age_files,
        pr_author=_login(pr.get("user")),
        pr_head_ref=pr["head"]["ref"],
        pr_head_sha=pr["head"]["sha"],
        pr_commit_count=int(pr["commits"]),
        # `pulls/{n}/commits` lists at most 250 commits. decide() compares the count.
        commits=list(commits),
        reviews=list(reviews),
        owner=args.owner,
        head_sha=args.head,
        manifests=manifests,
        lockfiles=lockfiles,
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--owner", required=True)
    args = parser.parse_args(argv)
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("::error::GH_TOKEN is not set")
        return 2
    try:
        evidence = gather(args, token)
    except (CheckError, OSError, ValueError, KeyError) as error:
        print(f"::error::supply-chain check could not run: {error}")
        return 2
    verdict = decide(evidence)
    if verdict.ok:
        # CHB-184: a run that passed on an approval can finish after a dismissal. Read the
        # reviews once more as the last step, so a pass never outlives a dismissal it saw.
        try:
            verdict = decide(gather(args, token))
        except (CheckError, OSError, ValueError, KeyError) as error:
            print(f"::error::supply-chain check could not run: {error}")
            return 2
    print(verdict.message)
    if not verdict.ok:
        print("::error::supply-chain: " + verdict.message.splitlines()[-1])
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
