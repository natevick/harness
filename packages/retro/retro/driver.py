import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import time

from . import check as checkmod
from . import collect, runs

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
PROMPT_TEMPLATE = PACKAGE / "templates" / "run-prompt.md"
RUNBOOK = PACKAGE / "docs" / "runbook.md"


def deliver(cfg, text):
    if not cfg.notify_command:
        print(text)
        return True
    try:
        done = subprocess.run(cfg.notify_command, input=text, text=True, capture_output=True,
                              timeout=cfg.limits.notify_timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"notify failed: {type(exc).__name__}", file=sys.stderr)
        return False
    return done.returncode == 0


def render_prompt(outdir):
    text = PROMPT_TEMPLATE.read_text()
    for key, value in (("{{OUTDIR}}", str(outdir)), ("{{RUNBOOK}}", str(RUNBOOK))):
        text = text.replace(key, value)
    return text


def agent_argv(cfg, prompt, prompt_file, outdir):
    values = {"{prompt}": prompt, "{prompt_file}": str(prompt_file), "{outdir}": str(outdir),
              "{output_dir}": cfg.output_dir}
    out = []
    for part in cfg.agent_command:
        for key, value in values.items():
            part = part.replace(key, value)
        out.append(part)
    return out


def run_agent(cfg, outdir):
    if not cfg.agent_command:
        return None, "agent_command is empty in the config: set the headless command for your harness"
    prompt = render_prompt(outdir)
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


def drive(cfg, args):
    started = time.time()
    try:
        code, outdir = collect.run(cfg, args)
    except Exception as exc:
        deliver(cfg, f"DID-NOT-RUN: the collector crashed ({type(exc).__name__}: {exc})")
        return 1
    digest = runs.manifest_digest(outdir) if outdir and (outdir / "manifest.json").exists() \
        else None
    if code == 3:
        deliver(cfg, f"DID-NOT-RUN: {gate_reasons(outdir)}")
        return 3
    if code != 0:
        deliver(cfg, f"DID-NOT-RUN: the collector exited {code}")
        return 1
    briefing, error = run_agent(cfg, outdir)
    if error:
        deliver(cfg, f"DID-NOT-RUN: {error}")
        return 1
    verdict = checkmod.check(cfg, briefing, started, time.time() + 1, digest)
    if not verdict["ok"]:
        deliver(cfg, f"DID-NOT-RUN: {verdict['message']}")
        return 1
    if briefing == "NO_ALERT":
        mark_outcome(verdict["run_dir"], "NO_ALERT")
        return 0
    if not deliver(cfg, briefing):
        return 1
    mark_outcome(verdict["run_dir"], "DELIVERED")
    print(json.dumps({"outcome": "DELIVERED", "run_dir": verdict["run_dir"]}), file=sys.stderr)
    return 0
