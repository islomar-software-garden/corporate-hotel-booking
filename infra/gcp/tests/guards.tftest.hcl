# Guards for the CI identities (CHB-81). No credentials, no network.
# Run from infra/gcp: terraform init -backend=false && terraform test
# The first run is the control: every guard passes. Each later run turns one guard off.

mock_provider "google" {
  # Computed values that other resources validate.
  mock_resource "google_service_account" {
    defaults = {
      name   = "projects/chb-factory-a92932/serviceAccounts/mock@chb-factory-a92932.iam.gserviceaccount.com"
      member = "serviceAccount:mock@chb-factory-a92932.iam.gserviceaccount.com"
    }
  }
  mock_resource "google_iam_workload_identity_pool" {
    defaults = {
      name = "projects/1027266991110/locations/global/workloadIdentityPools/mock"
    }
  }
}

variables {
  billing_account = "000000-000000-000000"
  alert_email     = "alerts@example.invalid"
}

# A mock provider cannot import. These are the targets of the import blocks (imports.tf).
override_resource { target = google_storage_bucket.tfstate }
override_resource { target = google_artifact_registry_repository.chb }
override_resource {
  target = google_service_account.deployer
  values = {
    name   = "projects/chb-factory-a92932/serviceAccounts/github-deployer@chb-factory-a92932.iam.gserviceaccount.com"
    member = "serviceAccount:github-deployer@chb-factory-a92932.iam.gserviceaccount.com"
  }
}
override_resource {
  target = google_service_account.runtime
  values = {
    name   = "projects/chb-factory-a92932/serviceAccounts/chb-runtime@chb-factory-a92932.iam.gserviceaccount.com"
    member = "serviceAccount:chb-runtime@chb-factory-a92932.iam.gserviceaccount.com"
  }
}
override_resource {
  target = google_iam_workload_identity_pool.github
  values = { name = "projects/1027266991110/locations/global/workloadIdentityPools/github" }
}
override_resource { target = google_iam_workload_identity_pool_provider.github }
# Known names, so all_guards_pass can check the planner's ID binding at plan time (CHB-220).
# Terraform creates these two (no import block), so their names are unknown at plan without override_during.
override_resource {
  target          = google_iam_workload_identity_pool.github_pr
  override_during = plan
  values          = { name = "projects/1027266991110/locations/global/workloadIdentityPools/github-pr" }
}
override_resource {
  target          = google_service_account.planner
  override_during = plan
  values = {
    name   = "projects/chb-factory-a92932/serviceAccounts/github-planner@chb-factory-a92932.iam.gserviceaccount.com"
    member = "serviceAccount:github-planner@chb-factory-a92932.iam.gserviceaccount.com"
  }
}
# The applier (CHB-251): known names at plan time, as for the planner.
override_resource {
  target          = google_iam_workload_identity_pool.github_apply
  override_during = plan
  values          = { name = "projects/1027266991110/locations/global/workloadIdentityPools/github-apply" }
}
override_resource {
  target          = google_service_account.applier
  override_during = plan
  values = {
    name   = "projects/chb-factory-a92932/serviceAccounts/github-applier@chb-factory-a92932.iam.gserviceaccount.com"
    member = "serviceAccount:github-applier@chb-factory-a92932.iam.gserviceaccount.com"
  }
}
override_resource { target = google_project_iam_member.deployer_run_developer }
override_resource { target = google_artifact_registry_repository_iam_member.deployer_writer }
override_resource { target = google_service_account_iam_member.deployer_acts_as_runtime }
override_resource { target = google_billing_budget.monthly }
override_resource { target = google_cloud_run_v2_service.chb }

override_resource {
  target = google_project_service.enabled
}

