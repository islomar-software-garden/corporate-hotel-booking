"""CHB-215: `make clean-worktrees` removes worktrees, branches and sandbox volumes of finished PRs.

Every test runs on a fake host: no real git, gh or docker call.
"""

import hashlib
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import clean_worktrees as clean  # noqa: E402

MAIN = "/w/main"
MUTATING = ("worktree remove", "branch -D", "volume rm")


def volume(path: str, prefix: str = "chb-sandbox-nm-") -> str:
    return f"{prefix}{hashlib.sha256(path.encode()).hexdigest()[:12]}"


def ts_volume(path: str) -> str:
    return volume(path, "chb-sandbox-nm-ts-")


class FakeHost:
    """git, gh and docker answers for a set of worktrees, PRs, volumes and folders."""

    def __init__(self) -> None:
        self.worktrees: list[dict[str, str]] = [{"path": MAIN, "branch": "main", "head": "m0"}]
        self.prs: dict[str, list[dict[str, object]]] = {}
        self.dirty: dict[str, str] = {}
        self.volumes: list[str] = []
        self.in_use: set[str] = set()
        self.folders: set[str] = {MAIN}
        self.current = MAIN
        self.fail: set[str] = set()
        self.calls: list[list[str]] = []

    def add(self, path: str, branch: str, *, state: str | None = None, head: str = "h1", extra: dict[str, str] | None = None) -> None:
        self.worktrees.append({"path": path, "branch": branch, "head": head, **(extra or {})})
        self.folders.add(path)
        if state:
            self.prs[branch] = [{"number": 7, "state": state, "headRefOid": head}]

    def porcelain(self) -> str:
        blocks = []
        for tree in self.worktrees:
            lines = [f"worktree {tree['path']}", f"HEAD {tree['head']}"]
            lines.append(f"branch refs/heads/{tree['branch']}" if tree["branch"] else "detached")
            for flag in ("locked", "prunable"):
                if flag in tree:
                    lines.append(f"{flag} {tree[flag]}".rstrip())
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks) + "\n"

    def run(self, command: list[str]) -> tuple[int, str]:
        self.calls.append(command)
        text = " ".join(command)
        if any(word in text for word in self.fail):
            return 1, ""
        if command[:2] == ["git", "-C"] and command[3:] == ["worktree", "list", "--porcelain"]:
            return 0, self.porcelain()
        if command[:2] == ["git", "-C"] and command[3:] == ["rev-parse", "--show-toplevel"]:
            return 0, self.current + "\n"
        if command[:2] == ["git", "-C"] and command[3:] == ["status", "--short"]:
            return 0, self.dirty.get(command[2], "")
        if command[:4] == ["gh", "pr", "list", "--state"]:
            return 0, json.dumps(self.prs.get(command[command.index("--head") + 1], []))
        if command[:3] == ["docker", "volume", "ls"]:
            return 0, "".join(f"{name}\n" for name in self.volumes)
        if command[:3] == ["docker", "ps", "-a"]:
            name = command[-1].removeprefix("volume=")
            return 0, "abc123\n" if name in self.in_use else ""
        if any(word in text for word in MUTATING):
            return 0, ""
        raise AssertionError(f"unexpected command: {command}")

    def exists(self, path: str) -> bool:
        return path in self.folders

    def listdir(self, parent: str) -> list[str]:
        return sorted(f for f in self.folders if str(Path(f).parent) == parent)

    def plan(self) -> "clean.Plan":
        return clean.plan(MAIN, self.run, self.exists, self.listdir)

    def apply(self, *, dry_run: bool) -> tuple[int, list[str]]:
        out = io.StringIO()
        code = clean.apply(self.plan(), self.run, self.exists, dry_run=dry_run, out=out)
        return code, out.getvalue().splitlines()

    def mutations(self) -> list[str]:
        return [" ".join(c) for c in self.calls if any(word in " ".join(c) for word in MUTATING)]


