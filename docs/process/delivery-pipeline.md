<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->
**Table of Contents** *generated with [DocToc](https://github.com/thlorenz/doctoc)*

- [Delivery pipeline](#delivery-pipeline)
  - [Workflows and triggers](#workflows-and-triggers)
  - [Terraform changes](#terraform-changes)
  - [Security scan of production](#security-scan-of-production)
  - [Why two workflows chain through workflow_run](#why-two-workflows-chain-through-workflow_run)
  - [Required checks](#required-checks)

<!-- END doctoc generated TOC please keep comment here to allow auto update -->

# Delivery pipeline

How a pull request becomes a deploy: the GitHub Actions workflows in [`.github/workflows/`](../../.github/workflows/), what starts each one, and which checks block a merge.
The workflow files hold the details in their comments. This page is the map.

## Workflows and triggers

```mermaid
flowchart TD
    pr(["pull_request"])
    prr(["pull_request_review"])
    push(["push to main"])

    ci["ci.yml (CI)<br/>changes, then backend and frontend, then e2e"]
    rt["review-trigger.yml (Review trigger)<br/>no permissions, no secrets"]
    rv["review.yml (Review)<br/>resolve, then score-pr"]
    sc["supply-chain.yml (Supply chain)"]
    dam["dependabot-auto-merge.yml<br/>classify-dependabot-update"]
    gate{"Required checks<br/>backend, frontend, e2e, supply-chain, triage, dependency-review<br/>and code-owner review on CODEOWNERS paths"}
    asagent["as-agent gh pr create"]
    queue["Merge queue (merge_group)<br/>ci.yml again on the latest main"]
    merge["Squash merge into main"]
    cimain["ci.yml on main<br/>every job"]
    deploy["deploy.yml (Deploy)<br/>gate, then deploy, then smoke, then record and zap"]
    tfplan["terraform-plan.yml (Terraform plan)<br/>plan after the human's approval, comment on the PR"]
    infra["infra-apply.yml (Infra apply)<br/>plan, then apply after the human's approval"]
    run[("Cloud Run service chb")]

    pr --> ci
    pr --> rt
    pr --> sc
    prr --> sc
    pr -- "infra/gcp changed" --> tfplan
    pr -- "Dependabot PRs only" --> dam
    rt -- "workflow_run, file taken from main" --> rv
    rv -. "check review, shadow mode, not required" .-> merge
    dam -. "enables auto-merge on safe updates" .-> queue
    asagent -. "enables auto-merge on agent PRs" .-> queue
    ci --> gate
    sc --> gate
    gate -- "all pass" --> queue
    queue -- "all pass" --> merge
    merge --> push
    push --> cimain
    cimain -- "workflow_run, CI succeeded on a push" --> deploy
    push -- "infra/gcp changed" --> infra
    infra -- "workflow_run, apply succeeded: deploy the head of main" --> deploy
    infra -. "infra/gcp of the commit not applied yet: the gate fails" .-> deploy
    deploy --> run
```

- `ci.yml`: no change reaches `main` unless lint, types and tests pass.
  A text fix should not wait several minutes for tests it cannot break, so a docs-only pull request skips `backend`, `frontend` and `e2e`
  ([CHB-117](https://islomar.atlassian.net/browse/CHB-117), [`factory/review/docs_list.py`](../../factory/review/docs_list.py)). A push to `main` always runs every job.
- `review.yml`: the human reads every agent diff today, and that does not scale.
  The goal is a scored review the human can trust, so safe pull requests can later merge without a person.
  It scores each pull request against the [CHB-40](https://islomar.atlassian.net/browse/CHB-40) rubric and posts a comment the human reacts to.
  Until those reactions show the scores can be trusted, it blocks nothing (shadow mode). It skips Dependabot and docs-only pull requests.
  See [ADR-ea8c](../decisions/ADR-ea8c-automated-pr-review.md).
- `supply-chain.yml`: keeps a malicious or broken dependency out of production.
  Attackers often publish a bad version that is caught within days, so new versions wait out a release age.
  A change to a manifest, lockfile, image or runtime pin passes only when every commit is Dependabot's, or the human approved it.
  That lets safe Dependabot updates merge without a person, and makes a hand-made dependency change wait for the human.
  See [ADR-ebe6](../decisions/ADR-ebe6-unattended-dependency-updates.md).
- `terraform-plan.yml`: the human sees what an [`infra/gcp`](../../infra/gcp/) change will do before it merges.
  It plans with a read-only identity after the human's approval and comments the result on the pull request. It is not a required check.
  See [Terraform changes](#terraform-changes).
- `infra-apply.yml`: a merged [`infra/gcp`](../../infra/gcp/) change reaches Google Cloud only after the human approves the apply ([CHB-252](https://islomar.atlassian.net/browse/CHB-252), [ADR-48ca](../decisions/ADR-48ca-ci-applies-infra-gcp-behind-approval.md)).
- `deploy.yml`: merged is not done.
  Its `gate` job deploys a commit only when [`infra/gcp`](../../infra/gcp/) at that commit equals [`infra/gcp`](../../infra/gcp/) at the latest successful `infra-apply` deployment
  ([CHB-253](https://islomar.atlassian.net/browse/CHB-253), [`scripts/deploy_gate.py`](../../scripts/deploy_gate.py)). Otherwise it fails at once and names the apply to approve.
  A commit with no infra change also waits for an earlier infra change that is not applied, because it carries that change's code.
  When an "Infra apply" run succeeds, `deploy.yml` starts again and deploys the head of `main`, so the held-back code ships with no re-run by hand.
  The smoke job proves that the live app runs the new commit and works, by checking `/api/health` and running Playwright against the live URL.
  The record job writes when each release happened and what it carried, so delivery speed and failure rate can be measured
  ([CHB-74](https://islomar.atlassian.net/browse/CHB-74)). See [ADR-d5e6](../decisions/ADR-d5e6-deploy-on-cloud-run.md).
  The zap job looks for weak HTTP security settings in production. See [Security scan of production](#security-scan-of-production).

## Terraform changes

A pull request that changes [`infra/gcp`](../../infra/gcp/) asks for the human's approval twice: once to plan it, once to apply it after the merge.
Both approvals are GitHub environment reviews: a job waits with the button "Review deployments" until the human approves it.
The details, commands and limits are in [`infra/README.md`](../../infra/README.md); the reasons are in [ADR-3c1f](../decisions/ADR-3c1f-read-only-planner-for-pull-requests.md) and [ADR-48ca](../decisions/ADR-48ca-ci-applies-infra-gcp-behind-approval.md).

```mermaid
sequenceDiagram
    autonumber
    actor author as Agent or human
    actor human as Human
    participant pr as Pull request
    participant plan as terraform-plan.yml
    participant apply as infra-apply.yml
    participant deploy as deploy.yml
    participant gcp as Google Cloud

    author->>pr: push a change to infra/gcp
    pr->>plan: pull_request run, waits in environment terraform-plan
    human->>plan: approve in the PR's Checks tab ("Review deployments")
    plan->>gcp: plan as github-planner, read-only
    plan->>pr: one comment: counts, resource addresses, actions
    human->>pr: code-owner review of infra/
    pr->>pr: required checks pass, merge queue, squash merge
    pr->>apply: push to main changes infra/gcp
    apply->>gcp: plan main, read-only, no approval
    apply->>pr: plain-words summary on the merged PR
    pr->>deploy: CI succeeded on main
    deploy->>deploy: gate fails: infra/gcp of this commit is not applied
    human->>apply: approve the apply job in the run ("Review deployments")
    apply->>gcp: plan again as github-applier, apply only if equal to the approved plan
    apply->>deploy: apply succeeded: deploy the head of main
    deploy->>gcp: deploy, smoke test
```

| Step | Where the human looks | What the human does |
|---|---|---|
| Plan of a pull request | The pull request: Checks tab, run of "Terraform plan" | Approve the run. Read the plan comment, which each later push updates after a new approval. |
| Review | The pull request: Files changed | Approve: [`infra/`](../../infra/) is a code-owned path. |
| Apply after the merge | The merged pull request: the "Infra apply" comment, then the run in the Actions tab | Read the summary. Approve the `apply` job if it matches the pull request. |
| Refused apply | The log of the `apply` job | A delete, a replace or a budget change is refused. Run the local command the log prints, with `ALLOW_DESTROY`, then re-run the job ([`infra/README.md`](../../infra/README.md#use)). |
| Change to [`infra/github`](../../infra/github/) | Nothing in CI | Apply it locally after the merge: `make infra-plan`, then `make infra-apply` on an up-to-date `main`. |

How the human learns that a run waits: GitHub's notification to the environment's reviewer and the comment on the pull request.
A Telegram message for a waiting or failed apply ([CHB-255](https://islomar.atlassian.net/browse/CHB-255)) and a reminder for a merged [`infra/github`](../../infra/github/) change ([CHB-254](https://islomar.atlassian.net/browse/CHB-254)) are planned, not built.

## Security scan of production

After the smoke tests pass, the `zap` job of [`deploy.yml`](../../.github/workflows/deploy.yml) runs an OWASP ZAP baseline scan of the live app ([CHB-25](https://islomar.atlassian.net/browse/CHB-25)).
The scan is passive: it crawls the public app for about a minute and reads the responses, for example headers, cookies and cache rules.
It sends no attack requests and uses no credentials.
ZAP runs from the official image `ghcr.io/zaproxy/zaproxy:stable`, pinned by digest. Dependabot does not update that digest.

[`.zap/rules.tsv`](../../.zap/rules.tsv) lists the alerts that may appear, each with an action (IGNORE, WARN or FAIL) and a reason.
[`scripts/zap_alerts.py`](../../scripts/zap_alerts.py) fails the job when an alert is not listed or is listed as FAIL, and writes a table of every alert to the run summary.
The HTML and JSON reports are kept as the run artifact `zap-baseline-report` for 14 days.
To accept a new alert, add a line with its rule id and a reason. To fix one, remove its line in the pull request that fixes it,
as [CHB-263](https://islomar.atlassian.net/browse/CHB-263) will for the missing Permissions-Policy and Cross-Origin headers.

The scan never blocks or rolls back a deploy: the deploy is done when it runs, and a header warning should not stop an urgent fix.
Limit: a failed scan notifies no one. It shows only in the Actions run.

## Why two workflows chain through workflow_run

The goal: code on a pull request branch never reaches a secret or the production credentials, even when the agent wrote that branch.
A `pull_request` workflow runs the copy of the file on the pull request's branch. A branch could edit it to read secrets.
A `workflow_run` workflow always runs the copy on `main`, so a branch cannot change it until the edit merges.

- Review: `review-trigger.yml` runs on the branch with no permissions and no secrets. Its completed run starts `review.yml` from `main`, which holds the reviewer secrets ([CHB-93](https://islomar.atlassian.net/browse/CHB-93)).
- Deploy: `deploy.yml` starts when CI completes on `main`, and runs only when that run succeeded on a push. Google Cloud trusts GitHub only for `refs/heads/main` ([ADR-d7b7](../decisions/ADR-d7b7-agent-github-identity.md)).
  The `workflow_run` branch filter matches a ref's short name, so a pushed tag named `main` passes it too ([CHB-173](https://islomar.atlassian.net/browse/CHB-173)).
  Its first job, `gate`, holds no credentials. It requires the run of [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) and a commit on `main`, with [`scripts/check_deploy_commit.py`](../../scripts/check_deploy_commit.py) taken from `main`.
  Every other job needs it. The `branch-named-tags` ruleset ([`infra/github/ruleset.tf`](../../infra/github/ruleset.tf)) lets only the human create a tag named `main`.

## Required checks

Every merge into `main` deploys to production, so the merge is the last point where a person or a check can stop a bad change.
The `main` ruleset ([`infra/github/ruleset.tf`](../../infra/github/ruleset.tf), list in [`infra/github/repository.tf`](../../infra/github/repository.tf)) requires `backend`, `frontend`, `e2e`, `supply-chain`, `triage` and `dependency-review`.
The `triage` check (`triage.yml`, `triage-rerun.yml`, [CHB-60](https://islomar.atlassian.net/browse/CHB-60)) fails while the latest review has findings and the agent has not posted its triage of them.
The `dependency-review` check (`dependency-review.yml`, [CHB-188](https://islomar.atlassian.net/browse/CHB-188), required since [CHB-214](https://islomar.atlassian.net/browse/CHB-214)) fails a pull request that adds a dependency with a known vulnerability of severity high or above.
The ruleset also requires the human's review on the paths in [`.github/CODEOWNERS`](../../.github/CODEOWNERS): the files that steer the agents, the pipeline and the infrastructure.
A change there changes the rules every later change runs under.
The `review` check is not required yet: it runs in shadow mode until stage 1 of [ADR-ea8c](../decisions/ADR-ea8c-automated-pr-review.md) ends.

Since 2026-12-02 every merge goes through a merge queue ([CHB-222](https://islomar.atlassian.net/browse/CHB-222), [`infra/github/ruleset.tf`](../../infra/github/ruleset.tf)).
The queue builds each pull request on the latest `main`, so a pull request behind `main` needs no rebase. On `merge_group`, `backend`, `frontend` and `e2e` run again on that build.
`supply-chain` and `triage` pass there only if the queued pull request's own check passed ([`scripts/check_queued_pr.py`](../../scripts/check_queued_pr.py), [CHB-224](https://islomar.atlassian.net/browse/CHB-224)).
`dependency-review` reports the pass it got on the pull request ([CHB-219](https://islomar.atlassian.net/browse/CHB-219)).
