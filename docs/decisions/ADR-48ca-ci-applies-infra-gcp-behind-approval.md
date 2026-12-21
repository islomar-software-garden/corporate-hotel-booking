<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->
**Table of Contents** *generated with [DocToc](https://github.com/thlorenz/doctoc)*

- [ADR-48ca: CI applies infra/gcp on main behind the human's approval](#adr-48ca-ci-applies-infragcp-on-main-behind-the-humans-approval)
  - [Context](#context)
  - [Decision](#decision)
  - [Alternatives rejected](#alternatives-rejected)
  - [Consequences](#consequences)

<!-- END doctoc generated TOC please keep comment here to allow auto update -->

# ADR-48ca: CI applies infra/gcp on main behind the human's approval

- Status: accepted
- Date: 2026-12-08
- Tickets: [CHB-251](https://islomar.atlassian.net/browse/CHB-251) (credential and environment), [CHB-252](https://islomar.atlassian.net/browse/CHB-252) (apply job), [CHB-253](https://islomar.atlassian.net/browse/CHB-253) (deploy gate), [CHB-254](https://islomar.atlassian.net/browse/CHB-254) ([`infra/github`](../../infra/github/) reminder), [CHB-255](https://islomar.atlassian.net/browse/CHB-255) (Telegram).
- Amends: [ADR-aae8](ADR-aae8-infrastructure-as-code-with-terraform.md) (stage 2 of the rollout starts), [ADR-3c1f](ADR-3c1f-read-only-planner-for-pull-requests.md) (a second CI identity, this one with write access).
- Amended 2026-12-08 ([CHB-252](https://islomar.atlassian.net/browse/CHB-252)): the planner's provider trusts `pull_request` runs in `terraform-plan` only, so step 1 cannot use it on `main`.
  A second provider in the planner pool, `github-main-plan`, trusts `push` runs on `main` of [`.github/workflows/infra-apply.yml`](../../.github/workflows/infra-apply.yml) only (`assertion.workflow_ref`).
  It leads to the read-only planner and needs no approval. The applier's condition also requires that `workflow_ref`, so no other workflow on `main` gets its token by naming `infra-apply`.
  `workflow_ref` names the repository: a transfer stops the CI apply until `guards.tf` and `infra_apply_workflow_ref` change. It fails closed.
  A run superseded by a newer infra commit fails, so a successful `infra-apply` deployment always means its commit's [`infra/gcp`](../../infra/gcp/) is live.

## Context

After a merge that changes [`infra/gcp`](../../infra/gcp/), the human pulls `main` and runs `make infra-plan` and `make infra-apply` in a terminal.
Nothing in the pipeline shows that step. An apply can be forgotten, and `main` then differs from Google Cloud.
`deploy.yml` deploys every merge at once, so the app can reach production before the infrastructure it needs.

[ADR-aae8](ADR-aae8-infrastructure-as-code-with-terraform.md) planned stage 2: "CI applies only after the agent has its own GitHub identity, the `main` ruleset exists, CODEOWNERS covers [`infra/`](../../infra/), and a protected environment gates the apply."
The first three exist ([ADR-d7b7](ADR-d7b7-agent-github-identity.md), [`infra/github/ruleset.tf`](../../infra/github/ruleset.tf), [`.github/CODEOWNERS`](../../.github/CODEOWNERS)). This ADR adds the fourth.

The human and the agent agreed this design on 2026-12-08, in a question-and-answer session (Q1 to Q14).

## Decision

- CI applies [`infra/gcp`](../../infra/gcp/) on `main`, after the merge, for commits that change `infra/gcp/**`.
- The apply runs in the GitHub environment `infra-apply`: the human is its only reviewer, it admits `main` only, and nobody can bypass it ([`infra/github/environments.tf`](../../infra/github/environments.tf)).
- The credential is the service account `github-applier` ([`infra/gcp/applier.tf`](../../infra/gcp/applier.tf)).
  - It has a Workload Identity pool of its own, `github-apply`. The condition is the repository ID, `refs/heads/main` and `assertion.environment=='infra-apply'`.
    A binding in the `github` pool would let every workflow on `main` log in as the applier, because the deployer's provider admits any run on `main`.
  - Its roles are exactly the ones the [`infra/gcp`](../../infra/gcp/) resources need, and never `roles/owner` or `roles/editor`. [`infra/gcp/guards.tf`](../../infra/gcp/guards.tf) pins the list and the condition.
  - It has no role on the billing account. It reads the budget with `roles/viewer` on the project, as the planner does, and a change of `google_billing_budget` stays a local apply by the human.
- The flow ([CHB-252](https://islomar.atlassian.net/browse/CHB-252)):
  1. A job with no approval plans `main` read-only as the planner.
     It writes the plain-words summary ([`scripts/plan_summary.py`](../../scripts/plan_summary.py)) to the run summary and as a comment on the merged PR.
  2. The apply job waits for the human in `infra-apply`.
     After the approval, it plans again as the applier, and applies only if the addresses and actions equal those of step 1.
     The plan file never leaves its job: this repository is public and a plan holds secrets ([ADR-3c1f](ADR-3c1f-read-only-planner-for-pull-requests.md)).
  3. A delete, a replace or a budget change is refused in CI. The job prints the local command with `ALLOW_DESTROY` ([`scripts/infra_guard.py`](../../scripts/infra_guard.py)).
     After the human applies it locally, a re-run of the job finds nothing to do and passes.
  4. A run ends without applying when a newer commit on `main` changed [`infra/gcp`](../../infra/gcp/). Applying an older commit would undo the newer one.
- The deploy gate ([CHB-253](https://islomar.atlassian.net/browse/CHB-253)): a deploy runs only when [`infra/gcp`](../../infra/gcp/) at its commit equals [`infra/gcp`](../../infra/gcp/) at the latest successful `infra-apply` deployment.
  `main` is one line of commits. A later commit with no infra change carries the app code of an earlier one, so it waits for that earlier apply too.
- The order is always apply, then deploy. A change that needs the app deployed first is split into two pull requests (expand, then contract).
- [`infra/github`](../../infra/github/) stays a local apply. Its applier would need admin rights on the repository and could weaken the `main` ruleset that guards it.
  A merged change of [`infra/github`](../../infra/github/) gets a reminder with the exact command ([CHB-254](https://islomar.atlassian.net/browse/CHB-254), planned, not built yet).
- The human hears about a waiting or failed apply through GitHub's email and the PR comment.
  A Telegram bot used only by CI will add a message ([CHB-255](https://islomar.atlassian.net/browse/CHB-255), planned, not built yet).

## Alternatives rejected

- Keep the apply local and make the pipeline only wait for it: the strong credential stays off GitHub, but the step stays manual and invisible.
- Apply on the pull request before the merge: production would change from unreviewed code, and a closed PR would leave its change applied.
- Bind the applier in the `github` pool: every workflow on `main`, `deploy.yml` included, could log in as it.
- Reuse the deployer: every deploy could change IAM.
- Approve deletes in CI: one click could delete the state bucket or a login rule. The local apply with `ALLOW_DESTROY` stays.
- Apply [`infra/github`](../../infra/github/) in CI: its credential could remove the protections of `main` and of `infra-apply` itself.

## Consequences

- `github-applier` can change IAM, so it can grant itself more. The controls are the human's approval of every run, the environment that admits `main` only, and the condition that trusts only that environment.
- The human applies the change that creates the applier ([CHB-251](https://islomar.atlassian.net/browse/CHB-251)) locally: CI cannot create its own credential.
- Every infra change asks the human for one approval. A pending approval stops every later deploy until it is approved or rejected.
- Until [CHB-252](https://islomar.atlassian.net/browse/CHB-252) merges, the human applies as before ([`infra/README.md`](../../infra/README.md)).
