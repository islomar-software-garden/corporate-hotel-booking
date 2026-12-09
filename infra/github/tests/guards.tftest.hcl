# Guards with stubbed GitHub responses (CHB-134). No credentials, no network.
# Run from infra/github: terraform init -backend=false && terraform test
# The first run is the control: every guard passes. Each later run turns one guard off.

mock_provider "github" {}

# A mock provider cannot import. These are the targets of the import blocks.
override_resource {
  target = github_repository.this
  values = { full_name = "islomar-software-garden/corporate-hotel-booking" }
}
override_resource { target = github_repository_vulnerability_alerts.this }
override_resource { target = github_repository_dependabot_security_updates.this }
override_resource { target = github_actions_variable.this }
override_resource { target = github_actions_repository_permissions.this }
override_resource { target = github_workflow_repository_permissions.this }
override_resource { target = github_repository_environment.this }
override_resource { target = github_issue_label.this }
override_resource { target = github_issue_label.needs_rebase }
override_resource { target = github_repository_autolink_reference.jira }

override_data {
  target = data.github_rest_api.private_vulnerability_reporting
  values = { body = "{\"enabled\":true}" }
}

override_data {
  target = data.github_actions_secrets.repository
  values = { secrets = [] }
}

override_data {
  target = data.github_rest_api.codeql_default_setup
  values = { body = "{\"state\":\"configured\",\"languages\":[\"actions\",\"javascript-typescript\",\"python\"]}" }
}

override_data {
  target = data.github_rest_api.fork_pr_approval
  values = { body = "{\"approval_policy\":\"all_external_contributors\"}" }
}

run "all_guards_pass" {
  command = plan
}

# CHB-175: a workflow from a fork runs only after a person approves it, also for a contributor with a merged PR.
run "fork_workflows_without_approval_fail_the_plan" {
  command = plan

  override_data {
    target = data.github_rest_api.fork_pr_approval
    values = { body = "{\"approval_policy\":\"first_time_contributors\"}" }
  }

  expect_failures = [terraform_data.guards]
}

# CHB-175: the planner credential is reachable only through this environment, so each run needs the human.
run "terraform_plan_environment_needs_the_human" {
  command = plan

  assert {
    condition     = github_repository_environment.terraform_plan.environment == "terraform-plan"
    error_message = "The environment must be named terraform-plan: the planner's condition in infra/gcp will name it (CHB-175)."
  }
  assert {
    condition     = try(tolist(github_repository_environment.terraform_plan.reviewers[0].users), []) == tolist([966013])
    error_message = "The human must be the only required reviewer of terraform-plan (CHB-175)."
  }
  assert {
    condition     = github_repository_environment.terraform_plan.prevent_self_review == true && github_repository_environment.terraform_plan.can_admins_bypass == false
    error_message = "Nobody may approve their own run or bypass the review of terraform-plan (CHB-175)."
  }
  assert {
    condition     = length(github_repository_environment.terraform_plan.deployment_branch_policy) == 0
    error_message = "terraform-plan must have no branch policy: its job runs on refs/pull/N/merge, which a main-only policy refuses (CHB-175)."
  }
}

run "codeql_default_setup_off_fails_the_plan" {
  command = plan

  override_data {
    target = data.github_rest_api.codeql_default_setup
    values = { body = "{\"state\":\"not-configured\",\"languages\":[]}" }
  }

  expect_failures = [terraform_data.guards]
}

run "private_vulnerability_reporting_off_fails_the_plan" {
  command = plan

  override_data {
    target = data.github_rest_api.private_vulnerability_reporting
    values = { body = "{\"enabled\":false}" }
  }

  expect_failures = [terraform_data.guards]
}

run "repository_secret_fails_the_plan" {
  command = plan

  override_data {
    target = data.github_actions_secrets.repository
    values = { secrets = [{ name = "LEAKED", created_at = "", updated_at = "" }] }
  }

  expect_failures = [terraform_data.guards]
}

# CHB-173: a tag named like a protected branch cannot be created, moved or deleted by anyone but the Admin role.
run "branch_named_tags_are_locked" {
  command = plan

  assert {
    condition     = github_repository_ruleset.branch_named_tags.target == "tag" && github_repository_ruleset.branch_named_tags.enforcement == "active"
    error_message = "The branch-named-tags ruleset must target tags and be active (CHB-173)."
  }
  assert {
    condition     = contains(github_repository_ruleset.branch_named_tags.conditions[0].ref_name[0].include, "refs/tags/main")
    error_message = "The branch-named-tags ruleset must cover refs/tags/main (CHB-173)."
  }
  assert {
    condition = alltrue([
      github_repository_ruleset.branch_named_tags.rules[0].creation,
      github_repository_ruleset.branch_named_tags.rules[0].update,
      github_repository_ruleset.branch_named_tags.rules[0].deletion,
    ])
    error_message = "The branch-named-tags ruleset must block creation, update and deletion (CHB-173)."
  }
  assert {
    condition     = [for a in github_repository_ruleset.branch_named_tags.bypass_actors : "${a.actor_type}:${a.actor_id}"] == ["RepositoryRole:5"]
    error_message = "Only the Admin role may bypass the branch-named-tags ruleset (CHB-173)."
  }
}

