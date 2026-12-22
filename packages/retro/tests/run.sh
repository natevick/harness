#!/usr/bin/env bash
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
passed=0
failed=0
files=0

for test in "$here"/*_test.sh; do
  files=$((files + 1))
  printf '\n=== %s ===\n' "$(basename "$test")"
  output="$(bash "$test" 2>&1)"
  status=$?
  printf '%s\n' "$output"
  summary="$(printf '%s\n' "$output" | grep -Eo '[0-9]+ passed, [0-9]+ failed' | tail -1)"
  if [ -z "$summary" ]; then
    failed=$((failed + 1))
    printf '!!! no pass/fail summary (exit %d), treated as a failure\n' "$status"
    continue
  fi
  passed=$((passed + ${summary%% passed*}))
  count="${summary##*, }"
  failed=$((failed + ${count%% failed}))
  if [ "$status" -ne 0 ] && [ "${count%% failed}" -eq 0 ]; then
    failed=$((failed + 1))
    printf '!!! reported 0 failures but exited %d, treated as a failure\n' "$status"
  fi
done

printf '\n%d test files, %d passed, %d failed\n' "$files" "$passed" "$failed"
[ "$files" -gt 0 ] && [ "$failed" -eq 0 ]
