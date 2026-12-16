import pathlib
import re

from . import runs, sources


class Check:
    def __init__(self, cfg, briefing, start, end):
        self.cfg = cfg
        self.briefing = briefing.strip()
        self.start = start
        self.end = end
        self.root = pathlib.Path(cfg.output_dir)

    def fresh(self, path):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return False
        return mtime >= self.start and (self.end is None or mtime < self.end)

    def rel(self, path):
        return str(path.relative_to(self.root)) if self.root in path.parents else str(path)

    def newest(self, name):
        found = [p for p in self.root.glob(f"{runs.DIR_PREFIX}*/{name}") if self.fresh(p)]
        return max(found, key=lambda p: p.stat().st_mtime) if found else None

    def last_line(self, path):
        lines = [x for x in path.read_text(errors="replace").splitlines() if x.strip()]
        return lines[-1] if lines else "(empty)"


def fail(message):
    return {"ok": False, "message": message, "run_dir": None}


def locate(chk):
    manifest = chk.newest("manifest.json")
    if manifest:
        crashed = manifest.parent / "COLLECTOR-CRASHED.md"
        if chk.fresh(crashed):
            return None, fail(f"collector crashed after writing manifest.json: "
                              f"{chk.last_line(crashed)} ({chk.rel(manifest.parent)}); briefs may "
                              "be missing")
        return manifest, None
    crash = chk.newest("COLLECTOR-CRASHED.md")
    if crash:
        return None, fail(f"collector crashed before writing manifest.json: "
                          f"{chk.last_line(crash)} ({chk.rel(crash)})")
    return None, fail("no retro manifest.json written since this run started: the collector never "
                      "ran, so nothing about this window was analysed")


def read_manifest(manifest):
    data = runs.read_manifest(manifest.parent)
    if data is None:
        return None, fail("manifest.json is not readable JSON")
    return data, None


def required_files(chk, data, outdir):
    gate_info = data.get("run_gate") or {}
    if not gate_info.get("ok"):
        reasons = "; ".join(gate_info.get("reasons") or []) or "run_gate.ok was false with no " \
                                                                 "reason recorded"
        return fail(f"{reasons} (manifest {chk.rel(outdir)})")
    transcripts = gate_info.get("transcripts_in_window", 0)
    for name in ("SYNTHESIS.md", "TASKS.md"):
        if not chk.fresh(outdir / name):
            return fail(f"{name} missing or not written by this run in {chk.rel(outdir)}: "
                        f"{transcripts} transcripts were triaged and nothing was concluded")
    return None


def synthesis_checks(chk, data, outdir):
    kind = data["kind"] if data.get("kind") in runs.KINDS else "weekly"
    limits = chk.cfg.limits
    floor = limits.min_daily_synthesis_bytes if kind == "daily" else limits.min_weekly_synthesis_bytes
    size = (outdir / "SYNTHESIS.md").stat().st_size
    text = (outdir / "SYNTHESIS.md").read_text(errors="replace")
    if size < floor:
        return fail(f"SYNTHESIS.md is {size} bytes (floor {floor} for a {kind} run): too small "
                    "to be a synthesis")
    if kind == "weekly" and runs.PREREG_HEADING not in text:
        return fail(f"SYNTHESIS.md has no '{runs.PREREG_HEADING}' section: next week's run would "
                    "have nothing to score, which silently ends the recursion")
    line = ((data.get("previous_retro") or {}).get("tasks") or {}).get("summary_line")
    if kind == "daily" and line and line not in (outdir / "TASKS.md").read_text(errors="replace"):
        return fail(f"daily TASKS.md does not carry the board summary line '{line}': the stale "
                    "board was dropped without a count")
    return None


def section_body(text, heading):
    body, active = [], False
    for line in text.splitlines():
        if re.match(rf"^#+\s+{re.escape(heading)}", line):
            active = True
        elif active and re.match(r"^##? ", line):
            active = False
        elif active:
            body.append(line)
    return "\n".join(body)


