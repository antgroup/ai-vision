#!/usr/bin/env bash
# Isolated Linux amd64 host only. Requires Docker, jq and an agreed release kit.
# This drill checks CLI recovery. Run the account/trace smoke separately.
set -euo pipefail

if [[ $# -lt 2 || $# -gt 4 ]]; then
  echo "Usage: $0 <bundle-dir> <cli-target-path> [namespace] [workdir]" >&2
  exit 2
fi

BUNDLE_DIR=$1
CLI_TARGET=$2
NAMESPACE=${3:-default}
WORKDIR=${4:-"$HOME/.aivision"}
TARGET_CLI="$BUNDLE_DIR/aiv"
STATE="$WORKDIR/$NAMESPACE/state/upgrade-state.json"
upgrade=("$TARGET_CLI" upgrade --from-dir "$BUNDLE_DIR" --namespace "$NAMESPACE" --workdir "$WORKDIR" --json)

fail() {
  echo "Upgrade drill failed: $*" >&2
  exit 1
}

tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
# A directory is never a valid CLI binary, even as root. Only the final
# installer checks this path. Never change permissions on the host bin dir.
blocked="$tmp/blocked"
mkdir "$blocked"

echo "=== 1. Environment ==="
uname -srmo
docker version --format '{{.Server.Version}}'
echo "bundle=$BUNDLE_DIR namespace=$NAMESPACE workdir=$WORKDIR"

echo "=== 2. Read-only dry-run ==="
"${upgrade[@]}" --cli-target "$CLI_TARGET" --dry-run | tee "$tmp/dry"
jq -e '.dryRun == true and .changed == false and .resumedStage == null
       and (.targetVersion | type == "string" and length > 0)
       and (.databaseImageId | type == "string" and length > 0)
       and (.services | type == "object" and length == 5)' "$tmp/dry" >/dev/null ||
  fail "expected a fresh, verified dry run"

echo "=== 3. Interrupt CLI replacement after service verification ==="
if "${upgrade[@]}" --cli-target "$blocked" 2>"$tmp/error"; then
  fail "CLI replacement unexpectedly succeeded"
fi
cat "$tmp/error" >&2
grep -Fq "replace permanent host CLI at $blocked " "$tmp/error" ||
  fail "upgrade stopped before the intended replacement failure"
jq -e --slurpfile dry "$tmp/dry" '
  .stage == "cli_replace" and .targetVersion == $dry[0].targetVersion
  and .databaseImageId == $dry[0].databaseImageId and .databaseVolumes == $dry[0].databaseVolumes
  and (.serviceStartedAt | type == "object") and (.serviceStartedAt | keys) == ($dry[0].services | keys)
  and all(.serviceStartedAt[]; type == "string" and length > 0)
' "$STATE" >/dev/null || fail "missing or inconsistent cli_replace checkpoint"
cp "$STATE" "$tmp/checkpoint"

echo "=== 4. Retry only CLI installation ==="
"${upgrade[@]}" --cli-target "$CLI_TARGET" | tee "$tmp/retry"
jq -e --slurpfile before "$tmp/checkpoint" '
  .resumedStage == "cli_replace" and .changed == true and .dryRun == false
  and .currentVersion == $before[0].targetVersion
  and .serviceStartedAt == $before[0].serviceStartedAt
' "$tmp/retry" >/dev/null || fail "expected a CLI-only retry with all five services unchanged"
jq -e '.stage == "completed"' "$STATE" >/dev/null || fail "upgrade did not complete"
cmp "$TARGET_CLI" "$CLI_TARGET" || fail "installed CLI does not match the verified bundle"
"$CLI_TARGET" --version

echo "=== 5. Re-inspect the live deployment after installation ==="
# Retry reports use the snapshot taken before CLI installation. A fresh
# dry run inspects Docker again and catches a restart during installation.
"${upgrade[@]}" --cli-target "$CLI_TARGET" --dry-run | tee "$tmp/after"
jq -e --slurpfile before "$tmp/checkpoint" '
  .dryRun == true and .changed == false and .resumedStage == null
  and .currentVersion == $before[0].targetVersion
  and .databaseImageId == $before[0].databaseImageId and .databaseVolumes == $before[0].databaseVolumes
  and .serviceStartedAt == $before[0].serviceStartedAt
' "$tmp/after" >/dev/null || fail "the database, version or service start times changed"
