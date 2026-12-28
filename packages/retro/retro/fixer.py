import json
import os
import pathlib
import re
import subprocess
import sys
import time
import uuid

from . import command, prfeedback, runs

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
BRIEF_TEMPLATE = PACKAGE / "templates" / "fix-brief.md"
LEDGER = "fix-ledger.jsonl"
PR_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
SURVIVED = re.compile(r"survived \d+")
FINISHED = ("pr", "none")


class FixError(Exception):
    pass


def ledger_path(cfg):
    return pathlib.Path(cfg.state_dir) / LEDGER


def ledger(cfg):
    path = ledger_path(cfg)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def record(cfg, event, **fields):
    path = ledger_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps({"event": event, "at": time.time(), **fields}, ensure_ascii=False) + "\n")


def of(events, *names):
    return [e for e in events if e["event"] in names]


def sections(text):
    heading, lines = "", []
    for line in text.splitlines():
        if line.startswith("#"):
            yield heading, "\n".join(lines)
            heading, lines = line.lstrip("# ").strip(), []
        else:
            lines.append(line)
    yield heading, "\n".join(lines)


def board(cfg, run_dir):
    last, _, dailies = runs.previous_retro(cfg, runs.key(cfg, run_dir)[0], run_dir, True)
    rows = {}
    for path in [*([last] if last else []), *dailies, run_dir]:
        tasks = path / "TASKS.md"
        if not tasks.exists():
            continue
        for section, body in sections(tasks.read_text(errors="replace")):
            for row in runs.parse_tasks(body, cfg.operator_status):
                before = rows.get(row["id"])
                status = SURVIVED.sub("", row["status"])
                rows[row["id"]] = {
                    "id": row["id"], "task": row["task"], "status": row["status"],
                    "section": section, "source": str(tasks), "new": before is None,
                    "changed": bool(before) and SURVIVED.sub("", before["status"]) != status}
    here = str(run_dir / "TASKS.md")
    for row in rows.values():
        row["new"], row["changed"] = (row[k] and row["source"] == here for k in ("new", "changed"))
    if runs.dir_kind(run_dir) == "weekly":
        return [r for r in rows.values() if r["source"] == here]
    return list(rows.values())


def working(cfg, events, now=None):
    now = time.time() if now is None else now
    finished = {e["launch"] for e in of(events, *FINISHED)}
    return [e["launch"] for e in of(events, "launch") if e["launch"] not in finished
            and now - e["at"] < cfg.fix.abandoned_days * 86400]


def handled(cfg, events):
    done = {row for e in of(events, "pr") for row in e["rows"]}
    live = working(cfg, events)
    return done | {e["row"] for e in of(events, "skip")} \
        | {e["row"] for e in of(events, "claim") if e["launch"] in live}


def queue(cfg, run_dir):
    skip = [re.compile(pattern, re.I) for pattern in cfg.fix.skip_sections]
    taken, seen = handled(cfg, ledger(cfg)), runs.first_seen_dates(cfg)
    rows = [dict(r, first_seen=seen.get(r["id"])) for r in board(cfg, run_dir)
            if runs.status_head(r["status"]) == "todo" and r["id"] not in taken
            and not any(p.search(r["section"]) for p in skip)]
    return sorted(rows, key=lambda r: (0 if r["new"] else 1 if r["changed"] else 2,
                                       r["first_seen"] or "", int(r["id"][1:])))


def pr_state(cfg, url):
    hit = PR_URL.fullmatch(url)
    if not hit:
        raise FixError(f"not a pull request URL: {url}")
    if hit.group(1) not in cfg.fix.repos:
        raise FixError(f"{hit.group(1)} is not in fix.repos")
    try:
        pull = prfeedback.gh_runner(cfg)(f"repos/{hit.group(1)}/pulls/{hit.group(2)}")
    except prfeedback.GhError as exc:
        raise FixError(f"could not read {url}: {exc}")
    if pull.get("merged"):
        return "merged"
    if pull.get("state") != "open":
        return "closed"
    return "draft" if pull.get("draft") else "open"


def waiting_prs(cfg):
    events = ledger(cfg)
    settled = {e["pr"] for e in of(events, "settled")}
    out = []
    for url in dict.fromkeys(e["pr"] for e in of(events, "pr") if e["pr"] not in settled):
        try:
            state = pr_state(cfg, url)
        except FixError as exc:
            print(f"fix: counting {url} as open: {exc}", file=sys.stderr)
            state = "unknown"
        if state in ("merged", "closed"):
            record(cfg, "settled", pr=url, state=state)
        else:
            out.append(url)
    return out


def outcomes(cfg):
    events = ledger(cfg)
    settled = {e["pr"]: e["state"] for e in of(events, "settled")}
    words = {"merged": "done", "closed": f"{cfg.operator_status} · fix PR closed unmerged"}
    out = {e["row"]: f"todo · fix session skipped it: {e['reason']}" for e in of(events, "skip")}
    for event in of(events, "pr"):
        state = settled.get(event["pr"])
        out.update({row: f"{words[state]} · {event['pr']}" if state else f"pr({event['pr']})"
                    for row in event["rows"]})
    return out


