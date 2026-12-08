# Write identity for `terraform apply` of infra/gcp on main (CHB-251, ADR-aae8 stage 2).
# The apply workflow (CHB-252) uses it after the human approves the run in the GitHub environment
# `infra-apply` (infra/github/environments.tf). guards.tf pins its roles and its condition.
#
# It can change IAM, so it can grant itself more. The controls: the human approves every run, the
# environment admits main only, and only a token of that environment on main logs in as it.
# Budget changes and deletes stay a local apply by the human (CHB-252).

# Its own pool. The deployer binding (identities.tf) trusts `attribute.repository_id` of the whole
# `github` pool, whose provider admits any run on main. A binding there would let every workflow on
# main, deploy.yml included, log in as the applier.
resource "google_iam_workload_identity_pool" "github_apply" {
  workload_identity_pool_id = var.applier_pool_id
  display_name              = "GitHub Actions infra apply"

  lifecycle {
    prevent_destroy = true
  }
}

# Only runs on main of this repository, in the environment `infra-apply`, of the workflow infra-apply.yml
# (`workflow_ref`, CHB-252): another workflow on main that names the environment gets no token.
resource "google_iam_workload_identity_pool_provider" "github_apply" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github_apply.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-apply"
  attribute_condition                = "assertion.repository_id=='${var.github_repository_id}' && assertion.ref=='${var.applier_ref}' && assertion.environment=='${var.applier_environment}' && assertion.workflow_ref=='${var.infra_apply_workflow_ref}'"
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

resource "google_service_account" "applier" {
  account_id   = "github-applier"
  display_name = "GitHub Actions infra applier"

  lifecycle {
    prevent_destroy = true
  }
}

# Trust by repository ID, which a transfer keeps (CHB-220).
resource "google_service_account_iam_member" "github_apply_impersonates_applier_by_id" {
  service_account_id = google_service_account.applier.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_apply.name}/attribute.repository_id/${var.github_repository_id}"
}

resource "google_project_iam_member" "applier" {
  for_each = var.applier_project_roles
  project  = var.project_id
  role     = each.key
  member   = google_service_account.applier.member
}

# The state: objects, the lock, and the bucket's own settings and IAM (state.tf).
resource "google_storage_bucket_iam_member" "applier_state" {
  for_each = var.applier_state_roles
  bucket   = google_storage_bucket.tfstate.name
  role     = each.key
  member   = google_service_account.applier.member
}
