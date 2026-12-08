variable "project_id" {
  type    = string
  default = "chb-factory-a92932"
}

variable "project_number" {
  type    = string
  default = "1027266991110"
}

variable "region" {
  type    = string
  default = "europe-west1"
}

# The numeric ID of the repository. Google says *_id claims are unique and cannot be reused; the transfer kept it
# (CHB-221), though GitHub does not state that it always does (CHB-220).
# Google trusts it in both workload identity conditions. Read it with `gh api repos/<owner>/<repo> --jq .id`.
variable "github_repository_id" {
  type    = string
  default = "1447565814"

  validation {
    condition     = can(regex("^[0-9]+$", var.github_repository_id))
    error_message = "github_repository_id must be the numeric repository ID, not a name (CHB-220)."
  }
}

variable "billing_account" {
  description = "Billing account ID. Pass with TF_VAR_billing_account; never commit it."
  type        = string
  sensitive   = true
}

variable "alert_email" {
  description = "Address that receives the alerts. Pass with TF_VAR_alert_email; never commit it."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email))
    error_message = "alert_email must be an email address."
  }
}

# The next five variables exist so tests/guards.tftest.hcl can break each guard in guards.tf.
# Keep the defaults. Any other value fails the plan (CHB-81).
variable "planner_project_roles" {
  description = "Project roles of the read-only planner. guards.tf allows read-only roles only."
  type        = set(string)
  default     = ["roles/viewer", "roles/iam.securityReviewer", "roles/serviceusage.serviceUsageConsumer"]
}

variable "planner_state_roles" {
  description = "Roles of the planner on the state bucket. guards.tf allows read-only roles only."
  type        = set(string)
  default     = ["roles/storage.objectViewer"]
}

variable "deployer_ref" {
  description = "The only ref the deployer trusts. guards.tf requires refs/heads/main (ADR-d7b7)."
  type        = string
  default     = "refs/heads/main"
}

variable "planner_event_name" {
  description = "The only workflow event the planner trusts. guards.tf requires pull_request."
  type        = string
  default     = "pull_request"
}

variable "planner_environment" {
  description = "The only GitHub environment the planner trusts. guards.tf requires terraform-plan (CHB-175)."
  type        = string
  default     = "terraform-plan"
}

variable "planner_pool_id" {
  description = "Pool of the planner provider. guards.tf requires a pool other than the deployer's."
  type        = string
  default     = "github-pr"
}

variable "applier_project_roles" {
  description = "Project roles of the infra applier (CHB-251). guards.tf requires exactly local.applier_project_role_list."
  type        = set(string)
  default = [
    "roles/artifactregistry.admin",
    "roles/iam.serviceAccountAdmin",
    "roles/iam.serviceAccountUser",
    "roles/iam.workloadIdentityPoolAdmin",
    "roles/monitoring.admin",
    "roles/resourcemanager.projectIamAdmin",
    "roles/run.admin",
    "roles/serviceusage.serviceUsageAdmin",
    "roles/viewer",
  ]
}

variable "applier_state_roles" {
  description = "Roles of the infra applier on the state bucket (CHB-251). guards.tf requires exactly roles/storage.admin."
  type        = set(string)
  default     = ["roles/storage.admin"]
}

variable "applier_ref" {
  description = "The only ref the applier trusts. guards.tf requires refs/heads/main (CHB-251)."
  type        = string
  default     = "refs/heads/main"
}

variable "applier_environment" {
  description = "The only GitHub environment the applier trusts. guards.tf requires infra-apply (CHB-251)."
  type        = string
  default     = "infra-apply"
}

variable "applier_pool_id" {
  description = "Pool of the applier provider. guards.tf requires a pool of its own (CHB-251)."
  type        = string
  default     = "github-apply"
}

variable "infra_apply_workflow_ref" {
  description = "The workflow on main that plans and applies infra/gcp (CHB-252). The planner's main provider and the applier trust only its tokens. guards.tf requires it."
  type        = string
  default     = "islomar-software-garden/corporate-hotel-booking/.github/workflows/infra-apply.yml@refs/heads/main"
}

variable "planner_main_event_name" {
  description = "The only event the planner's main provider trusts (CHB-252). guards.tf requires push."
  type        = string
  default     = "push"
}
