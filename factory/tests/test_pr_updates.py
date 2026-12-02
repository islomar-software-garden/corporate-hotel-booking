"""CHB-172, CHB-222: agent PRs that conflict with main get a label, and nothing else happens to any PR.

The decision table: which PRs the workflow labels, unlabels or leaves alone. The run: which GitHub
calls it makes, with a fake `gh`. The merge queue tests each PR on the latest main, so no PR is rebased.
"""

import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pr_updates as pu

REPO = "owner/repo"
DEPENDABOT = {"login": "dependabot", "__typename": "Bot"}
HUMAN = {"login": "islomar", "__typename": "User"}
LABELLED = {"nodes": [{"name": "needs-rebase"}]}


def _pr(**changes: object) -> pu.Pr:
    fields: dict = {
        "number": 7,
        "author": "chb-factory-agent",
        "base": "main",
        "cross_repository": False,
        "mergeable": "MERGEABLE",
        "labels": frozenset(),
    }
    fields.update(changes)
    return pu.Pr(**fields)


class DecideTest(unittest.TestCase):
    def test_mergeable_is_left_alone(self) -> None:
        self.assertIsNone(pu.decide(_pr()))

    def test_conflicting_gets_the_label(self) -> None:
        self.assertEqual(pu.decide(_pr(mergeable="CONFLICTING")), "label")

    def test_conflicting_and_already_labelled_is_left_alone(self) -> None:
        self.assertIsNone(pu.decide(_pr(mergeable="CONFLICTING", labels=frozenset({pu.LABEL}))))

    def test_mergeable_unknown_is_left_alone(self) -> None:
        self.assertIsNone(pu.decide(_pr(mergeable="UNKNOWN")))
        self.assertIsNone(pu.decide(_pr(mergeable="UNKNOWN", labels=frozenset({pu.LABEL}))))

    def test_a_label_on_a_mergeable_pr_is_removed(self) -> None:
        self.assertEqual(pu.decide(_pr(labels=frozenset({pu.LABEL}))), "unlabel")

    def test_a_pr_not_opened_by_the_agent_is_never_touched(self) -> None:
        # Dependabot rebases its own PR when it conflicts.
        for author in ("dependabot", "islomar", "chb-factory-agent-fake", "", None):
            with self.subTest(author=author):
                self.assertIsNone(pu.decide(_pr(author=author, mergeable="CONFLICTING")))
                self.assertIsNone(pu.decide(_pr(author=author, labels=frozenset({pu.LABEL}))))

    def test_a_pr_not_into_main_is_never_touched(self) -> None:
        self.assertIsNone(pu.decide(_pr(base="CHB-1-parent", mergeable="CONFLICTING")))

    def test_a_pr_from_a_fork_is_never_touched(self) -> None:
        self.assertIsNone(pu.decide(_pr(cross_repository=True, mergeable="CONFLICTING")))


def _node(**changes: object) -> dict:
    node: dict = {
        "number": 7,
        "author": {"login": "chb-factory-agent", "__typename": "Bot"},
        "baseRefName": "main",
        "isCrossRepository": False,
        "mergeable": "MERGEABLE",
        "labels": {"nodes": [{"name": "x"}]},
    }
    node.update(changes)
    return node


def _answer(*nodes: dict) -> dict:
    return {"data": {"repository": {"pullRequests": {"nodes": list(nodes)}}}}


class ToPrTest(unittest.TestCase):
    def test_reads_the_fields_the_decision_needs(self) -> None:
        self.assertEqual(pu.to_pr(_node(labels=LABELLED)), _pr(labels=frozenset({"needs-rebase"})))

    def test_a_missing_author_is_not_the_agent(self) -> None:
        self.assertIsNone(pu.to_pr(_node(author=None)).author)

    def test_a_user_with_the_agent_name_is_not_the_agent(self) -> None:
        # The agent is a GitHub App: its GraphQL type is Bot. A user cannot take the login "chb-factory-agent".
        user = {"login": "chb-factory-agent", "__typename": "User"}
        self.assertIsNone(pu.decide(pu.to_pr(_node(author=user, mergeable="CONFLICTING"))))


