# Guards for the CI identities (CHB-81). Checked on every plan and by tests/guards.tftest.hcl.
# A failed guard stops `make infra-plan`. Fix the code, not the guard.

locals {
  # The only roles the planner may hold. All read-only. Widening this list needs an ADR and the human.
  planner_role_allowlist = toset([
    "roles/viewer",
    "roles/iam.securityReviewer",
    "roles/serviceusage.serviceUsageConsumer",
    "roles/storage.objectViewer",
  ])
  planner_roles = setunion(
    [for b in google_project_iam_member.planner : b.role],
    [for b in google_storage_bucket_iam_member.planner_state : b.role],
  )
  # The deployer logs in from main only. Never widen this (ADR-d7b7).
  # Both trust the repository ID, which a transfer keeps (CHB-220, CHB-221). The ID is a literal here,
  # not the variable the providers read, so an override such as TF_VAR_github_repository_id fails this guard.
  trusted_repository_id        = "1447565814"
  deployer_attribute_condition = "assertion.repository_id=='${local.trusted_repository_id}' && assertion.ref=='refs/heads/main'"
  planner_attribute_condition  = "assertion.repository_id=='${local.trusted_repository_id}' && assertion.event_name=='pull_request' && assertion.environment=='terraform-plan'"

  # The applier (CHB-251) holds exactly these roles: what the infra/gcp resources need, and no
  # roles/owner or roles/editor. A change of this list needs an ADR amendment and the human.
  # Each scope is pinned apart: storage admin on the project would reach every bucket.
  applier_project_role_list = toset([
    "roles/artifactregistry.admin",
    "roles/iam.serviceAccountAdmin",
    "roles/iam.serviceAccountUser",
    "roles/iam.workloadIdentityPoolAdmin",
    "roles/monitoring.admin",
    "roles/resourcemanager.projectIamAdmin",
    "roles/run.admin",
    "roles/serviceusage.serviceUsageAdmin",
    # Read-only. The plan refreshes every resource, the budget included; the planner reads it with this role.
    "roles/viewer",
  ])
  applier_state_role_list = toset(["roles/storage.admin"])
  applier_project_roles = toset([for b in google_project_iam_member.applier : b.role])
  applier_state_roles   = toset([for b in google_storage_bucket_iam_member.applier_state : b.role])
  # The workflow that plans and applies main (CHB-252). It names the repository, so a transfer stops
  # the CI apply until this and the variable change: it fails closed.
  infra_apply_workflow_ref    = "islomar-software-garden/corporate-hotel-booking/.github/workflows/infra-apply.yml@refs/heads/main"
  applier_attribute_condition = "assertion.repository_id=='${local.trusted_repository_id}' && assertion.ref=='refs/heads/main' && assertion.environment=='infra-apply' && assertion.workflow_ref=='${local.infra_apply_workflow_ref}'"
  planner_main_attribute_condition = "assertion.repository_id=='${local.trusted_repository_id}' && assertion.ref=='refs/heads/main' && assertion.event_name=='push' && assertion.workflow_ref=='${local.infra_apply_workflow_ref}'"
}

resource "terraform_data" "guards" {
  lifecycle {
    precondition {
      condition     = length(setsubtract(local.planner_roles, local.planner_role_allowlist)) == 0
      error_message = "The planner holds roles outside the read-only allowlist: ${join(", ", setsubtract(local.planner_roles, local.planner_role_allowlist))}. It must only read (CHB-81, ADR-3c1f)."
    }
    precondition {
      condition     = google_iam_workload_identity_pool_provider.github.attribute_condition == local.deployer_attribute_condition
      error_message = "The deployer's Workload Identity condition changed. It must be exactly: ${local.deployer_attribute_condition} (ADR-d7b7, CHB-81)."
    }
    precondition {
      condition     = google_iam_workload_identity_pool_provider.github_pr.attribute_condition == local.planner_attribute_condition
      error_message = "The planner's Workload Identity condition changed. It must be exactly: ${local.planner_attribute_condition} (CHB-81)."
    }
    precondition {
      condition     = google_iam_workload_identity_pool_provider.github_pr.workload_identity_pool_id != google_iam_workload_identity_pool_provider.github.workload_identity_pool_id
      error_message = "The planner's provider must live in its own pool. The deployer binding trusts the whole `github` pool (CHB-81)."
    }
    precondition {
      condition     = local.applier_project_roles == local.applier_project_role_list && local.applier_state_roles == local.applier_state_role_list
      error_message = "The applier's roles must be exactly, on the project: ${join(", ", sort(local.applier_project_role_list))}; on the state bucket: ${join(", ", sort(local.applier_state_role_list))} (CHB-251)."
    }
    precondition {
      condition     = google_iam_workload_identity_pool_provider.github_apply.attribute_condition == local.applier_attribute_condition
      error_message = "The applier's Workload Identity condition changed. It must be exactly: ${local.applier_attribute_condition} (CHB-251, CHB-252)."
    }
    precondition {
      condition     = google_iam_workload_identity_pool_provider.github_main_plan.attribute_condition == local.planner_main_attribute_condition
      error_message = "The planner's main provider condition changed. It must be exactly: ${local.planner_main_attribute_condition} (CHB-252)."
    }
    precondition {
      condition = !contains([
        google_iam_workload_identity_pool_provider.github.workload_identity_pool_id,
        google_iam_workload_identity_pool_provider.github_pr.workload_identity_pool_id,
      ], google_iam_workload_identity_pool_provider.github_apply.workload_identity_pool_id)
      error_message = "The applier's provider must live in its own pool: the deployer and planner bindings trust their whole pools (CHB-251)."
    }
  }
}
