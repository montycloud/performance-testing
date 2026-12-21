#!/usr/bin/env bash
# run_endpoint_load_sequence.sh — runs inventory_endpoint_load_locustfile.py
# at 5 users, waits a cooldown gap, then runs it again at 10 users, switching
# config.yaml's endpoint_load weights to the validated set for each count.
#
# Combines the manual steps documented in README.md's "Inventory
# Endpoint-Targeted Load Test" section into one command.
#
# This script does the test-running work in the FOREGROUND — it does not
# background/detach itself. Choose how to run it detached from your SSM/SSH
# session based on what you need:
#
#   Recommended — tmux (lets you reattach and watch Locust's live output):
#     tmux new -d -s endpoint_load_test './run_endpoint_load_sequence.sh'
#     tmux attach -t endpoint_load_test   # reattach any time
#     # detach again with Ctrl+b then d — the session keeps running
#
#   Fallback — nohup + setsid + disown (log-file only, no live reattach):
#     setsid nohup ./run_endpoint_load_sequence.sh > output.log 2>&1 < /dev/null &
#     disown
#     tail -f output.log
#
# Usage:
#   ./run_endpoint_load_sequence.sh [--run-time 15m] [--gap-minutes 10] \
#       [--tag ec2] [--env qa]
#
#   --run-time     Locust run duration per test (default: 15m)
#   --gap-minutes  Cooldown between the 5-user and 10-user runs (default: 10)
#   --tag          Optional suffix added to report filenames, e.g. "ec2" ->
#                  reports/endpoint_load_ec2_users_5.html (default: none)
#   --env          Target environment key from config.yaml's api.environments
#                  (default: qa)
#
# Prerequisites (NOT handled by this script):
#   - `pip install -r requirements.txt`
#   - users.csv populated with real QA credentials — this file is
#     intentionally committed WITHOUT real passwords (never pushed with
#     credentials), so it must be populated via a secure channel, not git.
#   - Outbound HTTPS access from this machine to the target --env's API host.
#   - Run this from a clean checkout (no pre-existing uncommitted changes to
#     config.yaml) — step 3 below restores config.yaml to its last-committed
#     state via `git checkout -- config.yaml`, which would discard any other
#     uncommitted edits too.
#
# Must be run from inside "API Performance test/" (same directory as
# config.yaml and inventory_endpoint_load_locustfile.py).

set -euo pipefail

RUN_TIME="15m"
GAP_MINUTES=10
TAG=""
ENV="qa"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --run-time) RUN_TIME="$2"; shift 2 ;;
    --gap-minutes) GAP_MINUTES="$2"; shift 2 ;;
    --tag) TAG="_$2"; shift 2 ;;
    --env) ENV="$2"; shift 2 ;;
    -h|--help) grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 1 ;;
  esac
done

if [[ ! -f "config.yaml" || ! -f "inventory_endpoint_load_locustfile.py" ]]; then
  echo "ERROR: run this script from inside 'API Performance test/' (config.yaml not found here)." >&2
  exit 1
fi

if [[ ! -f "users.csv" ]]; then
  echo "ERROR: users.csv not found. Populate it with real QA credentials before running (never committed to git — see README.md)." >&2
  exit 1
fi

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  IS_GIT_REPO=1
  if ! git diff --quiet -- config.yaml 2>/dev/null; then
    echo "WARNING: config.yaml already has uncommitted local changes before this script ran." >&2
    echo "The post-5-user 'git checkout -- config.yaml' step will discard those changes too." >&2
    echo "Press Ctrl+C within 10 seconds to abort, or wait to continue anyway." >&2
    sleep 10
  fi
else
  IS_GIT_REPO=0
  echo "WARNING: not inside a git repository — the 10-user weight restore step will be skipped." >&2
  echo "You will need to manually reset config.yaml's endpoint_load weights to 2:2:3:3 before step 4." >&2
fi

echo "=== Step 1/4: setting endpoint_load weights to the 5-user set (2:1:1:1) ==="
sed -i.bak '375s/weight: 2/weight: 1/' config.yaml
sed -i.bak '381s/weight: 3/weight: 1/' config.yaml
sed -i.bak '439s/weight: 3/weight: 1/' config.yaml
rm -f config.yaml.bak
grep -n "weight:" config.yaml

echo "=== Step 2/4: running 5-user load test (${RUN_TIME}) ==="
python3 -m locust -f inventory_endpoint_load_locustfile.py --headless \
  --users 5 --spawn-rate 5 --run-time "${RUN_TIME}" --env "${ENV}" \
  --html "reports/endpoint_load${TAG}_users_5.html" --csv "reports/endpoint_load${TAG}_users_5"

echo "=== Waiting ${GAP_MINUTES} minutes before the 10-user run ==="
sleep "$(( GAP_MINUTES * 60 ))"

echo "=== Step 3/4: restoring endpoint_load weights to the 10-user set (2:2:3:3) ==="
if [[ "${IS_GIT_REPO}" -eq 1 ]]; then
  git checkout -- config.yaml
else
  sed -i.bak '375s/weight: 1/weight: 2/' config.yaml
  sed -i.bak '381s/weight: 1/weight: 3/' config.yaml
  sed -i.bak '439s/weight: 1/weight: 3/' config.yaml
  rm -f config.yaml.bak
fi
grep -n "weight:" config.yaml

echo "=== Step 4/4: running 10-user load test (${RUN_TIME}) ==="
python3 -m locust -f inventory_endpoint_load_locustfile.py --headless \
  --users 10 --spawn-rate 10 --run-time "${RUN_TIME}" --env "${ENV}" \
  --html "reports/endpoint_load${TAG}_users_10.html" --csv "reports/endpoint_load${TAG}_users_10"

echo "=== Done. Reports: reports/endpoint_load${TAG}_users_5.* and reports/endpoint_load${TAG}_users_10.* ==="
