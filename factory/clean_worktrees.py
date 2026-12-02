#!/usr/bin/env python3
"""`make clean-worktrees`: remove the worktrees, local branches and sandbox volumes of finished PRs (CHB-215).

Each agent ticket leaves a git worktree, a local branch and two `chb-sandbox-nm-*` Docker volumes
(`.devcontainer/run`, the node_modules of frontend/ and backend-typescript/ of one checkout). This script removes them once the PR is done.

Worktrees. For each entry of `git worktree list --porcelain` other than the first (the main checkout):
- kept: the checkout the command runs from, a detached HEAD, a locked entry, an entry whose folder is gone;
- kept: a branch with no PR or with an open PR (`gh pr list --state all --head <branch>`), or when gh fails;
- kept: a branch whose head is not the head of one of its PRs (a local commit the PR does not have);
- kept and listed: a worktree whose `git status --short` is not empty;
- otherwise (every PR merged or closed): `git worktree remove <path>` (never --force), then `git branch -D <branch>`.
  `-D` because a squash merge never makes the branch part of main. A failed removal keeps the branch and its volume.

Volumes. A volume name holds the first 12 hex digits of the sha256 of its checkout path; the hash cannot be reversed.
So a volume is removed when it matches `chb-sandbox-nm-<12 hex>` or `chb-sandbox-nm-ts-<12 hex>`, its hash is not the hash of a known existing
checkout, and `docker ps -a --filter volume=<name>` lists no container. Known checkouts: the worktrees that stay,
the main checkout, and every folder next to the main checkout (other clones and old folders that still exist).
A checkout elsewhere on disk that is not a worktree of this repository is not known: its volume is removed and
`.devcontainer/run` makes a new one on its next run (the volume is only an npm cache).

It never pushes, never deletes a remote branch, and never touches the main checkout.
`DRY_RUN=1` (any value but empty or 0) prints the same lines and runs only the reads.
Exit code: 0, or 1 when a read or a removal failed.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import TextIO

ROOT = Path(__file__).resolve().parents[1]
VOLUME = re.compile(r"^chb-sandbox-nm-(ts-)?[0-9a-f]{12}$")
DRY_RUN_HEADER = "DRY_RUN: nothing is changed. A real run would do this:"
TIMEOUT_SECONDS = 30
GH_WORKERS = 8

Run = Callable[[list[str]], tuple[int, str]]


@cache
def _launcher() -> object:
    """`.devcontainer/run`, loaded as a module, so the volume name has one source."""
    path = ROOT / ".devcontainer" / "run"
    loader = importlib.machinery.SourceFileLoader("devcontainer_run", str(path))
    spec = importlib.util.spec_from_loader("devcontainer_run", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def node_modules_volumes(top: str) -> list[str]:
    return _launcher().node_modules_volumes(top)  # type: ignore[attr-defined,no-any-return]


@dataclass(frozen=True)
class Worktree:
    path: str
    branch: str
    reason: str


@dataclass(frozen=True)
class Volume:
    name: str
    path: str | None  # the checkout, when it is a worktree removed in this run
    reason: str


@dataclass
class Plan:
    main: str
    worktrees: list[Worktree] = field(default_factory=list)
    volumes: list[Volume] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    failed: bool = False
    error: str = ""  # why `failed` is set: the first read that failed


def _entries(porcelain: str) -> list[dict[str, str]]:
    entries = []
    for block in porcelain.strip().split("\n\n"):
        entry: dict[str, str] = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            entry[key] = value
        if "worktree" in entry:
            entries.append(entry)
    return entries


def _pr_states(run: Run, branches: list[str]) -> dict[str, tuple[int, str]]:
    def read(branch: str) -> tuple[int, str]:
        return run(["gh", "pr", "list", "--state", "all", "--head", branch, "--json", "number,state,headRefOid"])

    with ThreadPoolExecutor(max_workers=GH_WORKERS) as pool:
        return dict(zip(branches, pool.map(read, branches)))


def _verdict(entry: dict[str, str], answer: tuple[int, str], run: Run) -> str | None:
    """None when the worktree goes; otherwise why it stays."""
    branch = entry["branch"].removeprefix("refs/heads/")
    code, text = answer
    if code != 0:
        return f"PR state unknown (gh exited {code})"
    try:
        prs = json.loads(text)
    except ValueError:
        return "PR state unknown (gh output is not JSON)"
    if not isinstance(prs, list) or not all(isinstance(pr, dict) for pr in prs):
        return "PR state unknown (gh output has an unexpected shape)"
    if not prs:
        return f"no PR for branch {branch}"
    if any(pr.get("state") not in {"MERGED", "CLOSED"} for pr in prs):
        return f"PR of branch {branch} is open"
    if entry.get("HEAD") not in {pr.get("headRefOid") for pr in prs}:
        return f"branch {branch} has a commit that no PR has"
    code, status = run(["git", "-C", entry["worktree"], "status", "--short"])
    if code != 0:
        return f"git status exited {code}"
    if status.strip():
        return "uncommitted changes:\n" + "\n".join(f"    {line}" for line in status.rstrip().splitlines())
    return None


def plan(root: str, run: Run, exists: Callable[[str], bool], listdir: Callable[[str], list[str]]) -> Plan:
    code, porcelain = run(["git", "-C", root, "worktree", "list", "--porcelain"])
    if code != 0:
        reason = f"git worktree list exited {code}"
        return Plan(main=root, kept=[f"{reason}: nothing is removed"], failed=True, error=reason)
    entries = _entries(porcelain)
    if not entries:
        reason = "git worktree list printed no worktree"
        return Plan(main=root, kept=[f"{reason}: nothing is removed"], failed=True, error=reason)
    main = entries[0]["worktree"]
    result = Plan(main=main)
    code, current = run(["git", "-C", root, "rev-parse", "--show-toplevel"])
    current = current.strip() if code == 0 else root

    candidates = []
    for entry in entries[1:]:
        path = entry["worktree"]
        if path == current:
            result.kept.append(f"keep {path}: the command runs from it")
        elif "branch" not in entry:
            result.kept.append(f"keep {path}: detached HEAD")
        elif "locked" in entry:
            result.kept.append(f"keep {path}: locked")
        elif "prunable" in entry or not exists(path):
            result.kept.append(f"keep {path}: its folder is gone (`git worktree prune` removes the entry)")
        else:
            candidates.append(entry)
    states = _pr_states(run, [e["branch"].removeprefix("refs/heads/") for e in candidates])
    for entry in candidates:
        branch = entry["branch"].removeprefix("refs/heads/")
        why = _verdict(entry, states[branch], run)
        if why is None:
            numbers = ", ".join(f"#{pr['number']} {str(pr['state']).lower()}" for pr in json.loads(states[branch][1]))
            result.worktrees.append(Worktree(entry["worktree"], branch, f"branch {branch}, PR {numbers}"))
        else:
            result.kept.append(f"keep {entry['worktree']}: {why}")

    going = {w.path for w in result.worktrees}
    staying = [e["worktree"] for e in entries if e["worktree"] not in going and exists(e["worktree"])]
    neighbours = [p for p in listdir(str(Path(main).parent)) if p not in going]
    known = {v for p in [*staying, *neighbours] for v in node_modules_volumes(str(Path(p).resolve()))}
    by_removed = {v: w.path for w in result.worktrees for v in node_modules_volumes(str(Path(w.path).resolve()))}

    code, names = run(["docker", "volume", "ls", "-q", "--filter", "name=chb-sandbox-nm-"])
    if code != 0:
        result.error = f"docker volume ls exited {code}"
        result.kept.append(f"keep every sandbox volume: {result.error}")
        result.failed = True
        return result
    for name in sorted(set(names.split())):
        if not VOLUME.match(name) or name in known:
            continue
        code, users = run(["docker", "ps", "-a", "-q", "--filter", f"volume={name}"])
        if code != 0 or users.strip():
            result.kept.append(f"keep volume {name}: " + ("a container uses it" if code == 0 else f"docker ps exited {code}"))
            continue
        path = by_removed.get(name)
        reason = f"checkout {path} is removed above" if path else "no existing checkout has this hash"
        result.volumes.append(Volume(name, path, reason))
    return result


def apply(plan: Plan, run: Run, exists: Callable[[str], bool], *, dry_run: bool, out: TextIO) -> int:
    def say(line: str) -> None:
        print(line, file=out)

    def act(command: list[str]) -> bool:
        say("run: " + " ".join(command))
        if dry_run:
            return True
        code, _ = run(command)
        if code != 0:
            say(f"  failed: exit {code}")
        return code == 0

    if dry_run:
        say(DRY_RUN_HEADER)
    failed = plan.failed
    not_removed = set()
    for tree in plan.worktrees:
        say(f"remove worktree {tree.path} ({tree.reason})")
        if not act(["git", "-C", plan.main, "worktree", "remove", tree.path]):
            failed = True
            not_removed.add(tree.path)
            say(f"  kept branch {tree.branch} and its volume")
            continue
        failed |= not act(["git", "-C", plan.main, "branch", "-D", tree.branch])
    for volume in plan.volumes:
        if volume.path and volume.path in not_removed:
            continue
        if volume.path and not dry_run and exists(volume.path):
            say(f"keep volume {volume.name}: checkout {volume.path} still exists")
            continue
        say(f"remove volume {volume.name} ({volume.reason}, no container uses it)")
        failed |= not act(["docker", "volume", "rm", volume.name])
    for line in plan.kept:
        say(line)
    if not plan.worktrees and not plan.volumes:
        say("Nothing to clean.")
    return 1 if failed else 0


def dry_run(env: Mapping[str, str]) -> bool:
    return env.get("DRY_RUN", "") not in {"", "0"}


def real_run(timeout: int = TIMEOUT_SECONDS, cwd: Path = ROOT) -> Run:
    def run(command: list[str]) -> tuple[int, str]:
        try:
            result = subprocess.run(  # noqa: S603
                command, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False
            )
        except FileNotFoundError:
            return 127, ""
        except subprocess.TimeoutExpired:
            return 124, ""
        return result.returncode, result.stdout

    return run


def _listdir(parent: str) -> list[str]:
    try:
        return [str(p) for p in Path(parent).iterdir() if p.is_dir()]
    except OSError:
        return []


def pending(root: str = str(ROOT), run: Run | None = None) -> Plan:
    """The plan, read only: for the SessionStart sweep."""
    return plan(root, run or real_run(), os.path.isdir, _listdir)


def main(
    env: Mapping[str, str] = os.environ,
    root: str = str(ROOT),
    run: Run | None = None,
    exists: Callable[[str], bool] = os.path.isdir,
    listdir: Callable[[str], list[str]] = _listdir,
    out: TextIO = sys.stdout,
) -> int:
    run = run or real_run()
    return apply(plan(root, run, exists, listdir), run, exists, dry_run=dry_run(env), out=out)


if __name__ == "__main__":
    sys.exit(main())