def open_session(cfg, name, run_dir, rows):
    folder = pathlib.Path(cfg.state_dir) / "fix" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "queue.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    brief, session_id = folder / "BRIEF.md", str(uuid.uuid4())
    retro = f"{PACKAGE / 'bin' / 'retro'} --config {cfg.path} fix"
    brief.write_text(command.render(BRIEF_TEMPLATE, {
        "{{QUEUE}}": str(folder / "queue.json"), "{{RUN_DIR}}": str(run_dir), "{{LAUNCH}}": name,
        "{{RETRO}}": retro, "{{REPOS}}": ", ".join(cfg.fix.repos),
        "{{MAX_SKIPS}}": str(cfg.fix.max_skips)}))
    argv = command.fill(cfg.fix.session_command, {
        "{prompt}": f"Your task brief is {brief}. Read it and carry it out.",
        "{brief}": str(brief), "{name}": name, "{session_id}": session_id})
    try:
        done = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=cfg.limits.session_open_timeout,
                              env={**os.environ, "HARNESS_RETRO_CONFIG": cfg.path})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FixError(f"session command failed: {type(exc).__name__}")
    if done.returncode != 0:
        raise FixError(f"session command exited {done.returncode}: "
                       f"{' '.join(done.stderr.split())[:200]}")
    return session_id


def launch(cfg, run_dir):
    if not cfg.fix.enabled:
        return 0
    try:
        return start(cfg, pathlib.Path(run_dir).resolve())
    except Exception as exc:
        text = ("The fix session did not open, so there is no fix PR today: "
                f"{type(exc).__name__}: {exc}")
        print(f"fix: {text}", file=sys.stderr)
        return command.FAILED_AND_TOLD if command.deliver(cfg, text) else 1


def start(cfg, run_dir):
    if not runs.key(cfg, run_dir):
        raise FixError(f"{run_dir} is not a retro run directory")
    if any(e["run_dir"] == str(run_dir) for e in of(ledger(cfg), "launch")):
        print(f"fix: a session was already opened for {run_dir.name}")
        return 0
    waiting, open_sessions = waiting_prs(cfg), working(cfg, ledger(cfg))
    if len(waiting) + len(open_sessions) >= cfg.fix.max_open_prs:
        record(cfg, "held", run_dir=str(run_dir), prs=waiting, sessions=open_sessions)
        text = "\n".join([*waiting, *open_sessions, "", "No new fix session today: the PRs and "
                          "sessions above are still open. Needed from you: merge or close a PR, or "
                          "look at a session that has stopped."])
        return 0 if command.deliver(cfg, text) else 1
    rows = queue(cfg, run_dir)
    if not rows:
        record(cfg, "empty", run_dir=str(run_dir))
        print("fix: no open row to work on")
        return 0
    name = "retro-fix-" + run_dir.name[len(cfg.run_dir_prefix):]
    session_id = open_session(cfg, name, run_dir, rows)
    record(cfg, "launch", launch=name, run_dir=str(run_dir), session_id=session_id)
    print(f"fix: opened {name} with {len(rows)} rows")
    return 0


def queued_ids(cfg, name):
    if not any(e["launch"] == name for e in of(ledger(cfg), "launch")):
        raise FixError(f"no fix session named {name}")
    folder = pathlib.Path(cfg.state_dir) / "fix" / name
    return {row["id"] for row in json.loads((folder / "queue.json").read_text())}


def require_queued(cfg, name, rows):
    unknown = sorted(set(rows) - queued_ids(cfg, name))
    if unknown or not rows:
        raise FixError(f"not in the queue of {name}: {', '.join(unknown) or 'no row given'}")


def done(cfg, name, rows, url, summary):
    require_queued(cfg, name, rows)
    if any(e["pr"] == url for e in of(ledger(cfg), "pr")):
        print(f"fix: {url} was already handed over")
        return 0
    state = pr_state(cfg, url)
    if state != "open":
        raise FixError(f"{url} is {state}, not open and ready for review")
    text = (f"{url}\n{summary}\nCloses {', '.join(rows)} on the retro board.\n"
            f"Needed from you: review it, then say merge or what to change in {name}.")
    if not command.deliver(cfg, text):
        raise FixError("the alert was not delivered; run this again")
    record(cfg, "pr", launch=name, rows=rows, pr=url, summary=summary)
    return 0


def claim(cfg, name, row):
    require_queued(cfg, name, [row])
    record(cfg, "claim", launch=name, row=row)
    return 0


def skip(cfg, name, row, reason):
    require_queued(cfg, name, [row])
    record(cfg, "skip", launch=name, row=row, reason=reason)
    return 0


def none(cfg, name, reason):
    queued_ids(cfg, name)
    if not command.deliver(cfg, f"No fix PR from {name}: {reason}"):
        raise FixError("the alert was not delivered; run this again")
    record(cfg, "none", launch=name, reason=reason)
    return 0


def watch(cfg, now=None):
    now = time.time() if now is None else now
    events = ledger(cfg)
    settled = {e["launch"] for e in of(events, *FINISHED, "overdue")}
    failed = 0
    for event in of(events, "launch"):
        minutes = int((now - event["at"]) / 60)
        if event["launch"] in settled or minutes < cfg.fix.overdue_minutes:
            continue
        if command.deliver(cfg, f"{event['launch']} has reported no PR after {minutes} minutes. "
                                "Needed from you: look at that session, it may be waiting on you."):
            record(cfg, "overdue", launch=event["launch"])
        else:
            failed = 1
    return failed
