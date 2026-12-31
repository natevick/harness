# retro

A retrospective on an agent's own sessions that cannot be talked into a clean bill of health. Every number is decided in code from transcripts, job logs and PR review feedback. The model reads sessions and judges; it never counts. Last week's retro pre-registers what its adjustments should do to the numbers, and the next weekly run scores them PASS, FAIL or UNMEASURED before it looks at anything new.

Every rule here has a receipt in [`docs/provenance.md`](docs/provenance.md): what failed, what now checks it, and the test that fails if the rule is removed. The method is in [`docs/runbook.md`](docs/runbook.md).

Python 3.10+, standard library only. Transcript adapter shipped: Claude Code. Other harnesses need an adapter (below). It runs fully offline in the test suite; the only network call it ever makes is `gh api -X GET`, and only if you turn PR feedback on.

## How a run works

```text
retro run
  collect   transcripts + job logs + PR feedback + escaped defects  ->  manifest.json, BRIEF.md,
            PR-FEEDBACK.md, ESCAPED-DEFECTS.md
            self-test first; the run gate decides DID-NOT-RUN in code
  agent     headless agent reads the manifest, spawns one reader per cluster, writes
            SYNTHESIS.md and TASKS.md; weekly runs score and pre-register
  check     a freshness, size, cross-reference and did-it-run check on what the agent wrote
  deliver   alert, then OUTCOME-OK (the next window starts where a marked run ended)
```

| Piece | Where | Rule |
| --- | --- | --- |
| Daily check | every day | reads only the window since the last finished run; alerts only when it found something |
| Weekly retro | `weekly_day` in `timezone` | recounts the trailing 7 days in code, scores last week's pre-registered expectations, carries the full task board, pre-registers the next week, always alerts |
| Run gate | collector | a blind root, a reversed window, no parseable timestamp or an unreadable file is DID-NOT-RUN, never a quiet day |
| Sources | `retro/sources.py` | each returns metrics, a status and optional files; `-1` scores UNMEASURED, never zero |
| Kill rule | `retro adjudicate`, `retro renew` | three weekly runs with no adopted change retires the job |

## Install

```sh
./packages/retro/install.sh --harness claude-code          # stages ~/.harness/retro
./install.sh --harness claude-code --skip-guardrails --with-retro   # same, from the repo root
```

The installer stages `bin/`, `retro/`, `templates/` and `docs/`, writes `config.json` from the example if there is none, and prints the schedule line. It never edits a crontab, agent instructions, settings or hooks. An empty or missing target is fine. A target that holds anything else is refused, with or without `--force`; `--force` only replaces an existing retro install (code only, keeping `config.json`, `runs/` and `state/`). `/` and your home directory are always refused. Flags: `--harness`, `--target` (or `$HARNESS_RETRO_HOME`), `--force`, `-h`.

## Use

```sh
~/.harness/retro/bin/retro --config ~/.harness/retro/config.json self-test
~/.harness/retro/bin/retro --config ~/.harness/retro/config.json collect --dry-run
~/.harness/retro/bin/retro --config ~/.harness/retro/config.json run
~/.harness/retro/bin/retro --config ~/.harness/retro/config.json adjudicate --date 2026-03-01 --empty-weeks 1
~/.harness/retro/bin/retro --config ~/.harness/retro/config.json renew
~/.harness/retro/bin/retro --config ~/.harness/retro/config.json steering-check --labels labels.jsonl
~/.harness/retro/bin/retro --config ~/.harness/retro/config.json fix watch
~/.harness/retro/bin/retro --config ~/.harness/retro/config.json pr-state owner/repo#12
```

Runnable offline example with synthetic transcripts and a fake `gh`: `bash packages/retro/example/run.sh`.

## The fix session

