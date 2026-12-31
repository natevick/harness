#!/usr/bin/env bash
set -uo pipefail

HOOK="$(cd "$(dirname "$0")/../adapters/hookjson" && pwd)/pipe_exit_code_guard.py"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
pass=0
fail=0

report() {
  if [ "$1" = "$2" ]; then
    pass=$((pass + 1)); printf '  ok   %-58s (%s)\n' "$3" "$1"
  else
    fail=$((fail + 1)); printf '  FAIL %-58s expected %s, got %s\n' "$3" "$2" "$1"
  fi
}

verdict() {
  python3 -c '
import json, sys
print(json.dumps({"tool_name": "Bash", "tool_input": {"command": sys.argv[1]}}))
' "$2" | env -u GUARDRAILS_SHELL SHELL="$1" python3 "$HOOK" 2>/dev/null >"$TMP/out"
  if grep -q '"permissionDecision": "deny"' "$TMP/out"; then echo deny; else echo allow; fi
}

check() { report "$(verdict /usr/bin/zsh "$3")" "$1" "$2"; }

echo "MUST DENY — zsh looks for a program named after the whole value:"
check deny "a command with arguments in a variable"      'G="git -C /srv/app"; $G status'
check deny "single quotes"                               "G='git -C /srv/app'; \$G status"
check deny "the braced form"                             'G="git -C /srv/app"; ${G} status'
check deny "a hidden error"                              'G="git -C /srv/app"; $G log 2>/dev/null | wc -l'
check deny "behind timeout"                              'R="python3 tool.py --all"; timeout 60 $R x'
check deny "behind env and an assignment"                'R="python3 tool.py"; A=1 env B=2 $R x'
check deny "inside a wait loop"                          'P="gh pr checks 1"; until $P; do sleep 5; done'
check deny "inside a command substitution"               'G="git -C /srv/app"; n=$($G rev-list --count HEAD)'
check deny "inside a function"                           'G="git -C /srv/app"; f() { $G "$@"; }; f status'
check deny "a loop over whole commands"                  'for c in "npm test" "npm run lint"; do $c; done'
check deny "an exported variable"                        'export G="git -C /srv/app"; $G status'
check deny "on a later line"                             $'G="git -C /srv/app"\necho hi\n$G status'
check deny "a value set inside a branch"                 'if true; then G="git -C /srv/app"; fi; $G status'
check deny "a path to a program, then options"           'P=$(mktemp -d); Q="$P/psql -h x"; $Q -c 1'
check deny "a known path to a program, then arguments"   'S=/srv/tools; Q="python3 $S/run.py"; $Q x'
check deny "a value built from another variable"         'G="$BIN --flag"; $G status'

echo
echo "MUST ALLOW — this works in zsh, or it never runs there:"
check allow "a one-word command"                         'G=git; $G status'
check allow "a value that is only a substitution"        'G="$(command -v git)"; $G status'
check allow "an array"                                   'G=(git -C /srv/app); "${G[@]}" status'
check allow "a function"                                 'G() { git -C /srv/app "$@"; }; G status'
check allow "the explicit split"                         'G="git -C /srv/app"; ${=G} status'
check allow "eval"                                       'G="git -C /srv/app"; eval "$G status"'
check allow "setopt sh_word_split"                       'setopt sh_word_split; G="git -C /srv/app"; $G status'
check allow "set -o shwordsplit"                         'set -o shwordsplit; G="git -C /srv/app"; $G status'
check allow "emulate -L sh"                              'emulate -L sh; G="git -C /srv/app"; $G status'
check allow "a multi-word value used as an argument"     'M="two words"; echo $M'
check allow "a quoted use"                               'APP="/opt/My App/run"; "$APP" --version'
check allow "a value replaced by one word"               'G="git -C /srv/app"; G=git; $G status'
check allow "a prefix assignment that never persists"    'G="git -C /srv/app" make'
check allow "a variable set nowhere in the command"      '$EDITOR notes.txt'
check allow "a script handed to bash in quotes"          $'bash -c \'G="git -C /srv/app"; $G status\''
check allow "a script handed to bash in a heredoc"       $'bash <<\'SH\'\nG="git -C /srv/app"\n$G status\nSH'
check allow "the word-split-ok override"                 'G="git -C /srv/app"; $G status  # word-split-ok'
check allow "an empty command"                           ''
mkdir -p "$TMP/My App" && printf '#!/bin/sh\n' >"$TMP/My App/run"
check allow "one existing path with a space in it"       "APP=\"$TMP/My App/run\"; \$APP --version"
check allow "that path built from a variable"            "D=\"$TMP\"; APP=\"\$D/My App/run\"; \$APP --version"
check allow "that path built from a quoted variable"     "D=\"$TMP\"; APP=\"\$D\"/\"My App/run\"; \$APP --version"
check allow "that path from a loop over a glob"          "for s in \"$TMP/My App\"/*; do \$s; done"
check allow "a path with a space under a temp folder"    'D=$(mktemp -d); APP="$D/My App/run"; $APP --version'
HOME="$TMP" check allow "that path under the home folder" 'APP=~/"My App/run"; $APP --version'
check allow "a new value inside braces"                  'G="git -C /srv/app"; { G=git; }; $G status'
check allow "a new value inside a branch"                'G="git -C /srv/app"; if true; then G=git; fi; $G status'
check allow "a new value inside a function"              'G="git -C /srv/app"; f() { G=git; $G status; }; f'
check allow "assignments handed to env"                  'E="A=1 B=2"; env $E make'

