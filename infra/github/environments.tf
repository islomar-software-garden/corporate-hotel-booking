# Deployment environments. Each one admits jobs from the main branch only (CHB-87), except terraform-plan (below).
#
# A same-repository branch can add a `pull_request` workflow, and that branch copy runs with
# repository secrets. Environment secrets limited to main never reach it: a `pull_request` job
# runs on refs/pull/N/merge. `workflow_run` jobs run on the default branch, so review.yml and
# deploy.yml are admitted.
#
# agent-pr-updates holds the agent App key for .github/workflows/pr-updates.yml (CHB-172): the job
# runs on `push` to main, so GITHUB_REF is main and the environment admits it.
#
# Secret values never go into Terraform. The human sets environment secrets by hand.

locals {
  environments = ["production", "reviewer", "agent-pr-updates"]
}

# Created by hand for deploy.yml (no protection rules, any branch).
import {
  to = github_repository_environment.this["production"]
  id = "${local.repository}:production"
}

resource "github_repository_environment" "this" {
  for_each    = toset(local.environments)
  repository  = local.repository
  environment = each.value

  # Admins (the human) cannot bypass the protection rules either (CHB-96).
  can_admins_bypass   = false
  prevent_self_review = false

  deployment_branch_policy {
    protected_branches     = false
    custom_branch_policies = true
  }
}

resource "github_repository_environment_deployment_policy" "main" {
  for_each       = github_repository_environment.this
  repository     = local.repository
  environment    = each.value.environment
  branch_pattern = "main"
}

# The Terraform plan of a pull request (CHB-175, ADR-3c1f). The planner reads the Terraform state, which holds
# private values, and a pull request runs its own copy of the workflow. So each run needs the human's approval.
#
# No branch policy: the job runs on refs/pull/N/merge, which a main-only policy refuses. The approval is the protection.
# The environment must exist before a workflow names it: GitHub creates a missing one with no protection.
resource "github_repository_environment" "terraform_plan" {
  repository  = local.repository
  environment = "terraform-plan"

  can_admins_bypass = false
  # A run that the human started cannot be approved by the human. Agent and Dependabot pushes start the runs.
  prevent_self_review = true

  reviewers {
    users = [966013] # the human's GitHub user ID, which a change of login keeps
  }
}

# The apply of infra/gcp on main (CHB-251, CHB-252). The applier credential (infra/gcp/applier.tf) trusts only tokens of this
# environment on main, so every apply needs the human's approval. Main only: a pull request cannot enter it.
# Self-review is allowed: the human's own merges start runs too, and the human is the only reviewer.
resource "github_repository_environment" "infra_apply" {
  repository  = local.repository
  environment = "infra-apply"

  can_admins_bypass   = false
  prevent_self_review = false

  reviewers {
    users = [966013] # the human's GitHub user ID, which a change of login keeps
  }

  deployment_branch_policy {
    protected_branches     = false
    custom_branch_policies = true
  }
}

resource "github_repository_environment_deployment_policy" "infra_apply_main" {
  repository     = local.repository
  environment    = github_repository_environment.infra_apply.environment
  branch_pattern = "main"
}