def source_checks(chk, data, outdir):
    entries = data.get("sources") or {}
    text = (outdir / "SYNTHESIS.md").read_text(errors="replace")
    for name in sources.REGISTRY:
        entry = entries.get(name)
        if entry is None:
            return fail(f"manifest.json has no sources.{name} entry: the collector did not "
                        "measure it, and a quiet source would read as no findings")
        if entry["status"] == "DISABLED":
            continue
        if entry.get("file") and not chk.fresh(outdir / entry["file"]):
            return fail(f"{entry['file']} missing or not written by this run in "
                        f"{chk.rel(outdir)}: {name} was {entry['status']} and nothing can be "
                        "said about it")
        if not entry.get("section"):
            continue
        body = section_body(text, entry["section"])
        if not body.strip():
            return fail(f"SYNTHESIS.md has no '{entry['section']}' section (status "
                        f"{entry['status']}): {name} was collected and never synthesised")
        if entry["status"] != "MEASURED" and "UNMEASURED" not in body:
            return fail(f"{name} was {entry['status']} but the synthesis's '{entry['section']}' "
                        "section does not say UNMEASURED: a failed fetch would read as no findings")
    return None


def new_task_rows(data, outdir):
    ceiling = int(((data.get("previous_retro") or {}).get("tasks") or {}).get("max_id") or 0)
    rows = runs.parse_tasks((outdir / "TASKS.md").read_text(errors="replace"))
    return sum(1 for r in rows if int(r["id"][1:]) > ceiling)


def alert_checks(chk, data, outdir):
    kind = data["kind"] if data.get("kind") in runs.KINDS else "weekly"
    known = list(data.get("alert_known_reasons") or [])
    if new_task_rows(data, outdir):
        known.append("new_task_rows")
    silent = not chk.briefing or chk.briefing == "NO_ALERT"
    if kind == "weekly":
        if silent:
            return fail(f"the weekly run ended with '{chk.briefing or 'nothing'}': the weekly "
                        "retro always alerts, and silence here is indistinguishable from a run "
                        "that did nothing")
        return None
    text = (outdir / "SYNTHESIS.md").read_text(errors="replace")
    alert = next((x for x in text.splitlines() if x.startswith("Alert: ")), None)
    if alert is None:
        return fail("daily SYNTHESIS.md has no 'Alert: yes|no' line: nothing records why this "
                    "run alerted or stayed quiet")
    says_no = alert.startswith("Alert: no")
    if says_no and not silent:
        return fail(f"SYNTHESIS.md says '{alert}' but the run's final message is an alert, not "
                    "NO_ALERT")
    if not says_no and silent:
        return fail(f"SYNTHESIS.md says '{alert}' but the run's final message is "
                    f"{chk.briefing or 'empty'}, so nobody would hear it")
    if says_no and known:
        return fail(f"SYNTHESIS.md says 'Alert: no' but the collector found something to report "
                    f"({','.join(known)}): a quiet day is only quiet when nothing was found")
    return None


def written_reports(chk, outdir):
    floor = chk.cfg.limits.min_report_bytes
    return sum(1 for p in outdir.glob("[A-Z]-*.md") if chk.fresh(p) and p.stat().st_size >= floor)


def report_checks(chk, data, outdir):
    expected = len(data.get("clusters") or [])
    written = written_reports(chk, outdir)
    if written < expected:
        return fail(f"{written} of {expected} cluster reports were written (>= "
                    f"{chk.cfg.limits.min_report_bytes} bytes, this run): a cluster reader "
                    "returned nothing, so part of the window is unread and the rest is not a "
                    "clean week")
    return None


def check(cfg, briefing, start, end=None):
    chk = Check(cfg, briefing, start, end)
    manifest, error = locate(chk)
    if error:
        return error
    data, error = read_manifest(manifest)
    if error:
        return error
    outdir = manifest.parent
    for step in (required_files, synthesis_checks, source_checks, alert_checks, report_checks):
        error = step(chk, data, outdir)
        if error:
            return error
    gate_info = data["run_gate"]
    kind = data["kind"] if data.get("kind") in runs.KINDS else "weekly"
    statuses = ", ".join(f"{n} {e['status']}" for n, e in sorted(data["sources"].items()))
    return {"ok": True, "run_dir": str(outdir),
            "message": f"{kind} run: {gate_info['transcripts_in_window']} transcripts triaged, "
                       f"{gate_info['sessions_clustered']} read across {len(data['clusters'])} "
                       f"clusters ({gate_info['coverage_pct']}% of eligible), "
                       f"{written_reports(chk, outdir)} reports + synthesis, sources {statuses}, "
                       f"in {chk.rel(outdir)}"}
