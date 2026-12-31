# harness-guardrails

[![tests](https://github.com/natevick/harness-guardrails/actions/workflows/test.yml/badge.svg)](https://github.com/natevick/harness-guardrails/actions/workflows/test.yml)

These are rules a model cannot talk itself out of. Every guard exists because of a specific failure, recorded in [`docs/provenance.md`](docs/provenance.md). They come from running agents on real work, and from reading how the harnesses actually behave.

Python 3.10+, standard library only. One core, adapters for Claude Code, Codex CLI, Kimi Code, grok, and Cursor. Kimi has not been probed live; the coverage table says so. Cursor's contract and what a cloud agent actually ran are in [`docs/cursor.md`](docs/cursor.md).

The comments guard is the reason this repo exists. A Claude Code hook on `Write|Edit` saw **1 of 116** file writes in a measured session. The other 115 arrived as shell heredocs. A hook that reports no violations because it never saw the writes is not a hook.

## The guards

| Guard | Fires on | Verdict |
| --- | --- | --- |
| `comments` | a comment or docstring added by a file write, a shell heredoc, a `git apply` patch, or a Codex patch | deny |
| `pipes` | reading `$?` after piping into `head`/`tail`/`wc`/`cut`/… | deny |
| `word-split` | in zsh only: running a variable that holds a command and its arguments, as in `G="git -C dir"; $G status`. zsh does not split it, so nothing runs. It shares the `pipes` hook and reads `SHELL`; set `GUARDRAILS_SHELL=bash` if your zsh turns on `sh_word_split` | deny |
| `pkill` | `pkill -f`, which matches the shell running it; and any kill by name or user: `pkill` other than `-g`/`-P`/`-s` with numeric ids, `killall`, `kill` of `$PPID` or of a PID the same command looked up with `ps`/`pgrep`/`pidof`, even through a variable | deny (`pgrep -f` warns) |
| `review_brevity` | an over-budget PR body, review, comment, commit message or chat message | deny |
| `brevity` | a reply over the prose-word budget | nudge at next prompt; deny at stop past 2x |
| `commitment` | "I'll do X" with no cron, task, file, PR or explicit downgrade | deny at stop |
| `truncation` | a command whose output landed exactly on its own `head -n` cap | warn |
| `goals` | an unbounded finish (a cited, checkable, or capped until-clause is not one), a missing done-means spec, or a done claim whose checks fail | warn at prompt-submit; block on the edit and at stop |
| `delegation` | 30 consecutive shell calls with no subagent | warn |
| `duplicates` | a new copied block of code, via jscpd | fail the CI command |
| `catch-ignore` | an empty or no-op `catch` / `except` / `rescue` | fail the CI command |

`duplicates` and `catch-ignore` are not hooks. A repo opts in with a config file and runs one command in CI. Wiring, thresholds, baselines, and the line markers are below.

Done-means, including what is enforced and what is only recorded, is [`docs/done-means.md`](docs/done-means.md).

## Coverage

`live` = probed in [`RESULTS.md`](tests/live/RESULTS.md), which covers only `pipes` on a pre-shell
event. `doc` = documented, not probed. `silent` = unregistered, because the harness cannot act on
it. See [`docs/harnesses.md`](docs/harnesses.md).

| Guard | Claude Code 2.1.259 | Codex 0.144.5 | Kimi Code 0.31.0 | grok 1.0.5 |
| --- | --- | --- | --- | --- |
| `pipes` | enforced (live) | enforced (live) | enforced (doc) | enforced (live) |
| `word-split` | enforced (doc) | off until `GUARDRAILS_SHELL=zsh` | off until `GUARDRAILS_SHELL=zsh` | off until `GUARDRAILS_SHELL=zsh` |
| `pkill` | enforced (doc) | enforced (doc) | enforced (doc) | enforced (doc) |
| `comments` | enforced (doc) | enforced (doc, patch parsed) | enforced (doc) | enforced (doc) |
| `review_brevity` | enforced (doc) | enforced (doc) | enforced (doc) | enforced (doc) |
| `brevity` | enforced (doc) | enforced (doc) | **silent** — no stop text | enforced (doc) |
| `commitment` | enforced (doc) | enforced (doc) | **silent** — no stop text | enforced (doc) |
| `truncation` | warns (doc) | warns (doc) | **silent** — fire-and-forget | **silent** — passive in 1.0.5 |
| `goals` | edit and stop block (doc); prompt warns | edit and stop block (doc); prompt warns | blocks on edits (doc); prompt unverified | edits block (doc); prompt **silent** |
| `delegation` | warns (doc) | warns (doc) | unverified | **silent** — no warn channel |

grok loads Claude settings hooks unchanged but sends **camelCase**: an unported Claude hook parses
nothing and fails open. A live control hook read zero commands while ours denied the same call.

Cursor cloud agents load `.cursor/hooks.json` and, in the VM this was captured on, also
`.claude/settings.json`. The Claude file is rewritten onto Cursor events but the script still
sees `tool_name: "Shell"`. The hookjson adapter allow-exits that payload. `adapters/cursor/`
denies it. `~/.cursor/hooks.json` did not fire. Details and the guard map are in
[`docs/cursor.md`](docs/cursor.md).

## Install

```sh
./install.sh --harness claude-code --target ~/.claude/settings.json --force
# or from monorepo root: ../../install.sh --harness claude-code --target ~/.claude/settings.json --force
./install.sh --harness cursor --target .cursor/hooks.json --force
```


```sh
adapters/hookjson/install.sh --harness codex
adapters/hookjson/install.sh --harness codex --target .codex/hooks.json
```

Harnesses: `claude-code`, `codex`, `kimi`, `grok`, `cursor`. No `--target` prints the snippet; an existing
file needs `--force`, which backs it up and replaces this pack's entries by script name. Python
3.10+ is checked first and the checkout path is quoted. Adapt the `claude-code` MCP matcher to
your server names.

## Repo checks

One command runs every guard the repo has turned on:

```sh
npm ci --prefix packages/guardrails
python3 packages/guardrails/check.py --config packages/guardrails/simplicity.json
```

Paths inside the config are relative to the config file. A guard with `"enabled": false`, or no section at all, does not run. Copy `simplicity.json` into the repo that wants the checks, point `paths` at the tree to scan, and call that same command from CI.

`duplicates` shells out to [jscpd](https://github.com/kucherenko/jscpd) (`minLines`, `minTokens`). It fails when a clone is not in the baseline file. The message names both blocks and says to extract one shared helper. Refresh the baseline from a clean tree:

```sh
python3 packages/guardrails/check.py duplicates \
  --root . --min-lines 5 --min-tokens 50 \
  --baseline packages/guardrails/simplicity/duplicates-baseline.json \
  --update-baseline
```

`catch-ignore` is a per-language scan of JS/TS, Python, Ruby, Java, and Elixir. An empty body fails, and so does a body that only passes, assigns a literal, increments, continues, or returns nothing. A body that rethrows, logs, or returns a value does not. The message says to handle it, rethrow it, or delete the try. Entries in the catch baseline carry a `reason`; an entry without one fails the command.

This repo's own comment rule forbids a new comment in product code, so clones and swallows already on main are grandfathered in the baseline files. A repo that allows comments can mark one site instead: `duplicate-ok: <reason>` on both copies, or `catch-ignore-ok: <reason>` on the catch line. The reason is required.

JSON files, `node_modules`, and this package's `tests/fixtures` are ignored by `simplicity.json`. The bench task and its reference solution are ignored by the duplicate check because they are a paired copy on purpose.

Not enforced: two of the four Ruby ENV save/restore variants in the Oct 22 review are not the same tokens as the shared loop. The check fails on the identical pair only. Treating the other two spellings as the same logic is a judgment.

## Tests

```sh
tests/run.sh        # offline, no tokens
tests/live/run.sh   # real harness turns, spends tokens
```

The offline runner uses a temporary state directory and fails any test file that produces no
pass/fail summary — a suite that reports nothing because it ran nothing.

## Configuration

| Variable | Default | Effect |
| --- | --- | --- |
| `GUARDRAILS_STATE_DIR` | `${XDG_STATE_HOME:-$HOME/.local/state}/harness-guardrails` | counters, logs, decision trail |
| `GUARDRAILS_HARNESS` | detected | force the output shape |
| `GUARDRAILS_LOG_DECISIONS` | unset | also record allows in `decisions.jsonl` |
| `GUARDRAILS_BREVITY_BUDGET` | `150` | prose words per reply |
| `GUARDRAILS_BREVITY_BLOCK_AT` | `2.0` | multiple of the budget past which a reply is blocked; `0` never blocks, only records |
| `GUARDRAILS_BREVITY_FLUSH_WAIT` | `2` | seconds to wait for a transcript flush |
| `GUARDRAILS_COMMENT_MAX_RUN` | `0` | longest run of added comment lines allowed |
| `GUARDRAILS_COMMENT_EXEMPT` | `/tmp/` | colon-separated exempt path prefixes |
| `GUARDRAILS_DOCSTRING_OWNERS` | unset | comma-separated GitHub owners; docstrings (Elixir, Python, JSDoc, Go) are allowed in a checkout with a remote under one of them, inline comments still are not |
| `GUARDRAILS_PR_BODY_WORDS` | `400` | PR body budget |
| `GUARDRAILS_REVIEW_BODY_WORDS` | `200` | review body budget |
| `GUARDRAILS_REVIEW_COMMENT_WORDS` | `150` | inline review comment budget |
| `GUARDRAILS_COMMIT_BODY_WORDS` | `200` | commit message budget |
| `GUARDRAILS_MESSAGE_WORDS` | `150` | comment, chat and notification budget |
| `GUARDRAILS_ALLOW_LONG_REVIEW` | unset | stand the outbound-brevity guard down |
| `GUARDRAILS_ALLOW_PKILL_F` | unset | allow `pkill -f` with no name selected; the name gate has no override |
| `GUARDRAILS_COMMITMENT_MECHANISMS` | `crontab,cron,CronCreate,ScheduleWakeup,/loop,TASKS.md` | names that count as a mechanism |
| `GUARDRAILS_COMMAND_WRAPPERS` | unset | wrapper commands to look past before `gh`/`git` |
| `GUARDRAILS_NOTIFY_COMMANDS` | unset | commands whose `--notify` text is budgeted |
| `GUARDRAILS_COMMITMENT_MECHANISMS` | `crontab,cron,scheduled,/loop` | comma-separated names that count as a mechanism |
| `GUARDRAILS_COMMAND_WRAPPERS` | empty | wrapper commands to look through before `gh`/`git` |
| `GUARDRAILS_NOTIFY_COMMANDS` | empty | commands whose `--notify` text is budgeted |
| `GUARDRAILS_DONE_MEANS` | `done-means.json` in the work tree | `off` stands the gate down; any other value is the spec path |
| `GUARDRAILS_DONE_BASE` | `origin/main`, else `main`, else `HEAD` | git rev for path diffs and the revert |

`decisions.jsonl` stores a truncated SHA-256 of the command, not the command; state files are 0600
in a 0700 directory. Shell writes needing expansion are out of scope — see
[`docs/harnesses.md`](docs/harnesses.md).

## Adding a harness

See [`adapters/README.md`](adapters/README.md).

## Licence

MIT.
