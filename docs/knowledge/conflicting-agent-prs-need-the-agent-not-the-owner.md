<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->
**Table of Contents** *generated with [DocToc](https://github.com/thlorenz/doctoc)*

- [A conflicting PR runs no checks, and the human's "Update branch" voids the human's approval](#a-conflicting-pr-runs-no-checks-and-the-humans-update-branch-voids-the-humans-approval)
  - [A conflicting PR runs no `pull_request` workflow](#a-conflicting-pr-runs-no-pull_request-workflow)
  - [The human's "Update branch" makes the human the last pusher](#the-humans-update-branch-makes-the-human-the-last-pusher)
  - [What the repository does](#what-the-repository-does)

<!-- END doctoc generated TOC please keep comment here to allow auto update -->

# A conflicting PR runs no checks, and the human's "Update branch" voids the human's approval

Found on 2026-11-10 ([CHB-172](https://islomar.atlassian.net/browse/CHB-172)).
Two GitHub behaviors made agent PRs wait on the human for no reason.

## A conflicting PR runs no `pull_request` workflow

GitHub builds the `pull_request` merge commit from the head and `main`.
With a merge conflict there is no merge commit, so no `pull_request` workflow starts.
PR [#100](https://github.com/islomar-software-garden/corporate-hotel-booking/pull/100) showed this on 2026-11-10: its checks page listed only CodeQL, green.
CodeQL runs on the head commit. `backend`, `frontend` and `e2e` never ran.

A green checks page on a conflicting PR proves nothing.
Look for the "This branch has conflicts" banner and the `needs-rebase` label first.

## The human's "Update branch" makes the human the last pusher

The `main` ruleset sets `require_last_push_approval` ([`infra/github/ruleset.tf`](../../infra/github/ruleset.tf)).
The approval of the last push must come from someone other than the person who pushed.
The "Update branch" button pushes as the clicking user.
After the human clicks it, the human is the last pusher, and the human's own approval no longer counts.
PR [#102](https://github.com/islomar-software-garden/corporate-hotel-booking/pull/102) stayed blocked on 2026-11-10 after four human approvals for this reason.

A push by the agent App leaves the human free to approve ([ADR-d7b7](../decisions/ADR-d7b7-agent-github-identity.md)).

## What the repository does

- A PR behind `main` needs no update. The merge queue tests it on the latest `main` ([ADR-2ba2](../decisions/ADR-2ba2-prs-must-be-up-to-date-with-main.md)).
- [`.github/workflows/pr-updates.yml`](../../.github/workflows/pr-updates.yml) runs on every push to `main` as the agent App and looks for conflicts.
  The decision logic is [`factory/pr_updates.py`](../../factory/pr_updates.py).
- A conflicting agent PR gets the label `needs-rebase`.
  The SessionStart sweep ([`factory/hooks/validating_sweep.py`](../../factory/hooks/validating_sweep.py)) lists these PRs as "resolve first".
  The agent rebases them locally, pushes through [`factory/bin/as-agent`](../../factory/bin/as-agent) and removes the label.
- The human does not click "Update branch" on an agent PR.
  If one has to be updated by hand, ask the agent.
