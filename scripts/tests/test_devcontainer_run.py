"""Tests of .devcontainer/run, the launcher that runs one command in the sandbox container (CHB-31)."""

import contextlib
import importlib.machinery
import io
import os
import subprocess
import time
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / ".devcontainer" / "run"


def _load():
    loader = importlib.machinery.SourceFileLoader("devcontainer_run", str(LAUNCHER))
    spec = importlib.util.spec_from_loader("devcontainer_run", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["devcontainer_run"] = module
    loader.exec_module(module)
    return module


run = _load()

TOP = "/home/u/repo/.claude/worktrees/CHB-9"
COMMON = "/home/u/repo/.git"


class DockerArgsTest(unittest.TestCase):
    def args(self, command=("make", "check"), tty=False):
        return run.docker_args(TOP, COMMON, "chb-sandbox:abc", list(command), tty=tty)

    def mounts(self, args):
        return [args[i + 1] for i, word in enumerate(args) if word == "--mount"]

    def test_the_checkout_is_mounted_read_only_at_its_own_path_so_git_worktree_links_resolve(self):
        args = self.args()
        self.assertIn(f"type=bind,source={TOP},target={TOP},readonly", self.mounts(args))
        self.assertEqual(args[args.index("--workdir") + 1], TOP)

    def test_only_the_app_folders_are_writable_so_the_container_cannot_change_code_the_host_runs(self):
        mounts = self.mounts(self.args())
        self.assertIn(f"type=bind,source={COMMON},target={COMMON},readonly", mounts)
        writable = [m for m in mounts if m.startswith("type=bind") and not m.endswith(",readonly")]
        self.assertEqual(
            writable,
            [f"type=bind,source={TOP}/backend,target={TOP}/backend",
             f"type=bind,source={TOP}/backend-typescript,target={TOP}/backend-typescript",
             f"type=bind,source={TOP}/frontend,target={TOP}/frontend"],
        )

    def test_node_modules_live_in_a_volume_of_this_checkout_not_in_the_host_folder(self):
        mounts = self.mounts(self.args())
        other = " ".join(run.docker_args("/elsewhere", COMMON, "img", ["true"], tty=False))
        sources = set()
        for folder in ("frontend", "backend-typescript"):
            with self.subTest(folder=folder):
                volume = [m for m in mounts if m.endswith(f"target={TOP}/{folder}/node_modules")]
                self.assertEqual(len(volume), 1)
                self.assertTrue(volume[0].startswith("type=volume,source=chb-sandbox-nm-"))
                self.assertNotIn(volume[0].split(",")[1], other)
                sources.add(volume[0].split(",")[1])
        self.assertEqual(len(sources), 2)  # two lock files never share one node_modules

    def test_the_frontend_volume_keeps_its_name_so_existing_volumes_are_reused(self):
        self.assertRegex(run.node_modules_volume(TOP), r"^chb-sandbox-nm-[0-9a-f]{12}$")
        self.assertRegex(run.node_modules_volume(TOP, "backend-typescript"), r"^chb-sandbox-nm-ts-[0-9a-f]{12}$")

    def test_no_host_environment_or_secret_reaches_the_container(self):
        args = self.args()
        self.assertNotIn("--env", args)
        self.assertNotIn("-e", args)
        self.assertNotIn("--env-file", args)

    def test_only_the_capabilities_the_firewall_needs(self):
        args = self.args()
        caps = [args[i + 1] for i, word in enumerate(args) if word == "--cap-add"]
        self.assertEqual(sorted(caps), ["NET_ADMIN", "NET_RAW"])
        self.assertNotIn("--privileged", args)

    def test_the_command_follows_the_image_unchanged(self):
        args = self.args(command=("bash", "-c", "npm ci && make check"))
        self.assertEqual(args[-4:], ["chb-sandbox:abc", "bash", "-c", "npm ci && make check"])

    def test_a_terminal_gets_a_tty(self):
        self.assertIn("-t", self.args(tty=True))
        self.assertNotIn("-t", self.args(tty=False))


    def test_github_ranges_are_mounted_read_only_and_only_when_given(self):
        mounts = self.mounts(run.docker_args(TOP, COMMON, "img", ["true"], tty=False, ranges="/home/u/.cache/r.txt"))
        self.assertIn(f"type=bind,source=/home/u/.cache/r.txt,target={run.RANGES_TARGET},readonly", mounts)
        self.assertFalse([m for m in self.mounts(self.args()) if run.RANGES_TARGET in m])


META = b'{"web":["140.82.112.0/20","2a0a:a440::/29"],"api":["192.30.252.0/22","not-a-range"],"git":["140.82.112.0/20"],"hooks":["1.1.1.0/24"]}'


class GithubRangesTest(unittest.TestCase):
    """CHB-256: GitHub's /meta is fetched on the host, cached, and reused within META_MAX_AGE."""

    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory())) / "chb-sandbox" / "github-ranges.txt"
        self.calls = []
        self.answer = (200, {}, META)

    def fetch(self, url):
        self.calls.append(url)
        return self.answer

    def ranges(self, now):
        return run.github_ranges(self.cache, now=now, fetch=self.fetch)

    def age(self, seconds):
        """Make the cache this many seconds old."""
        then = time.time() - seconds
        os.utime(self.cache, (then, then))

    def test_keeps_only_ipv4_ranges_of_web_api_and_git(self):
        path = self.ranges(now=1000.0)
        self.assertEqual(path.read_text(encoding="utf-8"), "140.82.112.0/20\n192.30.252.0/22\n")

    def test_two_starts_within_the_cache_period_make_one_call(self):
        self.ranges(now=None)
        self.ranges(now=None)
        self.assertEqual(self.calls, [run.GITHUB_META_URL])

    def test_a_cache_older_than_its_period_is_fetched_again(self):
        self.ranges(now=None)
        self.age(7 * 3600)
        self.ranges(now=None)
        self.assertEqual(len(self.calls), 2)

    def test_a_spent_limit_with_a_cache_uses_the_cache_and_says_so(self):
        self.ranges(now=None)
        self.age(7 * 3600)
        self.answer = (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1796762368"}, b"")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            path = self.ranges(now=None)
        self.assertEqual(path, self.cache)
        self.assertIn("using the cache from", stderr.getvalue())
        self.assertIn("HTTP 403", stderr.getvalue())

    def test_a_spent_limit_without_a_cache_names_the_cause_and_the_reset_time(self):
        self.answer = (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1796762368"}, b"")
        with self.assertRaises(run.RangesError) as caught:
            self.ranges(now=None)
        message = str(caught.exception)
        self.assertIn("HTTP 403", message)
        self.assertIn("no cache", message)
        self.assertIn("resets at " + time.strftime("%H:%M", time.localtime(1796762368)), message)
        self.assertFalse(self.cache.exists())

    def test_a_429_or_a_network_failure_also_falls_back_to_the_cache(self):
        for answer in ((429, {}, b""), (0, {}, b"")):
            with self.subTest(status=answer[0]):
                self.answer = (200, {}, META)
                self.ranges(now=None)
                self.age(7 * 3600)
                self.answer = answer
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(self.ranges(now=None), self.cache)

    def test_wide_private_or_special_ranges_are_dropped(self):
        self.answer = (200, {}, b'{"web":["0.0.0.0/0","1.0.0.0/7","10.0.0.0/8","127.0.0.0/8","140.82.112.0/20"]}')
        self.assertEqual(self.ranges(now=1000.0).read_text(encoding="utf-8"), "140.82.112.0/20\n")

    def test_the_cache_file_is_readable_by_root_in_the_container(self):
        self.assertEqual(self.ranges(now=1000.0).stat().st_mode & 0o777, 0o644)

    def test_an_answer_that_is_not_a_json_object_falls_back_to_the_cache(self):
        self.ranges(now=None)
        self.age(7 * 3600)
        for body in (b"[]", b'"x"', b"null", b"not json"):
            with self.subTest(body=body):
                self.answer = (200, {}, body)
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(self.ranges(now=None), self.cache)

    def test_a_failed_fetch_refuses_a_cache_older_than_7_days(self):
        self.ranges(now=None)
        self.age(8 * 24 * 3600)
        self.answer = (403, {}, b"")
        with self.assertRaises(run.RangesError) as caught:
            self.ranges(now=None)
        self.assertIn("no cache younger than 7 days", str(caught.exception))

    def test_a_key_that_is_not_a_list_is_skipped(self):
        self.answer = (200, {}, b'{"web": 5, "api": "140.82.112.0/20", "git": ["192.30.252.0/22"]}')
        self.assertEqual(self.ranges(now=1000.0).read_text(encoding="utf-8"), "192.30.252.0/22\n")

    def test_an_answer_without_ipv4_ranges_does_not_replace_the_cache(self):
        self.ranges(now=None)
        self.age(7 * 3600)
        self.answer = (200, {}, b'{"web":["2a0a:a440::/29"]}')
        with contextlib.redirect_stderr(io.StringIO()):
            self.ranges(now=None)
        self.assertIn("140.82.112.0/20", self.cache.read_text(encoding="utf-8"))


class MainTest(unittest.TestCase):
    def patched(self, ranges):
        docker_calls = []

        def fake_run(args, **_kwargs):
            docker_calls.append(args)
            return subprocess.CompletedProcess(args, 0)

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        top = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(mock.patch.object(run, "_git", side_effect=[top, f"{top}/.git"]))
        stack.enter_context(mock.patch.object(run, "_ensure_image"))
        stack.enter_context(mock.patch.object(run, "prepare"))
        stack.enter_context(mock.patch.object(run, "github_ranges", side_effect=ranges))
        stack.enter_context(mock.patch.object(run.subprocess, "run", side_effect=fake_run))
        return docker_calls

    def test_no_ranges_and_no_cache_stops_before_docker_with_125(self):
        calls = self.patched(run.RangesError("run: no cache"))
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(run.main(["true"]), 125)
        self.assertEqual(calls, [])
        self.assertIn("no cache", stderr.getvalue())

    def test_the_ranges_file_reaches_the_container_read_only(self):
        calls = self.patched([Path("/home/u/.cache/chb-sandbox/github-ranges.txt")])
        self.assertEqual(run.main(["true"]), 0)
        self.assertEqual(len(calls), 1)
        self.assertIn(
            f"type=bind,source=/home/u/.cache/chb-sandbox/github-ranges.txt,target={run.RANGES_TARGET},readonly",
            calls[0],
        )


class HiddenTest(unittest.TestCase):
    def test_an_existing_host_venv_is_hidden_behind_an_empty_tmpfs(self):
        args = run.docker_args(TOP, COMMON, "img", ["true"], tty=False, hidden=["backend/.venv"])
        self.assertIn(f"type=tmpfs,target={TOP}/backend/.venv", args)

    def test_a_host_venv_the_container_creates_stops_the_run(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "backend" / ".venv").mkdir(parents=True)
            self.assertEqual(run.new_host_paths(folder, existed=set()), [str(Path(folder) / "backend" / ".venv")])
            self.assertEqual(run.new_host_paths(folder, existed={"backend/.venv"}), [])


class PrepareTest(unittest.TestCase):
    def test_the_node_modules_mount_point_is_made_by_the_user_so_docker_does_not_make_it_as_root(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "frontend").mkdir()
            (Path(folder) / "backend-typescript").mkdir()
            run.prepare(folder)
            self.assertTrue((Path(folder) / "frontend" / "node_modules").is_dir())
            self.assertTrue((Path(folder) / "backend-typescript" / "node_modules").is_dir())
            run.prepare(folder)  # an existing folder is kept


class StrayGitTest(unittest.TestCase):
    def test_a_git_folder_or_file_the_container_made_in_a_writable_folder_is_found(self):
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder)
            for d in ("backend/app", "frontend/src", "frontend/node_modules/pkg/.git",
                      "backend-typescript/src/.git", "backend-typescript/node_modules/pkg/.git", "infra"):
                (top / d).mkdir(parents=True)
            (top / "backend" / ".git").mkdir()
            (top / "frontend" / "src" / ".git").write_text("gitdir: /tmp/evil\n")
            (top / "infra" / ".git").mkdir()
            found = run.stray_git_entries(folder)
            self.assertEqual(
                sorted(found),
                [str(top / "backend-typescript" / "src" / ".git"), str(top / "backend" / ".git"),
                 str(top / "frontend" / "src" / ".git")],
            )

    def test_a_bare_repository_layout_is_found_too(self):
        with tempfile.TemporaryDirectory() as folder:
            bare = Path(folder) / "backend" / "app"
            (bare / "objects").mkdir(parents=True)
            (bare / "refs").mkdir()
            (bare / "HEAD").write_text("ref: refs/heads/main\n")
            self.assertEqual(run.stray_git_entries(folder), [str(bare)])

    def test_a_folder_the_scan_cannot_read_counts_as_found(self):
        with tempfile.TemporaryDirectory() as folder:
            hidden = Path(folder) / "backend" / "hidden"
            hidden.mkdir(parents=True)
            hidden.chmod(0)
            try:
                self.assertEqual(run.stray_git_entries(folder), [str(hidden)])
            finally:
                hidden.chmod(0o700)

    def test_a_clean_checkout_has_none(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "backend").mkdir()
            self.assertEqual(run.stray_git_entries(folder), [])


class ImageTagTest(unittest.TestCase):
    def test_the_tag_changes_when_a_file_of_the_image_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            context = Path(folder)
            for name in run.IMAGE_FILES:
                (context / name).write_text(name)
            first = run.image_tag(context)
            (context / "allowed-hosts.txt").write_text("pypi.org\n")
            self.assertNotEqual(run.image_tag(context), first)
            self.assertTrue(first.startswith("chb-sandbox:"))


if __name__ == "__main__":
    unittest.main()
