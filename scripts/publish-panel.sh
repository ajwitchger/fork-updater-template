#!/usr/bin/env bash
# Create or refresh the "Fork control panel" issue from repositories.yml and
# fork-inventory.json. Run from the repo root with GH_TOKEN set.
#
# Environment:
#   GH_TOKEN                 token for gh (required)
#   GITHUB_REPOSITORY_OWNER  account that owns the forks
#   INSTANCE_PRIVATE         "true" means the instance repo is private;
#                            anything else is treated as public
#   PANEL_ISSUE              issue number to edit (skips lookup and the
#                            unapplied-ticks notices)
#   PANEL_EXPECTED_BODY      with PANEL_ISSUE: file holding the body this run
#                            read; if the issue changed since, skip the edit
#   PANEL_PYTHON             Python command (default: uv run --locked python)
#   RUNNER_TEMP              scratch directory (default: /tmp)
#
# Always exits 0: a panel that cannot be refreshed is a warning, not a failure.
set -euo pipefail

warn() { echo "::warning::$*"; }

read -r -a py <<< "${PANEL_PYTHON:-uv run --locked python}"
scratch="${RUNNER_TEMP:-/tmp}"
panel="$scratch/panel.md"
current="$scratch/panel-current.md"
pending="$scratch/panel-pending.md"
owner="${GITHUB_REPOSITORY_OWNER:-}"

flags=()
if [ "${INSTANCE_PRIVATE:-}" != "true" ]; then flags+=(--instance-public); fi

# Runs gh, leaving its stdout in $gh_out. On failure, warns and exits 0.
gh_out=""
gh_or_stop() {
  local status=0
  gh_out=$(gh "$@") || status=$?
  if [ "$status" -ne 0 ]; then
    warn "Fork control panel not updated: gh $1 $2 failed (exit $status)"
    exit 0
  fi
}

trim_trailing() {
  local text="$1"
  printf '%s' "${text%"${text##*[![:space:]]}"}"
}

panel_cli() {
  "${py[@]}" -m fork_updater.panel "$1" --config repositories.yml \
    --inventory fork-inventory.json --owner "$owner" \
    ${flags[@]+"${flags[@]}"} "${@:2}"
}

status=0
err=$(panel_cli render --output "$panel" 2>&1 >/dev/null) || status=$?
if [ "$status" -ne 0 ]; then
  warn "Fork control panel not updated: ${err//$'\n'/ }"
  exit 0
fi

gh label create fork-control-panel --color 0E8A16 --description "Fork control panel" >/dev/null 2>&1 || true

issue="${PANEL_ISSUE:-}"
if [ -z "$issue" ]; then
  gh_or_stop issue list --label fork-control-panel --author app/github-actions \
    --state open --limit 1 --json number --jq '.[0].number // empty'
  issue="${gh_out//[[:space:]]/}"

  # Ticks saved while a refresh was queued would be overwritten below; their
  # panel run may have been cancelled. Ask the owner to tick them again.
  if [ -n "$issue" ]; then
    gh_or_stop issue view "$issue" --json body --jq .body
    printf '%s\n' "$gh_out" > "$current"
    rm -f "$pending"
    status=0
    panel_cli apply --body "$current" --comment-out "$pending" --dry-run \
      >/dev/null 2>&1 || status=$?
    if [ "$status" -eq 0 ] && [ -s "$pending" ]; then
      bullets=$(grep '^- ' "$pending" || true)
      gh_or_stop issue comment "$issue" --body "A refresh ran before these panel changes were saved, so they were not applied. Please tick them again:

$bullets"
    elif [ "$status" -eq 3 ] && [ -s "$pending" ] &&
      "${py[@]}" -m fork_updater.panel lost-ticks --body "$current" \
        --fresh "$panel" >/dev/null 2>&1; then
      # The body no longer matches repositories.yml (for example a cancelled
      # panel run left it stale) and has a tick the fresh panel lacks for the
      # same row, which the refresh would drop. The error text names only
      # markers already in the body.
      reason=$(head -n 1 "$pending")
      reason="${reason#No changes were made: }"
      reason="${reason%%. The panel has been refreshed*}"
      gh_or_stop issue comment "$issue" --body "The panel had edits that were not saved ($reason). Check the refreshed panel and tick them again."
    fi
  fi
fi

if [ -z "$issue" ]; then
  gh_or_stop issue create --title "Fork control panel" --label fork-control-panel \
    --body-file "$panel"
  url="${gh_out//[[:space:]]/}"
  issue="${url##*/}"
  if ! [[ "$issue" =~ ^[0-9]+$ ]]; then
    warn "Fork control panel created, but gh issue create returned no issue URL; not pinned."
    exit 0
  fi
  # Pin only on creation, so an owner who unpins it is not overridden daily.
  if ! gh issue pin "$issue" >/dev/null 2>&1; then
    warn "Could not pin the Fork control panel issue. Find it under Issues with the fork-control-panel label."
  fi
else
  # The owner may have ticked more boxes while this run was applying the
  # body it read. Overwriting would silently drop those ticks; leave them
  # for the queued panel run instead.
  if [ -n "${PANEL_ISSUE:-}" ] && [ -n "${PANEL_EXPECTED_BODY:-}" ]; then
    gh_or_stop issue view "$issue" --json body --jq .body
    expected=$(cat "$PANEL_EXPECTED_BODY" 2>/dev/null || true)
    if [ "$(trim_trailing "$gh_out")" != "$(trim_trailing "$expected")" ]; then
      warn "Fork control panel changed during this run; not refreshed. The queued panel run will handle the new edits."
      exit 0
    fi
  fi
  gh_or_stop issue edit "$issue" --body-file "$panel"
fi
exit 0