With `fix.enabled`, a finished run opens one agent session that takes the first open row it can reproduce and turns it into one PR, ready for review. You get a link to review, not a task list to start. It never merges. See [the runbook](docs/runbook.md#the-fix-session).

## Config

One JSON file; unknown keys and wrong types are errors, so a typo cannot silently fall back to a default. Relative paths resolve against the file. [`templates/config.example.json`](templates/config.example.json) is the starting point.

| Key | Meaning |
| --- | --- |
| `transcripts.adapter`, `.root` | which adapter reads the sessions, and where they live |
| `output_dir`, `state_dir` | run directories and the history file |
| `timezone`, `weekly_day` | which local date is the weekly run (default `UTC`, `sunday`) |
| `own_run_marker` | a string in the retro's own prompt, so it never counts itself as evidence |
| `unattended_prompt_regex` | a first prompt that matches is an unattended job, not the operator. Default matches nothing; the example config shows one convention |
| `launcher_prompt_regex` | a prompt that matches is a launcher or handoff template, not an operator turn, for steering. Default matches nothing |
| `steering.*` | `enabled`, the hand-labelled `labels` file and the gate (`min_precision`, `min_recall`, `min_true_steers`). Indicative until a labelled sample clears the gate |
| `escaped_defects.enabled` | escaped defects per merged PR. Off by default; uses the `pr_feedback` author, owners and `gh` command |
| `markers`, `marker_source_dir` | strings a guard prints, counted as `marker_<name>`, and the source that must still emit them |
| `job_logs.dir`, `.glob` | cron or job logs scanned for failures, `command not found` and DID-NOT-RUN |
| `pr_feedback.*` | author, owner allowlist, trusted bots, our own bots, `gh` command, and a different command per owner (`owner_commands`). Off by default |
| `site_notes` | a file with your site's own rules, named in the retro's prompt and the reader brief |
| `operator_status` | the word your board uses for a row waiting on the operator (default `operator`) |
| `metric_aliases` | old metric name to new, so an expectation written under the old name is still scored |
| `limits.*` | every threshold in the runbook, with the default shown there |
| `run_dir_prefix` | what run directories are called before the date (default `retro-`) |
| `fix.*` | the fix session: `enabled`, the `session_command` that opens it (`{prompt}`, `{brief}`, `{name}`, `{session_id}`), the `repos` it may open a PR in, `skip_sections` (board headings left to the operator), `max_open_prs`, `max_skips`, `overdue_minutes`, `abandoned_days`. Off by default |
| `agent_command`, `notify_command` | the headless command (`{prompt}`, `{prompt_file}`, `{outdir}`, `{output_dir}`) and where the alert goes on stdin |

## Adding a harness

An adapter is a class with a `name`, `files(root) -> (sessions, subagent_logs, errors)`, where `errors` lists directories that could not be read and `events(path)`, registered in `retro/adapters.py`. `events` yields one dict per record:

```text
when        epoch seconds, or None when the record has no parseable timestamp
role        human | synthetic | assistant | system | other
text        the prompt text for human and synthetic records
typed       a human prompt without its pasted blocks, or the paste when there is nothing else; steering reads it, and falls back to text when it is missing
raw         the raw line, scanned for markers on every record except assistant
origin_known  True when the record says where the prompt came from
queued      True for a message the operator queued while the agent was mid-turn
source_uuid the uuid a queued message was delivered under, used to count it once
model       the model that answered, or None
message_id  the response a record belongs to, or None; records that share one are one model call
uuid, parent, commands
tool_uses   [{id, name}]
tool_results [{id, is_error, text}]
```

`human` is a real prompt from a person; `synthetic` is a user-role record that is not (hook output, an interrupt, a summary). Getting that split wrong inflates every correction count, so the self-test pins it for the shipped adapter and a new adapter should ship the same two-sided fixtures. List-form content is read block by block, so a typed block next to a reminder block is one human turn and a record flagged `isMeta` or `isCompactSummary` is never one.

## Adding a measure

A source is a function in `retro.sources.REGISTRY` that takes `ctx` (`cfg`, `start`, `end`, `sessions`, `cursor`) and returns `metrics`, `status` (`MEASURED`, `UNMEASURED`, `DISABLED`), `reasons`, `section` (a synthesis heading the check will require, or `None`), `alert_reasons` and `files`. Metric names must not collide. A source that should be recounted over the trailing 7 days on a weekly run must also be listed in `sources.WEEKLY_RECOUNT`; otherwise its weekly metric covers only the latest window. The runbook's expectation grammar can score any key it returns.

## Tests

```sh
bash packages/retro/tests/run.sh
```

Offline. A tripwire `gh` is first on `PATH` in every test and the suite fails if it is reached. Fixture transcripts under `tests/fixtures/` are synthetic.
