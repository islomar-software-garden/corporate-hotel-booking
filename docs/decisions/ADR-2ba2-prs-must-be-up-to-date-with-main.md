<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->
**Table of Contents** *generated with [DocToc](https://github.com/thlorenz/doctoc)*

- [ADR-2ba2: A PR merges only when it contains the latest main](#adr-2ba2-a-pr-merges-only-when-it-contains-the-latest-main)
  - [Context](#context)
  - [Decision](#decision)
  - [Consequences](#consequences)

<!-- END doctoc generated TOC please keep comment here to allow auto update -->

# ADR-2ba2: A PR merges only when it contains the latest main

> Amended 2026-12-01 ([CHB-222](https://islomar.atlassian.net/browse/CHB-222)): `main` merges through a merge queue, live since 2026-12-02. A PR no longer needs to be up to date with `main`;
> the queue builds it on the latest `main` and merges only if the required checks pass there. `strict_required_status_checks_policy` is `false`.
> The rebase logic is gone ([CHB-222](https://islomar.atlassian.net/browse/CHB-222), step C5): [`factory/pr_updates.py`](../../factory/pr_updates.py) only labels agent PRs that conflict with `main`. The text below is the decision as made on 2026-11-13.

- Status: accepted
- Date: 2026-11-13
- Amended 2026-12-01 ([CHB-237](https://islomar.atlassian.net/browse/CHB-237)): the "Unverified" consequence is settled. Dependabot refuses `@dependabot rebase` from the agent App
  ("only users with push access", 6 times on [#176](https://github.com/islomar-software-garden/corporate-hotel-booking/pull/176) from 2026-11-25). A Dependabot PR behind `main` waited for the human's comment until [CHB-222](https://islomar.atlassian.net/browse/CHB-222)'s merge queue.

## Context

On 2026-11-10 PR [#105](https://github.com/islomar-software-garden/corporate-hotel-booking/pull/105) and PR [#106](https://github.com/islomar-software-garden/corporate-hotel-booking/pull/106) merged two minutes apart.
Each passed its checks against an older `main`. Together they broke CI on `main`.
The `main` ruleset had `strict_required_status_checks_policy = false`, set as a CI cost guard ([CHB-56](https://islomar.atlassian.net/browse/CHB-56)).
The human decided on 2026-11-11: a branch is rebased on the latest `main` before its tests count, and no branch that misses commits from `main` merges.

## Decision

- The `main` ruleset sets `strict_required_status_checks_policy = true` ([`infra/github/ruleset.tf`](../../infra/github/ruleset.tf)).
  [`infra/github/tests/guards.tftest.hcl`](../../infra/github/tests/guards.tftest.hcl) fails the plan if it goes back to false.
- [`factory/pr_updates.py`](../../factory/pr_updates.py) rebases every agent PR that is behind `main` and mergeable, approved or not.
  The rebase dismisses an approval (`dismiss_stale_reviews_on_push`). The human approves the new head.
- For a Dependabot PR behind `main`, the agent App comments `@dependabot rebase`.
  Only Dependabot can push to its branches (`dependabot-branches` ruleset, [ADR-ebe6](ADR-ebe6-unattended-dependency-updates.md)).
- The agent does not skip the rebase to save CI minutes. [CHB-56](https://islomar.atlassian.net/browse/CHB-56) keeps the other cost guards (path filters, cancelled superseded runs).

## Consequences

- Each merge to `main` makes every other open PR rebase and run its required checks again.
  With N open PRs, a merge costs up to N-1 check runs. The cost grows with the number of open PRs, so keep few PRs open.
- Each rebase of an approved PR needs a new human approval. A PR waits for it while `main` moves.
- A human approval and an auto-merge race with the next merge to `main`: the later PR is rebased and waits again.
- Unverified: that Dependabot answers a `@dependabot rebase` comment made by the agent App. If it does not, the Dependabot PR stays behind and the human comments by hand.
- Human step: apply [`infra/github`](../../infra/github/) after the merge (`make infra-plan`, then `make infra-apply`). Until then the old rule is in force.