echo
echo "THE SHELL DECIDES:"
COMMAND='G="git -C /srv/app"; $G status'
report "$(verdict /bin/bash "$COMMAND")" allow "bash splits the variable, so the same command is fine"
report "$(verdict "" "$COMMAND")" allow "an unknown shell is left alone"
report "$(GUARDRAILS_SHELL=zsh; export GUARDRAILS_SHELL
  printf '{"tool_name":"Bash","tool_input":{"command":"G=\\"git -C /srv\\"; $G status"}}' \
    | SHELL=/bin/bash python3 "$HOOK" 2>/dev/null | grep -o '"deny"')" '"deny"' "GUARDRAILS_SHELL overrides SHELL"

echo
echo "ONLY WHERE THE SHELL IS KNOWN:"
grok='{"toolName":"run_terminal_command","toolInput":{"command":"G=\"git -C /srv\"; $G status"}}'
report "$(printf '%s' "$grok" | SHELL=/usr/bin/zsh python3 "$HOOK" 2>/dev/null | grep -c deny)" 0 "SHELL is not trusted for another harness"
report "$(printf '%s' "$grok" | GUARDRAILS_SHELL=zsh python3 "$HOOK" 2>/dev/null | grep -c deny)" 1 "GUARDRAILS_SHELL turns it on there"

echo
echo "THE DECISION LOG NAMES THE CHECK THAT DECIDED:"
logged() {
  rm -rf "$TMP/state"
  GUARDRAILS_STATE_DIR="$TMP/state" GUARDRAILS_LOG_DECISIONS=1 verdict /usr/bin/zsh "$1" >/dev/null
  python3 -c 'import json, sys; entry = json.load(sys.stdin); print(entry["guard"], entry["decision"])' <"$TMP/state/decisions.jsonl"
}
report "$(logged 'git status')" "pipes allow" "an allowed command is logged as pipes"
report "$(logged 'cmd | head -3; echo $?')" "pipes deny" "a pipe denial is logged as pipes"
report "$(logged "$COMMAND")" "word-split deny" "a word-split denial is logged as word-split"

echo
echo "THE PIPE CHECK STILL RUNS FROM THE SAME HOOK:"
check deny "\$? after a display filter"                  'cmd | head -3; echo $?'
report "$(verdict /bin/bash 'cmd | head -3; echo $?')" deny "and in bash too"

echo
echo "THE PREMISE, in a real zsh:"
if command -v zsh >/dev/null; then
  report "$(zsh -fc 'G="echo hi"; $G there' 2>/dev/null || echo "exit $?")" "exit 127" "zsh does not split an unquoted variable"
  report "$(zsh -fc 'G="echo hi"; ${=G} there')" "hi there" "\${=G} does"
  report "$(zsh -fc 'G=(echo hi); "${G[@]}" there')" "hi there" "so does an array"
  report "$(zsh -fc 'G() { echo hi "$@"; }; G there')" "hi there" "so does a function"
else
  printf '  skip no zsh here\n'
fi

echo
printf '%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
