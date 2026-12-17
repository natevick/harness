#!/usr/bin/env bash
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bin"
printf '#!/bin/sh\necho reached >> %s/hits\nexit 99\n' "$tmp" >"$tmp/bin/gh"
chmod +x "$tmp/bin/gh"
passed=0
failed=0

expect() {
  if grep -qF -- "$2" <<<"$output"; then
    printf '  ok   %s\n' "$1"; passed=$((passed + 1))
  else
    printf '  FAIL %s (no %q)\n' "$1" "$2"; failed=$((failed + 1))
  fi
}

output="$(PATH="$tmp/bin:$PATH" bash "$here/../example/run.sh" 2>&1)"
status=$?
if [ "$status" -eq 0 ]; then
  echo "  ok   the example exits 0"; passed=$((passed + 1))
else
  echo "  FAIL the example exited $status"; failed=$((failed + 1))
fi
expect "the self-test ran" "self-test passed"
expect "the collector made real calls through the fake gh" "gh calls made by the collector: 4"
expect "the run was collected" "source pr_feedback MEASURED"
expect "synthetic records are not operator messages and a queued operator message is" "'operator_messages': 4"
expect "the guard marker fired and has not drifted" "marker drift: []"
expect "the retros own session was excluded" "own run excluded: ['retro-itself']"
expect "a run with no synthesis is refused" "SYNTHESIS.md missing"
expect "a complete run passes the check" "RUN_DIR="
if [ -e "$tmp/hits" ]; then
  echo "  FAIL the real gh was reached"; failed=$((failed + 1))
else
  echo "  ok   the real gh was never reached"; passed=$((passed + 1))
fi
printf '\n%d passed, %d failed\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