run "all_guards_pass" {
  command = plan

  # CHB-220: both conditions and the new bindings name the repository ID, which a transfer keeps (CHB-221).
  # CHB-223 removed the name bindings.
  assert {
    condition     = google_iam_workload_identity_pool_provider.github.attribute_condition == "assertion.repository_id=='1447565814' && assertion.ref=='refs/heads/main'"
    error_message = "The deployer's condition must trust the repository ID and main only."
  }
  assert {
    condition     = google_iam_workload_identity_pool_provider.github_pr.attribute_condition == "assertion.repository_id=='1447565814' && assertion.event_name=='pull_request' && assertion.environment=='terraform-plan'"
    error_message = "The planner's condition must trust the repository ID, pull_request and the terraform-plan environment only (CHB-175)."
  }
  assert {
    condition     = google_service_account_iam_member.github_main_impersonates_deployer_by_id.member == "principalSet://iam.googleapis.com/projects/1027266991110/locations/global/workloadIdentityPools/github/attribute.repository_id/1447565814"
    error_message = "The deployer's ID binding must trust the repository ID in the github pool."
  }
  assert {
    condition     = google_service_account_iam_member.github_main_impersonates_deployer_by_id.service_account_id == google_service_account.deployer.name
    error_message = "The deployer's ID binding must be on the deployer."
  }
  assert {
    condition     = google_service_account_iam_member.github_pr_impersonates_planner_by_id.member == "principalSet://iam.googleapis.com/projects/1027266991110/locations/global/workloadIdentityPools/github-pr/attribute.repository_id/1447565814"
    error_message = "The planner's ID binding must trust the repository ID in the planner pool."
  }
  assert {
    condition     = google_service_account_iam_member.github_pr_impersonates_planner_by_id.service_account_id == google_service_account.planner.name
    error_message = "The planner's ID binding must be on the planner."
  }
  # CHB-251: the applier trusts main, the infra-apply environment and the repository ID, in its own pool.
  assert {
    condition     = google_iam_workload_identity_pool_provider.github_apply.attribute_condition == "assertion.repository_id=='1447565814' && assertion.ref=='refs/heads/main' && assertion.environment=='infra-apply' && assertion.workflow_ref=='islomar-software-garden/corporate-hotel-booking/.github/workflows/infra-apply.yml@refs/heads/main'"
    error_message = "The applier's condition must trust the repository ID, main, the infra-apply environment and infra-apply.yml only (CHB-251, CHB-252)."
  }
  # CHB-252: the plan of main before the approval, read-only, from infra-apply.yml on main only, in the planner pool.
  assert {
    condition     = google_iam_workload_identity_pool_provider.github_main_plan.attribute_condition == "assertion.repository_id=='1447565814' && assertion.ref=='refs/heads/main' && assertion.event_name=='push' && assertion.workflow_ref=='islomar-software-garden/corporate-hotel-booking/.github/workflows/infra-apply.yml@refs/heads/main'"
    error_message = "The planner's main provider must trust push runs of infra-apply.yml on main only (CHB-252)."
  }
  assert {
    condition     = google_iam_workload_identity_pool_provider.github_main_plan.workload_identity_pool_id == google_iam_workload_identity_pool_provider.github_pr.workload_identity_pool_id
    error_message = "The planner's main provider must live in the planner pool, so its token leads to the read-only planner only (CHB-252)."
  }
  assert {
    condition     = google_service_account_iam_member.github_apply_impersonates_applier_by_id.member == "principalSet://iam.googleapis.com/projects/1027266991110/locations/global/workloadIdentityPools/github-apply/attribute.repository_id/1447565814"
    error_message = "The applier's ID binding must trust the repository ID in the applier pool."
  }
  assert {
    condition     = google_service_account_iam_member.github_apply_impersonates_applier_by_id.service_account_id == google_service_account.applier.name
    error_message = "The applier's ID binding must be on the applier."
  }
  assert {
    condition     = !contains(keys(google_project_iam_member.applier), "roles/owner") && !contains(keys(google_project_iam_member.applier), "roles/editor")
    error_message = "The applier must hold neither roles/owner nor roles/editor."
  }
}

run "planner_with_editor_fails_the_plan" {
  command = plan

  variables {
    planner_project_roles = ["roles/viewer", "roles/editor"]
  }

  expect_failures = [terraform_data.guards]
}

run "planner_with_write_on_the_state_bucket_fails_the_plan" {
  command = plan

  variables {
    planner_state_roles = ["roles/storage.objectAdmin"]
  }

  expect_failures = [terraform_data.guards]
}

run "planner_with_service_usage_admin_fails_the_plan" {
  command = plan

  # serviceUsageConsumer is allowed (ADR-3c1f, amended 2026-11-15); the admin role can enable APIs.
  variables {
    planner_project_roles = ["roles/viewer", "roles/serviceusage.serviceUsageAdmin"]
  }

  expect_failures = [terraform_data.guards]
}

run "planner_with_fewer_roles_passes" {
  command = plan

  variables {
    planner_project_roles = ["roles/viewer"]
  }
}

run "repository_name_in_place_of_the_id_fails_the_plan" {
  command = plan

  # A name can be reused after a transfer or a rename; the numeric ID cannot (CHB-220).
  variables {
    github_repository_id = "islomar-software-garden/corporate-hotel-booking"
  }

  expect_failures = [var.github_repository_id]
}

