# Read-only identity for `terraform plan` in pull requests (CHB-81, ADR-3c1f).
# CHB-13 uses it (.github/workflows/terraform-plan.yml). It cannot change anything: guards.tf fails the plan when it holds a role outside
# a read-only allowlist.

# A separate pool, not a second provider in the `github` pool. The deployer binding
# (identities.tf) trusts `attribute.repository_id` of the whole `github` pool. A provider with the
# same mapping in that pool would let pull_request runs impersonate the deployer.
resource "google_iam_workload_identity_pool" "github_pr" {
  workload_identity_pool_id = var.planner_pool_id
  display_name              = "GitHub Actions pull requests"

  lifecycle {
    prevent_destroy = true
  }
}

# Only `pull_request` runs of this repository, in the GitHub environment `terraform-plan` (CHB-175). The human approves each run of
# that environment (infra/github/environments.tf), so a workflow written on a branch cannot read the state unseen.
# Runs from a fork get no OIDC token from GitHub.
resource "google_iam_workload_identity_pool_provider" "github_pr" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github_pr.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-pr"
  attribute_condition                = "assertion.repository_id=='${var.github_repository_id}' && assertion.event_name=='${var.planner_event_name}' && assertion.environment=='${var.planner_environment}'"
  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.repository"    = "assertion.repository"
    "attribute.repository_id" = "assertion.repository_id"
    "attribute.ref"           = "assertion.ref"
  }

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }

  lifecycle {
    prevent_destroy = true
  }
}

# The plan of main before the human approves the apply (CHB-252, ADR-48ca): `push` runs on main of
# infra-apply.yml only, pinned by `workflow_ref`. Read-only like the pull request plan, and with no
# approval: the human approves the apply job, after reading this plan. The binding below trusts the
# whole pool, so this provider also leads to the planner and nothing else.
resource "google_iam_workload_identity_pool_provider" "github_main_plan" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github_pr.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-main-plan"
  attribute_condition                = "assertion.repository_id=='${var.github_repository_id}' && assertion.ref=='refs/heads/main' && assertion.event_name=='${var.planner_main_event_name}' && assertion.workflow_ref=='${var.infra_apply_workflow_ref}'"
  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.repository"    = "assertion.repository"
    "attribute.repository_id" = "assertion.repository_id"
    "attribute.ref"           = "assertion.ref"
  }

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_service_account" "planner" {
  account_id   = "github-planner"
  display_name = "GitHub Actions planner (read-only)"

  lifecycle {
    prevent_destroy = true
  }
}

# Trust by repository ID, which a transfer keeps (CHB-220, CHB-221). The name-based binding is gone (CHB-223).
resource "google_service_account_iam_member" "github_pr_impersonates_planner_by_id" {
  service_account_id = google_service_account.planner.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_pr.name}/attribute.repository_id/${var.github_repository_id}"
}

locals {
  # Every role the planner holds. Add one only if it is in `local.planner_role_allowlist` (guards.tf).
  # viewer reads resources. securityReviewer reads IAM policies, which the refresh of the
  # `*_iam_member` resources needs. serviceUsageConsumer grants serviceusage.services.use: the provider
  # bills API calls to the project (`user_project_override`, providers.tf), and every call of the plan needs it.
  planner_project_roles = var.planner_project_roles
  # Reads the state file. `plan -lock=false` takes no lock, so it needs no write access.
  planner_state_roles = var.planner_state_roles
}

resource "google_project_iam_member" "planner" {
  for_each = local.planner_project_roles
  project  = var.project_id
  role     = each.key
  member   = google_service_account.planner.member
}

resource "google_storage_bucket_iam_member" "planner_state" {
  for_each = local.planner_state_roles
  bucket   = google_storage_bucket.tfstate.name
  role     = each.key
  member   = google_service_account.planner.member
}
