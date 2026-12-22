#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

home_dir="${HARNESS_RETRO_HOME:-$HOME/.harness/retro}"
harness=""
marker=".harness-retro-install"
force=0

usage() {
  cat <<USAGE
usage: install.sh --harness <name> [--target <dir>] [--force]

  Stages the retro under a local home: bin/, retro/, templates/, docs/. Writes
  config.json from the example if none exists. Does NOT edit a crontab, agent
  instructions, settings, or hooks. Prints the schedule line for you to add.

  --harness  claude-code (the only transcript adapter shipped; codex, kimi,
             grok and cursor need an adapter, see README)
  --target   destination (default: \$HARNESS_RETRO_HOME or ~/.harness/retro)
  --force    replace the staged code. config.json, runs/ and state/ are never
             touched.
USAGE
}

while [ $# -gt 0 ]; do
  flag="$1"
  shift
  case "$flag" in
    -h|--help) usage; exit 0 ;;
    --force) force=1 ;;
    --harness|--target)
      [ $# -gt 0 ] || { printf '%s needs a value\n' "$flag" >&2; exit 2; }
      if [ "$flag" = "--harness" ]; then harness="$1"; else home_dir="$1"; fi
      shift ;;
    *) printf 'unknown argument: %s\n' "$flag" >&2; usage >&2; exit 2 ;;
  esac
done

case "$harness" in
  claude-code) ;;
  codex|kimi|grok|cursor)
    printf 'no transcript adapter for %s yet; the retro reads claude-code transcripts only\n' "$harness" >&2
    exit 2 ;;
  *) usage >&2; exit 2 ;;
esac

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
  printf 'python3 3.10 or newer is required\n' >&2
  exit 2
fi

mkdir -p "$home_dir"
real_home="$(cd "$home_dir" && pwd -P)"
if [ "$real_home" = "/" ] || [ "$real_home" = "$(cd "$HOME" && pwd -P)" ]; then
  printf 'refusing %s: it is / or your home directory; pass a dedicated --target\n' "$real_home" >&2
  exit 2
fi
home_dir="$real_home"

if [ -n "$(ls -A "$home_dir")" ]; then
  if [ ! -f "$home_dir/$marker" ]; then
    printf '%s is not empty and is not a retro install; nothing was changed\n' "$home_dir" >&2
    exit 3
  fi
  if [ "$force" -ne 1 ]; then
    printf '%s already holds a retro install; pass --force to replace the code\n' "$home_dir" >&2
    exit 3
  fi
fi

rm -rf "${home_dir:?}/bin" "${home_dir:?}/retro" "${home_dir:?}/templates" "${home_dir:?}/docs"
cp -R "$here/bin" "$here/retro" "$here/templates" "$here/docs" "$home_dir/"
cp "$here/README.md" "$home_dir/README.md"
printf 'staged by packages/retro/install.sh\n' >"$home_dir/$marker"
find "$home_dir" -name __pycache__ -type d -prune -exec rm -rf {} +

if [ -e "$home_dir/config.json" ]; then
  printf 'kept existing %s\n' "$home_dir/config.json"
else
  python3 - "$here/templates/config.example.json" "$home_dir" <<'PY'
import json
import sys

config = json.load(open(sys.argv[1]))
config["output_dir"] = f"{sys.argv[2]}/runs"
config["state_dir"] = f"{sys.argv[2]}/state"
json.dump(config, open(f"{sys.argv[2]}/config.json", "w"), indent=2)
PY
  printf 'wrote %s\n' "$home_dir/config.json"
fi

cat <<MSG
retro staged at $home_dir

Next (manual):
  1. Read $home_dir/docs/runbook.md
  2. Edit $home_dir/config.json (transcript root, pr_feedback, notify_command)
  3. Prove the instruments: $home_dir/bin/retro --config $home_dir/config.json self-test
  4. Rehearse: $home_dir/bin/retro --config $home_dir/config.json collect --dry-run
  5. Add the schedule yourself (this installer never edits a crontab):
       0 9 * * *  $home_dir/bin/retro --config $home_dir/config.json run
MSG
