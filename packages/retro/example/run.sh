#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
pkg="$(dirname "$here")"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
retro=("$pkg/bin/retro" --config "$work/config.json")
until_flag=(--until 2026-03-02T09:00:00Z --days 1 --kind daily)

cat >"$work/config.json" <<JSON
{
  "transcripts": {"root": "$pkg/tests/fixtures/transcripts"},
  "unattended_prompt_regex": "^\\\\[unattended\\\\]",
  "output_dir": "$work/runs",
  "state_dir": "$work/state",
  "markers": {"comments": "GUARD-DEMO-COMMENTS"},
  "marker_source_dir": "$pkg/tests/fixtures/guards",
  "pr_feedback": {
    "enabled": true,
    "author": "demo-user",
    "owners": ["demo-org"],
    "trusted_bots": ["scanner[bot]"],
    "gh_command": "$pkg/tests/fixtures/fake-gh"
  }
}
JSON

export FAKE_GH_MODE=data FAKE_GH_LOG="$work/gh.log"
job_start=$(( $(date +%s) - 5 ))

printf '== 1. the instruments prove themselves first\n'
"${retro[@]}" self-test

printf '\n== 2. collect: every number is decided in code\n'
"${retro[@]}" collect "${until_flag[@]}"
run_dir="$(find "$work/runs" -maxdepth 1 -name 'retro-*' | head -1)"
python3 - "$run_dir/manifest.json" <<'PY'
import json
import sys

manifest = json.load(open(sys.argv[1]))
metrics = manifest["metrics"]
print({k: metrics[k] for k in ("tool_calls", "tool_errors", "operator_messages", "marker_comments",
                               "pr_feedback_human", "pr_feedback_bot", "job_log_failures")})
print("marker drift:", manifest["marker_drift"]["drifted"], "| alert reasons:",
      manifest["alert_known_reasons"])
print("own run excluded:", manifest["own_run_sessions_excluded"])
PY
printf 'gh calls made by the collector: %s\n' "$(wc -l <"$work/gh.log" | tr -d ' ')"

printf '\n== 3. check before any synthesis exists: a run that did nothing cannot read as clean\n'
if printf 'NO_ALERT' | "${retro[@]}" check --job-start "$job_start"; then
  printf 'unexpected pass\n' >&2
  exit 1
fi

printf '\n== 4. a synthesis, tasks and one cluster report, as the agent would write them\n'
{ printf 'Two interactive sessions and one unattended job were in the window. Two of the two\n'
  printf 'eligible sessions were read and none were left unread. The operator corrected a false\n'
  printf '"the suite passes" claim in the first session; the job failed with a KeyError.\n'
  printf 'This is a quiet day by count (3 transcripts), so it proves nothing about the week.\n\n'
  printf '## PR feedback\nMEASURED: 2 human, 1 bot, 0 self. One CHANGES_REQUESTED review.\n\n'
  printf 'Alert: yes — reviewer feedback on one PR\n'; } >"$run_dir/SYNTHESIS.md"
printf '| id | task | status |\n|---|---|---|\n| T1 | stop claiming a suite passed without running it | todo |\n' >"$run_dir/TASKS.md"
for _ in $(seq 1 40); do printf 'Session finding with a pointer: demo-session 10:04.\n'; done >"$run_dir/A-demo-app.md"
shorts="$(python3 -c 'import json,sys; print(" ".join(e["short"] for e in json.load(open(sys.argv[1]))["sources"].values() if "short" in e))' "$run_dir/manifest.json")"
"${retro[@]}" check --job-start "$job_start" <<<"One reviewer finding on a PR, see $run_dir. $shorts"
