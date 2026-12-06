#!/usr/bin/env bash
# CHB-243 step 2: re-adopt the GitHub resources whose `repository` is ForceNew under the new repository name.
#
# Why: in provider v6.13.0 a change of `repository` replaces labels, the Jira autolink, vulnerability alerts and
# Dependabot security updates. Replacing labels strips them from open PRs. Instead, these resources leave the
# Terraform state (nothing changes on GitHub) and the import blocks in infra/github bring them back under
# `corporate-hotel-booking` at the next apply.
#
# Run it only after the step 2 PR is merged, from the main checkout:
#   bash docs/plans/CHB-243/state-move.sh              # dry run (default): backs up the state, then `state rm -dry-run`
#   DRY_RUN=0 bash docs/plans/CHB-243/state-move.sh    # real run: backs up the state, then `state rm`
# Then: make infra-plan (expect 8 to import, 0 to destroy, 0 to replace) and make infra-apply.
#
# Roll back (before infra-apply only): terraform -chdir=infra/github state push -force <backup file>
set -euo pipefail

DRY_RUN="${DRY_RUN:-1}"
case "$DRY_RUN" in 0 | 1) ;; *) echo "DRY_RUN must be 0 or 1, not $DRY_RUN"; exit 2 ;; esac
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
TF_DIR="$REPO_DIR/infra/github"
BACKUP="$HOME/chb-github-tfstate.pre-CHB-243.$(date +%Y%m%d-%H%M%S).json"
ADDRESSES=(
  'github_issue_label.this["dependencies"]'
  'github_issue_label.this["dependencies:auto-merge"]'
  'github_issue_label.this["dependencies:safe"]'
  'github_issue_label.this["dependencies:needs-human"]'
  'github_issue_label.needs_rebase'
  'github_repository_autolink_reference.jira'
  'github_repository_vulnerability_alerts.this'
  'github_repository_dependabot_security_updates.this'
)

echo "== 1. Preconditions (DRY_RUN=$DRY_RUN)"
for p in "$TF_DIR/labels.tf" "$TF_DIR/repository.tf" "$TF_DIR/backend.tf"; do
  [ -e "$p" ] || { echo "MISSING $p"; exit 2; }
  echo "  ok      $p"
done
branch="$(git -C "$REPO_DIR" rev-parse --abbrev-ref HEAD)"
[ "$branch" = "main" ] || { echo "Run from main, not $branch"; exit 2; }
git -C "$REPO_DIR" fetch -q origin main
[ "$(git -C "$REPO_DIR" rev-parse HEAD)" = "$(git -C "$REPO_DIR" rev-parse origin/main)" ] ||
  { echo "main is not equal to origin/main: git -C $REPO_DIR pull --ff-only"; exit 2; }
if grep -q "old_repository" "$TF_DIR"/*.tf; then
  echo "The step 2 PR is not merged yet: infra/github still has local.old_repository."; exit 2
fi
grep -q 'to = github_issue_label.needs_rebase' "$TF_DIR/labels.tf" || { echo "Import block for needs_rebase missing"; exit 2; }
grep -q 'to = github_repository_autolink_reference.jira' "$TF_DIR/labels.tf" || { echo "Import block for the autolink missing"; exit 2; }
echo "  ok      main == origin/main, step 2 config present"

echo "== 2. Credentials and init (reads the GCS backend)"
GOOGLE_OAUTH_ACCESS_TOKEN="$(CLOUDSDK_ACTIVE_CONFIG_NAME=chb gcloud auth print-access-token)"
export GOOGLE_OAUTH_ACCESS_TOKEN
terraform -chdir="$TF_DIR" init -input=false >/dev/null
echo "  ok      terraform init"

echo "== 3. Every address is in the state now"
listed="$(terraform -chdir="$TF_DIR" state list)"
for a in "${ADDRESSES[@]}"; do
  if grep -qxF "$a" <<<"$listed"; then echo "  in state  $a"; else echo "  ABSENT    $a"; exit 3; fi
done

echo "== 4. Backup of the state"
umask 077
terraform -chdir="$TF_DIR" state pull >"$BACKUP"
echo "  ok      $BACKUP ($(wc -c <"$BACKUP") bytes)"
echo "  Roll back at any point before infra-apply: terraform -chdir=$TF_DIR state push -force $BACKUP"
trap 'echo "FAILED. Roll back: terraform -chdir=$TF_DIR state push -force $BACKUP"' ERR

echo "== 5. Remove from the state (GitHub is not touched)"
for a in "${ADDRESSES[@]}"; do
  if [ "$DRY_RUN" = "0" ]; then
    terraform -chdir="$TF_DIR" state rm "$a"
  else
    terraform -chdir="$TF_DIR" state rm -dry-run "$a"
  fi
done

echo "== 6. Next"
if [ "$DRY_RUN" != "0" ]; then
  echo "  Dry run: the state is unchanged. If the list above shows the 8 addresses, run again with DRY_RUN=0."
else
  echo "  Run: make -C $REPO_DIR infra-plan"
  echo "  Expect github: 8 to import, some in-place updates, 0 to destroy, 0 to replace. Then: make -C $REPO_DIR infra-apply"
  echo "  If the plan shows anything else: terraform -chdir=$TF_DIR state push -force $BACKUP"
fi