class WorktreeTest(unittest.TestCase):
    def test_a_worktree_of_a_merged_pr_with_a_clean_status_is_removed_with_its_branch(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")

        code, _ = host.apply(dry_run=False)

        self.assertEqual(code, 0)
        self.assertEqual(
            host.mutations(), [f"git -C {MAIN} worktree remove /w/chb-CHB-1", f"git -C {MAIN} branch -D CHB-1-x"]
        )

    def test_a_worktree_of_a_closed_pr_is_removed(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-2", "CHB-2-x", state="CLOSED")

        self.assertEqual([r.path for r in host.plan().worktrees], ["/w/chb-CHB-2"])

    def test_a_worktree_with_changes_is_kept_and_listed(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.dirty["/w/chb-CHB-1"] = " M README.md\n"

        _, lines = host.apply(dry_run=False)

        self.assertEqual(host.mutations(), [])
        self.assertTrue(any(line.startswith("keep /w/chb-CHB-1") and "uncommitted changes" in line for line in lines), lines)

    def test_a_worktree_of_an_open_pr_is_kept(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-3", "CHB-3-x", state="OPEN")

        self.assertEqual(host.plan().worktrees, [])

    def test_a_branch_with_an_open_and_a_closed_pr_is_kept(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-3", "CHB-3-x")
        host.prs["CHB-3-x"] = [{"number": 1, "state": "CLOSED", "headRefOid": "h1"}, {"number": 2, "state": "OPEN", "headRefOid": "h1"}]

        self.assertEqual(host.plan().worktrees, [])

    def test_a_worktree_without_a_pr_is_kept(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-4", "CHB-4-x")

        plan = host.plan()

        self.assertEqual(plan.worktrees, [])
        self.assertIn("keep /w/chb-CHB-4: no PR for branch CHB-4-x", plan.kept)

    def test_the_main_checkout_is_kept_even_when_its_branch_has_a_merged_pr(self) -> None:
        host = FakeHost()
        host.prs["main"] = [{"number": 1, "state": "MERGED", "headRefOid": "m0"}]

        self.assertEqual(host.plan().worktrees, [])
        self.assertFalse(any(c[:3] == ["gh", "pr", "list"] for c in host.calls))

    def test_the_checkout_the_command_runs_from_is_kept(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.current = "/w/chb-CHB-1"

        self.assertEqual(host.plan().worktrees, [])

    def test_a_local_commit_the_pr_does_not_have_keeps_the_worktree(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.prs["CHB-1-x"][0]["headRefOid"] = "older"

        plan = host.plan()

        self.assertEqual(plan.worktrees, [])
        self.assertTrue(any("commit" in line for line in plan.kept), plan.kept)

    def test_a_detached_locked_or_missing_worktree_is_kept(self) -> None:
        host = FakeHost()
        host.add("/w/detached", "", state=None)
        host.add("/w/locked", "CHB-5-x", state="MERGED", extra={"locked": ""})
        host.add("/w/gone", "CHB-6-x", state="MERGED", extra={"prunable": "gitdir file points to non-existent location"})
        host.folders.discard("/w/gone")

        self.assertEqual(host.plan().worktrees, [])

    def test_a_failed_gh_read_keeps_the_worktree(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.fail.add("gh pr list")

        plan = host.plan()

        self.assertEqual(plan.worktrees, [])
        self.assertTrue(any("PR state unknown" in line for line in plan.kept), plan.kept)

    def test_a_gh_answer_of_an_unexpected_shape_keeps_the_worktree(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.prs["CHB-1-x"] = ["MERGED"]  # type: ignore[list-item]

        plan = host.plan()

        self.assertEqual(plan.worktrees, [])
        self.assertTrue(any("unexpected shape" in line for line in plan.kept), plan.kept)

    def test_an_empty_worktree_list_fails_the_plan_without_a_traceback(self) -> None:
        host = FakeHost()
        host.worktrees = []

        plan = host.plan()

        self.assertTrue(plan.failed)
        self.assertEqual((plan.worktrees, plan.volumes), ([], []))

    def test_no_command_touches_a_remote(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.volumes.append(volume("/w/chb-CHB-1"))

        host.apply(dry_run=False)

        for command in host.calls:
            text = " ".join(command)
            for word in ("push", "--delete", "origin", "--force", "-f "):
                self.assertNotIn(word, text)

    def test_a_failed_worktree_removal_keeps_its_branch_and_volume(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.volumes.append(volume("/w/chb-CHB-1"))
        host.fail.add("worktree remove")

        code, _ = host.apply(dry_run=False)

        self.assertEqual(code, 1)
        self.assertEqual(host.mutations(), [f"git -C {MAIN} worktree remove /w/chb-CHB-1"])


class VolumeTest(unittest.TestCase):
    def test_a_volume_whose_checkout_is_gone_and_unused_is_removed(self) -> None:
        host = FakeHost()
        host.volumes.append(volume("/w/deleted-long-ago"))

        host.apply(dry_run=False)

        self.assertEqual(host.mutations(), [f"docker volume rm {volume('/w/deleted-long-ago')}"])

    def test_the_volume_of_an_existing_checkout_is_kept(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-3", "CHB-3-x", state="OPEN")
        host.folders.add("/w/another-clone")
        host.volumes += [volume(MAIN), volume("/w/chb-CHB-3"), volume("/w/another-clone")]
        host.volumes += [ts_volume(MAIN), ts_volume("/w/chb-CHB-3"), ts_volume("/w/another-clone")]

        self.assertEqual(host.plan().volumes, [])

    def test_the_backend_typescript_volume_of_a_gone_checkout_is_removed_too(self) -> None:
        host = FakeHost()
        host.volumes += [volume("/w/deleted-long-ago"), ts_volume("/w/deleted-long-ago")]

        host.apply(dry_run=False)

        removed = {f"docker volume rm {name}" for name in host.volumes}
        self.assertEqual(set(host.mutations()), removed)

    def test_a_volume_in_use_by_a_container_is_kept(self) -> None:
        host = FakeHost()
        name = volume("/w/deleted-long-ago")
        host.volumes.append(name)
        host.in_use.add(name)

        plan = host.plan()

        self.assertEqual(plan.volumes, [])
        self.assertIn(["docker", "ps", "-a", "-q", "--filter", f"volume={name}"], host.calls)

    def test_the_volume_of_a_worktree_removed_in_the_same_run_is_removed(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.volumes.append(volume("/w/chb-CHB-1"))
        removed = host.folders.discard

        def run(command: list[str]) -> tuple[int, str]:
            code, text = FakeHost.run(host, command)
            if command[3:5] == ["worktree", "remove"]:
                removed(command[5])
            return code, text

        host.run = run  # type: ignore[method-assign]
        host.apply(dry_run=False)

        self.assertIn(f"docker volume rm {volume('/w/chb-CHB-1')}", host.mutations())

    def test_a_volume_whose_worktree_folder_stays_after_the_removal_is_kept_and_listed(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")  # the fake folder stays after `worktree remove`
        host.volumes.append(volume("/w/chb-CHB-1"))

        _, lines = host.apply(dry_run=False)

        self.assertNotIn(f"docker volume rm {volume('/w/chb-CHB-1')}", host.mutations())
        self.assertIn(f"keep volume {volume('/w/chb-CHB-1')}: checkout /w/chb-CHB-1 still exists", lines)

    def test_the_volume_of_a_kept_worktree_with_an_unreadable_pr_is_kept(self) -> None:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.volumes.append(volume("/w/chb-CHB-1"))
        host.fail.add("gh pr list")

        host.apply(dry_run=False)

        self.assertEqual(host.mutations(), [])

    def test_other_volume_names_are_never_touched(self) -> None:
        host = FakeHost()
        host.volumes += ["chb-sandbox-cache", "chb-sandbox-nm-notahexname1", "postgres-data"]

        self.assertEqual(host.plan().volumes, [])

    def test_the_volume_name_is_the_one_the_sandbox_launcher_uses(self) -> None:
        self.assertEqual(clean.node_modules_volumes("/w/main"), [volume("/w/main"), ts_volume("/w/main")])

    def test_a_failed_docker_read_skips_the_volumes(self) -> None:
        host = FakeHost()
        host.volumes.append(volume("/w/deleted-long-ago"))
        host.fail.add("volume ls")

        plan = host.plan()

        self.assertEqual(plan.volumes, [])
        self.assertTrue(any("docker" in line for line in plan.kept), plan.kept)


class DryRunTest(unittest.TestCase):
    def _host(self) -> FakeHost:
        host = FakeHost()
        host.add("/w/chb-CHB-1", "CHB-1-x", state="MERGED")
        host.add("/w/chb-CHB-2", "CHB-2-x", state="OPEN")
        host.volumes.append(volume("/w/deleted-long-ago"))
        return host

    def test_dry_run_changes_nothing_and_prints_the_same_actions(self) -> None:
        dry, real = self._host(), self._host()

        dry_code, dry_lines = dry.apply(dry_run=True)
        real_code, real_lines = real.apply(dry_run=False)

        self.assertEqual(dry.mutations(), [])
        self.assertEqual((dry_code, real_code), (0, 0))
        self.assertEqual(dry_lines[0], clean.DRY_RUN_HEADER)
        self.assertEqual(dry_lines[1:], real_lines)
        self.assertEqual(len([line for line in real_lines if line.startswith("run: ")]), 3)

    def test_dry_run_is_on_for_any_value_but_empty_and_0(self) -> None:
        for value, expected in (("1", True), ("true", True), ("yes", True), ("0", False), ("", False), (None, False)):
            with self.subTest(value):
                self.assertEqual(clean.dry_run({} if value is None else {"DRY_RUN": value}), expected)

    def test_main_with_dry_run_changes_nothing(self) -> None:
        host = self._host()
        out = io.StringIO()

        code = clean.main({"DRY_RUN": "1"}, MAIN, host.run, host.exists, host.listdir, out)

        self.assertEqual(code, 0)
        self.assertEqual(host.mutations(), [])
        self.assertIn(clean.DRY_RUN_HEADER, out.getvalue())

    def test_nothing_to_clean_says_so(self) -> None:
        host = FakeHost()

        _, lines = host.apply(dry_run=False)

        self.assertIn("Nothing to clean.", lines)


if __name__ == "__main__":
    unittest.main()