run "another_repository_id_fails_the_plan" {
  command = plan

  # The guard pins the ID; an override of the variable must not change what Google trusts (CHB-220 review).
  variables {
    github_repository_id = "1"
  }

  expect_failures = [terraform_data.guards]
}

run "deployer_condition_moved_to_another_branch_fails_the_plan" {
  command = plan

  variables {
    deployer_ref = "refs/heads/develop"
  }

  expect_failures = [terraform_data.guards]
}

run "planner_condition_on_another_event_fails_the_plan" {
  command = plan

  variables {
    planner_event_name = "push"
  }

  expect_failures = [terraform_data.guards]
}

run "planner_condition_without_the_environment_fails_the_plan" {
  command = plan

  # CHB-175: without the environment, a workflow written on a branch gets the planner token with no approval.
  variables {
    planner_environment = ""
  }

  expect_failures = [terraform_data.guards]
}

run "planner_condition_on_another_environment_fails_the_plan" {
  command = plan

  variables {
    planner_environment = "production"
  }

  expect_failures = [terraform_data.guards]
}

run "planner_provider_in_the_deployer_pool_fails_the_plan" {
  command = plan

  variables {
    planner_pool_id = "github"
  }

  expect_failures = [terraform_data.guards]
}

run "applier_with_owner_fails_the_plan" {
  command = plan

  variables {
    applier_project_roles = [
      "roles/artifactregistry.admin", "roles/iam.serviceAccountAdmin", "roles/iam.serviceAccountUser",
      "roles/iam.workloadIdentityPoolAdmin", "roles/monitoring.admin", "roles/resourcemanager.projectIamAdmin",
      "roles/run.admin", "roles/serviceusage.serviceUsageAdmin", "roles/viewer", "roles/owner",
    ]
  }

  expect_failures = [terraform_data.guards]
}

run "applier_without_write_on_the_state_fails_the_plan" {
  command = plan

  variables {
    applier_state_roles = ["roles/storage.objectViewer"]
  }

  expect_failures = [terraform_data.guards]
}

run "applier_condition_without_the_environment_fails_the_plan" {
  command = plan

  # Without the environment, any workflow on main gets the applier token with no approval (CHB-251).
  variables {
    applier_environment = ""
  }

  expect_failures = [terraform_data.guards]
}

run "applier_condition_on_another_branch_fails_the_plan" {
  command = plan

  variables {
    applier_ref = "refs/heads/develop"
  }

  expect_failures = [terraform_data.guards]
}

run "applier_provider_in_the_deployer_pool_fails_the_plan" {
  command = plan

  variables {
    applier_pool_id = "github"
  }

  expect_failures = [terraform_data.guards]
}

run "applier_provider_in_the_planner_pool_fails_the_plan" {
  command = plan

  variables {
    applier_pool_id = "github-pr"
  }

  expect_failures = [terraform_data.guards]
}

run "applier_with_storage_admin_on_the_project_fails_the_plan" {
  command = plan

  # The union of both scopes is unchanged, but storage admin on the project reaches every bucket.
  variables {
    applier_project_roles = [
      "roles/artifactregistry.admin", "roles/iam.serviceAccountAdmin", "roles/iam.serviceAccountUser",
      "roles/iam.workloadIdentityPoolAdmin", "roles/monitoring.admin", "roles/resourcemanager.projectIamAdmin",
      "roles/run.admin", "roles/serviceusage.serviceUsageAdmin", "roles/viewer", "roles/storage.admin",
    ]
    applier_state_roles = []
  }

  expect_failures = [terraform_data.guards]
}

run "applier_missing_a_project_role_fails_the_plan" {
  command = plan

  variables {
    applier_project_roles = [
      "roles/artifactregistry.admin", "roles/iam.serviceAccountAdmin", "roles/iam.serviceAccountUser",
      "roles/iam.workloadIdentityPoolAdmin", "roles/monitoring.admin", "roles/resourcemanager.projectIamAdmin",
      "roles/run.admin",
    ]
  }

  expect_failures = [terraform_data.guards]
}

run "applier_condition_for_another_workflow_fails_the_plan" {
  command = plan

  # CHB-252: any other workflow on main that names infra-apply would get the applier token.
  variables {
    infra_apply_workflow_ref = "islomar-software-garden/corporate-hotel-booking/.github/workflows/deploy.yml@refs/heads/main"
  }

  expect_failures = [terraform_data.guards]
}

run "planner_main_condition_on_another_event_fails_the_plan" {
  command = plan

  # CHB-252: the main plan trusts push only; pull_request would bypass the terraform-plan approval.
  variables {
    planner_main_event_name = "pull_request"
  }

  expect_failures = [terraform_data.guards]
}