# CHB-222: main merges through a merge queue, which tests each PR on top of the latest main.
# Without it (CHB-177), two PRs that are green alone can merge together and break main (#105 and #106, 2026-11-10).
# The strict up-to-date policy is off: the queue gives the same guarantee without a rebase per PR.
run "main_ruleset_requires_a_merge_queue" {
  command = plan

  assert {
    condition     = length(github_repository_ruleset.main.rules[0].merge_queue) == 1
    error_message = "The main ruleset must have a merge_queue block (CHB-222)."
  }
  assert {
    condition = alltrue([
      github_repository_ruleset.main.rules[0].merge_queue[0].merge_method == "SQUASH",
      github_repository_ruleset.main.rules[0].merge_queue[0].grouping_strategy == "ALLGREEN",
      github_repository_ruleset.main.rules[0].merge_queue[0].max_entries_to_build == 1,
      github_repository_ruleset.main.rules[0].merge_queue[0].min_entries_to_merge == 1,
      github_repository_ruleset.main.rules[0].merge_queue[0].max_entries_to_merge == 5,
      github_repository_ruleset.main.rules[0].merge_queue[0].min_entries_to_merge_wait_minutes == 5,
      github_repository_ruleset.main.rules[0].merge_queue[0].check_response_timeout_minutes == 60,
    ])
    error_message = "The main merge queue must squash, group ALLGREEN, build 1, merge 1 to 5, wait 5 minutes, time out checks at 60 minutes (CHB-222)."
  }
  assert {
    condition     = github_repository_ruleset.main.rules[0].required_status_checks[0].strict_required_status_checks_policy == false
    error_message = "The strict up-to-date policy must be off: the merge queue replaces it (CHB-222)."
  }
}

# CHB-214: a dependency review that only warns protects nothing. Dependabot and agent PRs merge
# without a person, so a PR that adds a known-vulnerable dependency must not be able to merge.
# The list repeats local.required_checks on purpose: removing a check by accident must fail here.
run "main_ruleset_requires_every_check" {
  command = plan

  assert {
    condition = alltrue([
      for check in ["backend", "frontend", "e2e", "supply-chain", "triage", "dependency-review", "workflow-guard"] :
      contains([for c in github_repository_ruleset.main.rules[0].required_status_checks[0].required_check : c.context], check)
    ])
    error_message = "The main ruleset must require backend, frontend, e2e, supply-chain, triage, dependency-review and workflow-guard (CHB-214, CHB-265)."
  }
}

run "repository_topics_fit_github_and_name_the_community" {
  command = plan

  assert {
    condition     = length(github_repository.this.topics) <= 20
    error_message = "GitHub allows at most 20 repository topics; the apply fails above that."
  }
  assert {
    # The human dropped `lean` for `software-garden` on 2026-12-06 (CHB-242): github.com/topics/lean is the Lean language.
    condition     = alltrue([for t in ["kanban", "lean-software-development", "software-garden", "software-factory"] : contains(github_repository.this.topics, t)])
    error_message = "The topics must include kanban, lean-software-development (CHB-186), software-garden and software-factory (CHB-242)."
  }
  assert {
    condition     = !anytrue([for t in ["codurance", "corporate-hotel-booking", "kata"] : contains(github_repository.this.topics, t)])
    error_message = "codurance, corporate-hotel-booking and kata were removed on the human's request (CHB-186)."
  }
}

# CHB-251: the applier credential is reachable only through this environment on main, so each apply needs the human.
run "infra_apply_environment_needs_the_human_and_main" {
  command = plan

  assert {
    condition     = github_repository_environment.infra_apply.environment == "infra-apply"
    error_message = "The environment must be named infra-apply: the applier's condition in infra/gcp names it (CHB-251)."
  }
  assert {
    condition     = try(tolist(github_repository_environment.infra_apply.reviewers[0].users), []) == tolist([966013])
    error_message = "The human must be the only required reviewer of infra-apply (CHB-251)."
  }
  assert {
    condition     = github_repository_environment.infra_apply.can_admins_bypass == false
    error_message = "Nobody may bypass the review of infra-apply (CHB-251)."
  }
  assert {
    condition     = github_repository_environment.infra_apply.prevent_self_review == false
    error_message = "infra-apply allows self-review on purpose: the human's own merges start apply runs, and the human is the only reviewer (CHB-251)."
  }
  assert {
    condition     = github_repository_environment.infra_apply.deployment_branch_policy[0].protected_branches == false && github_repository_environment.infra_apply.deployment_branch_policy[0].custom_branch_policies == true && github_repository_environment_deployment_policy.infra_apply_main.branch_pattern == "main"
    error_message = "infra-apply must admit main only (CHB-251)."
  }
}
