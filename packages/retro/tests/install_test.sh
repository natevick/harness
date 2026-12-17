#!/usr/bin/env bash
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
installer="$here/../install.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bin"
printf '#!/bin/sh\necho "$@" >> %s/crontab-calls\n' "$tmp" >"$tmp/bin/crontab"
chmod +x "$tmp/bin/crontab"
export PATH="$tmp/bin:$PATH"
passed=0
failed=0

check() {
  if "${@:2}"; then
    printf '  ok   %s\n' "$1"; passed=$((passed + 1))
  else
    printf '  FAIL %s\n' "$1"; failed=$((failed + 1))
  fi
}
status_of() { "$@" >"$tmp/out" 2>&1; echo $?; }
exit_is() { [ "$(status_of "${@:2}")" = "$1" ]; }
has() { grep -qF -- "$1" "$tmp/out"; }

home="$tmp/home"
check "no arguments is a usage error" exit_is 2 "$installer"
check "an unshipped harness is refused with the reason" exit_is 2 "$installer" --harness codex --target "$home"
check "the refusal names the missing adapter" has "no transcript adapter for codex"
check "-h exits 0" exit_is 0 "$installer" -h
check "an install succeeds" exit_is 0 "$installer" --harness claude-code --target "$home"
check "the schedule line is printed for the operator to add" has "0 9 * * *"
check "bin/retro is staged and executable" test -x "$home/bin/retro"
check "the runbook is staged" test -f "$home/docs/runbook.md"
check "the run prompt is staged" test -f "$home/templates/run-prompt.md"
check "config.json is written with paths under the target" grep -q "\"output_dir\": \"$(cd "$home" && pwd -P)/runs\"" "$home/config.json"
check "no bytecode is copied" test -z "$(find "$home" -name __pycache__)"
check "the staged copy proves its own instruments" exit_is 0 "$home/bin/retro" --config "$home/config.json" self-test
check "an existing install is not replaced without --force" exit_is 3 "$installer" --harness claude-code --target "$home"

printf '{"edited": true}' >"$home/config.json"
mkdir -p "$home/runs/keep"
check "--force replaces the code" exit_is 0 "$installer" --harness claude-code --target "$home" --force
check "--force keeps an edited config.json" grep -q edited "$home/config.json"
check "--force keeps existing runs" test -d "$home/runs/keep"
check "the installer never touched a crontab" test ! -e "$tmp/crontab-calls"

user="$tmp/user"
mkdir -p "$user/docs" "$user/bin"
printf 'mine' >"$user/docs/notes.md"
printf 'mine' >"$user/bin/tool"
printf 'mine' >"$user/README.md"
untouched() { [ "$(cat "$user/docs/notes.md" "$user/bin/tool" "$user/README.md")" = "mine""mine""mine" ]; }
check "a non-empty target that is not a retro install is refused" exit_is 3 "$installer" --harness claude-code --target "$user"
check "the refusal says nothing was changed" has "nothing was changed"
check "the user's files survive" untouched
check "--force does not override that refusal" exit_is 3 "$installer" --harness claude-code --target "$user" --force
check "the user's files survive --force" untouched
check "nothing was staged into the user's directory" test ! -e "$user/retro"

fake_home="$tmp/fakehome"
mkdir -p "$fake_home/docs"
printf 'mine' >"$fake_home/docs/notes.md"
check "--target \$HOME is refused" exit_is 2 env HOME="$fake_home" "$installer" --harness claude-code --target "$fake_home" --force
check "HARNESS_RETRO_HOME=\$HOME is refused" exit_is 2 env HOME="$fake_home" HARNESS_RETRO_HOME="$fake_home" "$installer" --harness claude-code --force
ln -s "$fake_home" "$tmp/link"
check "a symlink to \$HOME is refused" exit_is 2 env HOME="$fake_home" "$installer" --harness claude-code --target "$tmp/link"
check "/ is refused" exit_is 2 env HOME="$fake_home" "$installer" --harness claude-code --target / --force
check "the home directory's files survive" test "$(cat "$fake_home/docs/notes.md")" = mine
check "no retro was staged into the home directory" test ! -e "$fake_home/retro"
check "an empty existing directory is accepted" exit_is 0 env HOME="$fake_home" "$installer" --harness claude-code --target "$tmp/emptydir-$$"

printf '\n%d passed, %d failed\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