class FakeGh:
    """Answers `gh api` calls; records them. Each read of the open PRs takes the next answer; the last one repeats."""

    def __init__(self, *reads: list[dict], fail: dict[str, Exception] | None = None) -> None:
        self.reads, self.fail = list(reads), fail or {}
        self.calls: list[str] = []

    def __call__(self, args: list[str]) -> object:
        text = " ".join(args)
        self.calls.append(text)
        for needle, error in self.fail.items():
            if needle in text:
                raise error
        if "pullRequests(" in text:
            return _answer(*(self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]))
        return {}

    def writes(self) -> list[str]:
        return [call for call in self.calls if "pullRequests(" not in call]


def _run(gh: FakeGh) -> tuple[int, str, list[float]]:
    out = io.StringIO()
    slept: list[float] = []
    with contextlib.redirect_stdout(out):
        code = pu.run(REPO, gh, sleep=slept.append)
    return code, out.getvalue(), slept


class RunTest(unittest.TestCase):
    def test_labels_a_conflicting_pr(self) -> None:
        gh = FakeGh([_node(mergeable="CONFLICTING")])

        code, out, _ = _run(gh)

        self.assertEqual(code, 0)
        self.assertEqual(gh.writes(), ["api -X POST repos/owner/repo/issues/7/labels -f labels[]=needs-rebase"])
        self.assertIn("#7: conflicts with main", out)

    def test_removes_a_stale_label(self) -> None:
        gh = FakeGh([_node(labels=LABELLED)])

        _run(gh)

        self.assertEqual(gh.writes(), ["api -X DELETE repos/owner/repo/issues/7/labels/needs-rebase"])

    def test_writes_nothing_when_no_agent_pr_conflicts(self) -> None:
        gh = FakeGh(
            [
                _node(number=1),
                _node(number=2, author=HUMAN, mergeable="CONFLICTING"),
                _node(number=3, author=DEPENDABOT),
                _node(number=4, author=DEPENDABOT, mergeable="CONFLICTING"),
                _node(number=5, mergeable="UNKNOWN"),
            ]
        )

        code, out, _ = _run(gh)

        self.assertEqual(code, 0)
        self.assertEqual(gh.writes(), [])
        self.assertEqual(out.splitlines(), ["#1: left alone (MERGEABLE)", "#5: left alone (UNKNOWN)"])

    def test_an_error_goes_on_with_the_next_pr_and_fails_the_run(self) -> None:
        nodes = [_node(number=1, mergeable="CONFLICTING"), _node(number=2, mergeable="CONFLICTING")]
        gh = FakeGh(nodes, fail={"issues/1/": pu.GhError("HTTP 403")})

        code, out, _ = _run(gh)

        self.assertEqual(code, 1)
        self.assertEqual(len(gh.writes()), 2)
        self.assertIn("::error::#1: HTTP 403", out)
        self.assertIn("#2: conflicts with main", out)

    def test_a_failed_read_fails_the_run(self) -> None:
        code, _, _ = _run(FakeGh([], fail={"pullRequests(": pu.GhError("HTTP 502")}))

        self.assertEqual(code, 1)

    def test_mergeable_unknown_is_read_again_before_deciding(self) -> None:
        gh = FakeGh([_node(mergeable="UNKNOWN")], [_node(mergeable="CONFLICTING")])

        code, _, slept = _run(gh)

        self.assertEqual(code, 0)
        self.assertEqual(len(slept), 1)
        self.assertEqual(len(gh.writes()), 1)


class MainTest(unittest.TestCase):
    def test_refuses_a_repository_that_is_not_owner_slash_name(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pu.main(["--repo", "not a repo"]), 2)


if __name__ == "__main__":
    unittest.main()
