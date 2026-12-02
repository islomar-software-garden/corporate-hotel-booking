#!/usr/bin/env bash
# Entry point of the sandbox container (CHB-31). Runs as root, then drops to `agent`.
# 1. Set the firewall (init-firewall.sh). If it fails, it blocks all traffic but loopback and
#    this script stops: the command never runs.
# 2. Give `agent` the node_modules volumes, and run `npm ci` in frontend/ and backend-typescript/
#    when the lock file changed since the last install in that volume.
# 3. Run the command as `agent`: no capabilities, no new privileges.
set -euo pipefail

here=/usr/local/share/devcontainer
"$here/init-firewall.sh" >/dev/null

as_agent() {
  exec_word=""
  if [ "$1" = "--exec" ]; then exec_word=exec; shift; fi
  $exec_word setpriv --reuid=agent --regid=agent --init-groups --inh-caps=-all --bounding-set=-all --no-new-privs \
    env HOME=/home/agent USER=agent LOGNAME=agent "$@"
}

for project in frontend backend-typescript; do
  [ -d "$project/node_modules" ] || continue
  chown agent:agent "$project/node_modules"
  [ -f "$project/package-lock.json" ] || continue
  if ! cmp -s "$project/package-lock.json" "$project/node_modules/.chb-sandbox-lock"; then
    echo "entry: npm ci in $project/ (lock file changed)" >&2
    as_agent bash -c 'cd "$1" && npm ci --no-audit --no-fund >/dev/null && cp package-lock.json node_modules/.chb-sandbox-lock' npm-ci "$project"
  fi
done

as_agent --exec "$@"
