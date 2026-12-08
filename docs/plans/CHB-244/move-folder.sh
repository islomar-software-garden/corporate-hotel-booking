#!/usr/bin/env bash
# CHB-244: rename the local folder ~/workspace/corporate-hotel-booking-software-factory to ~/workspace/corporate-hotel-booking.
#
# Close every Claude Code session and editor that has the folder open first: a session whose folder moves breaks.
# Run from any folder:
#   bash ~/workspace/corporate-hotel-booking-software-factory/docs/plans/CHB-244/move-folder.sh            # dry run (default)
#   DRY_RUN=0 bash ~/workspace/corporate-hotel-booking-software-factory/docs/plans/CHB-244/move-folder.sh  # real run
#
# Steps: move the folder, repair every linked worktree, set origin to the new GitHub URL, remove the sandbox
# node_modules volumes of the old path (.devcontainer/run names them after a hash of the path; the next run
# creates new ones). Worktrees nested under the old folder move with it and are repaired at their new path; their
# old sandbox volumes stay until `make clean-worktrees` removes them. Roll back: mv the folder back and run
# `git worktree repair` again.
set -euo pipefail

DRY_RUN="${DRY_RUN:-1}"
case "$DRY_RUN" in 0 | 1) ;; *) echo "DRY_RUN must be 0 or 1, not $DRY_RUN"; exit 2 ;; esac
OLD="$HOME/workspace/corporate-hotel-booking-software-factory"
NEW="$HOME/workspace/corporate-hotel-booking"
URL="git@github.com:islomar-software-garden/corporate-hotel-booking.git"

run() {
  if [ "$DRY_RUN" = "0" ]; then "$@"; else printf '  would run:'; printf ' %q' "$@"; printf '\n'; fi
}

echo "== 1. Preconditions (DRY_RUN=$DRY_RUN)"
[ -d "$OLD/.git" ] || { echo "MISSING $OLD/.git"; exit 2; }
# git prints resolved paths: resolve symlinks in $HOME so the comparisons below match them.
OLD="$(cd "$OLD" && pwd -P)"
NEW="$(dirname "$OLD")/corporate-hotel-booking"
[ ! -e "$NEW" ] || { echo "$NEW already exists: nothing is moved"; exit 2; }
[ -z "$(git -C "$OLD" status --porcelain)" ] || { echo "$OLD has uncommitted changes: commit or stash them first"; exit 2; }
# A Claude Code process whose working folder is inside the old folder breaks when the folder moves.
busy=""
for pid in $(pgrep -f claude || true); do
  cwd="$(readlink "/proc/$pid/cwd" 2>/dev/null || true)"
  case "$cwd" in "$OLD" | "$OLD"/*) busy="$busy $pid" ;; esac
done
if [ -n "$busy" ]; then
  if [ "$DRY_RUN" = "0" ]; then echo "Claude Code runs in $OLD (PID$busy): close it first"; exit 2; fi
  echo "  warning  Claude Code runs in the old folder (PID$busy): close it before DRY_RUN=0"
fi
echo "  ok       $OLD exists, $NEW is free, no uncommitted changes"

echo "== 2. Linked worktrees to repair"
mapfile -t LISTED < <(git -C "$OLD" worktree list --porcelain | sed -n 's/^worktree //p' | grep -vxF "$OLD" || true)
WORKTREES=() # the path of each worktree after the move: nested ones move with the folder
for w in "${LISTED[@]}"; do
  if [ ! -e "$w" ]; then echo "  MISSING  $w (git worktree prune removes it)"; continue; fi
  case "$w" in
    "$OLD"/*) WORKTREES+=("$NEW/${w#"$OLD/"}"); echo "  repair   $w -> $NEW/${w#"$OLD/"}" ;;
    *) WORKTREES+=("$w"); echo "  repair   $w" ;;
  esac
done

echo "== 3. Sandbox volumes of the old path"
# .devcontainer/run hashes the git top-level path: the resolved OLD.
hash="$(printf '%s' "$OLD" | sha256sum | cut -c1-12)"
VOLUMES=()
for v in "chb-sandbox-nm-$hash" "chb-sandbox-nm-ts-$hash"; do
  if docker volume inspect "$v" >/dev/null 2>&1; then
    if [ -n "$(docker ps -aq --filter volume="$v")" ]; then echo "  in use   $v: stop its container first"; exit 2; fi
    VOLUMES+=("$v")
    echo "  remove   $v"
  else
    echo "  absent   $v"
  fi
done

echo "== 4. Move"
run mv "$OLD" "$NEW"

echo "== 5. Repair worktrees"
if [ "${#WORKTREES[@]}" -gt 0 ]; then run git -C "$NEW" worktree repair "${WORKTREES[@]}"; fi

echo "== 6. origin"
echo "  now      $(git -C "$OLD" remote get-url origin 2>/dev/null || git -C "$NEW" remote get-url origin)"
run git -C "$NEW" remote set-url origin "$URL"

echo "== 7. Old sandbox volumes"
for v in "${VOLUMES[@]}"; do run docker volume rm "$v"; done

echo "== 8. Check"
if [ "$DRY_RUN" = "0" ]; then
  git -C "$NEW" worktree list
  git -C "$NEW" remote get-url origin
  git -C "$NEW" fetch -q origin && echo "  ok       fetch from $URL"
else
  echo "  Dry run: nothing changed. Run again with DRY_RUN=0."
fi
