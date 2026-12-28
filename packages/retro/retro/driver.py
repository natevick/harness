import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import time

from . import check as checkmod
from . import collect, fixer, runs
from .command import FAILED_AND_TOLD, deliver, fill, render, site_notes

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
PROMPT_TEMPLATE = PACKAGE / "templates" / "run-prompt.md"
RUNBOOK = PACKAGE / "docs" / "runbook.md"


def render_prompt(cfg, outdir):
    return render(PROMPT_TEMPLATE, {"{{OUTDIR}}": str(outdir), "{{RUNBOOK}}": str(RUNBOOK),
                                    "{{OWN_RUN_MARKER}}": cfg.own_run_marker,
                                    "{{SITE_NOTES}}": site_notes(cfg)})


def agent_argv(cfg, prompt, prompt_file, outdir):
    return fill(cfg.agent_command, {
        "{prompt}": prompt, "{prompt_file}": str(prompt_file), "{outdir}": str(outdir),
        "{output_dir}": cfg.output_dir})


def run_agent(cfg, outdir):
    if not cfg.agent_command:
        return None, "agent_command is empty in the config: set the headless command for your harness"
    prompt = render_prompt(cfg, outdir)
    prompt_file = outdir / "RUN-PROMPT.md"
    prompt_file.write_text(prompt)
    try:
        done = subprocess.run(agent_argv(cfg, prompt, prompt_file, outdir), capture_output=True,
                              text=True, timeout=cfg.limits.agent_timeout, stdin=subprocess.DEVNULL,
                              env={**os.environ, "HARNESS_RETRO_CONFIG": cfg.path})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"the agent did not finish: {type(exc).__name__}"
    if done.returncode != 0:
        return None, f"the agent exited {done.returncode}: {' '.join(done.stderr.split())[:200]}"
    return done.stdout.strip(), None


def gate_reasons(outdir):
    manifest = runs.read_manifest(outdir) or {}
    return "; ".join((manifest.get("run_gate") or {}).get("reasons") or []) or "run gate failed"


def mark_outcome(run_dir, outcome):
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (pathlib.Path(run_dir) / runs.OUTCOME_MARKER).write_text(f"{outcome} {stamp}\n")


def open_fix_session(cfg, args, run_dir):
    return 0 if args.dry_run else fixer.launch(cfg, run_dir)


def did_not_run(cfg, why, logged=False):
    text = f"DID-NOT-RUN: {why}"
    if not logged:
        print(text, file=sys.stderr)
    return FAILED_AND_TOLD if deliver(cfg, text) else 1


def drive(cfg, args):
    started = time.time()
    try:
        code, outdir = collect.run(cfg, args)
    except Exception as exc:
        return did_not_run(cfg, f"the collector crashed ({type(exc).__name__}: {exc})")
    digest = runs.manifest_digest(outdir) if outdir and (outdir / "manifest.json").exists() \
        else None
    if code == 3:
        return did_not_run(cfg, gate_reasons(outdir), logged=True)
    if code != 0:
        return did_not_run(cfg, f"the collector exited {code}")
    briefing, error = run_agent(cfg, outdir)
    if error:
        return did_not_run(cfg, error)
    verdict = checkmod.check(cfg, briefing, started, time.time() + 1, digest)
    if not verdict["ok"]:
        return did_not_run(cfg, verdict["message"])
    if briefing in ("", "NO_ALERT"):
        mark_outcome(verdict["run_dir"], "NO_ALERT")
        return open_fix_session(cfg, args, verdict["run_dir"])
    if not deliver(cfg, briefing):
        return 1
    mark_outcome(verdict["run_dir"], "DELIVERED")
    print(json.dumps({"outcome": "DELIVERED", "run_dir": verdict["run_dir"]}), file=sys.stderr)
    return open_fix_session(cfg, args, verdict["run_dir"])
