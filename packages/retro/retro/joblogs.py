import collections
import datetime as dt
import pathlib
import re

from . import config as configmod

STAMP = re.compile(r"^\[?(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(Z?)")
FAILURE = re.compile(r"\bTraceback\b|\bERROR\b|\bFAILED\b|\bfatal\b|"
                     r"\bexit code [1-9]|\bPermission denied\b|\brc=[1-9]", re.I)
BENIGN = re.compile(r"\bfailed=0\b|\berrors?=0\b|\brc=0\b|\bno errors?\b|\b0 errors?\b|"
                    r"\bexit code 0\b|\berrors?:\s*0\b", re.I)
NOT_FOUND = re.compile(r"([\w./-]+): command not found|command not found: ([\w./-]+)")
NAMES = ("job_log_failures", "job_log_command_not_found", "job_log_did_not_run")


def is_failure_line(line):
    return bool(FAILURE.search(line)) and not BENIGN.search(line)


def stamp_epoch(line, cfg):
    hit = STAMP.match(line)
    if not hit:
        return None
    naive = dt.datetime.strptime(f"{hit.group(1)} {hit.group(2)}", "%Y-%m-%d %H:%M:%S")
    zone = dt.timezone.utc if hit.group(3) else configmod.tzinfo(cfg)
    return naive.replace(tzinfo=zone).timestamp()


def count_file(path, start, end, cfg, totals):
    current = None
    for line in path.read_text(errors="replace").splitlines():
        stamped = stamp_epoch(line, cfg)
        current = stamped if stamped is not None else current
        if current is not None and not start <= current < end:
            continue
        if is_failure_line(line):
            totals["failures"] += 1
        hit = NOT_FOUND.search(line)
        if hit:
            totals["not_found"][hit.group(1) or hit.group(2)] += 1
        if "DID-NOT-RUN" in line:
            totals["did_not_run"] += 1


def unmeasured(reason):
    return {"metrics": {name: -1 for name in NAMES}, "status": "UNMEASURED",
            "reasons": [reason], "section": None, "alert_reasons": [], "files": {}}


def collect(ctx):
    cfg = ctx["cfg"]
    if not cfg.job_logs.dir:
        return {**unmeasured("job_logs.dir is not configured"), "status": "DISABLED"}
    root = pathlib.Path(cfg.job_logs.dir)
    if not root.is_dir():
        return unmeasured(f"job_logs.dir {root} does not exist: a missing directory is not zero "
                          "failures")
    totals = {"failures": 0, "did_not_run": 0, "not_found": collections.Counter()}
    scanned, reasons = 0, []
    for path in sorted(root.glob(cfg.job_logs.glob)):
        if not path.stat().st_mtime >= ctx["start"]:
            continue
        scanned += 1
        try:
            count_file(path, ctx["start"], ctx["end"], cfg, totals)
        except OSError as exc:
            reasons.append(f"{path.name}: {exc.strerror}")
    if scanned == 0 and not reasons:
        return unmeasured(f"no log under {root} matched {cfg.job_logs.glob!r} and was modified "
                          "since the window start: a job that stopped writing logs is not zero "
                          "failures")
    if reasons:
        return {**unmeasured("some job logs could not be read: " + "; ".join(reasons[:5])),
                "reasons": reasons}
    return {
        "metrics": {"job_log_failures": totals["failures"],
                    "job_log_command_not_found": sum(totals["not_found"].values()),
                    "job_log_did_not_run": totals["did_not_run"]},
        "status": "MEASURED", "reasons": [],
        "section": None, "alert_reasons": [], "files": {},
        "detail": {"logs_scanned": scanned,
                   "not_found_by_command": dict(totals["not_found"].most_common(10))},
    }
