import json

KILL_EVENTS = ("operator_renewed",)


def run_gate(cfg, scan_result, clusters, eligible, unread, files_recent, window_seconds):
    sessions = scan_result["sessions"]
    reasons = []
    floor = cfg.limits.empty_window_floor_hours
    if window_seconds <= 0:
        reasons.append("the window is empty or reversed (start is not before end): a clock "
                       "step or a future anchor, and nothing about it was read")
    elif not sessions and floor is not None and window_seconds >= floor * 3600:
        reasons.append(f"0 transcripts over a window of {round(window_seconds / 3600)}h: the "
                       "agent is expected daily, so no transcript at all means this instrument "
                       "read the wrong place or the window is wrong")
    if files_recent == 0:
        reasons.append(f"no transcript file exists under {cfg.transcripts.root} with a "
                       f"modification time in the last {cfg.limits.blind_window_days} days: the "
                       "instrument is blind, so nothing about this window is clean")
    if scan_result["timestamped"] == 0 and scan_result["dropped"] > 100:
        reasons.append(f"{scan_result['dropped']} records were dropped for carrying no parseable "
                       "timestamp and none carried one: the transcript schema changed and this "
                       "job is measuring nothing")
    if scan_result["in_window"] > 0 and scan_result["recognised"] == 0:
        reasons.append(f"{scan_result['in_window']} records fell in the window and none was a "
                       "recognised message or tool record: the transcript format changed and "
                       "this job is measuring nothing")
    if scan_result["unreadable"]:
        reasons.append("transcript files could not be read: "
                       + "; ".join(scan_result["unreadable"][:5]))
    covered = sum(len(c["sessions"]) for c in clusters)
    read_ids = {s["session"] for c in clusters for s in c["sessions"]}
    interactive = [s for s in sessions if s["origin"] == "interactive"]
    return {
        "ok": not reasons,
        "reasons": reasons,
        "quiet": len(sessions) < cfg.limits.quiet_below_transcripts,
        "quiet_below_transcripts": cfg.limits.quiet_below_transcripts,
        "transcript_files_recent": files_recent,
        "transcripts_in_window": len(sessions),
        "sessions_eligible": len(eligible),
        "sessions_clustered": covered,
        "sessions_unread": len(unread),
        "coverage_pct": round(100.0 * covered / len(eligible), 1) if eligible else 0.0,
        "interactive_sessions": len(interactive),
        "interactive_unread": len([s for s in eligible if s["origin"] == "interactive"
                                   and s["session"] not in read_ids]),
        "unattended_sessions": len(sessions) - len(interactive),
    }


def append_history(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle:
        handle.write(json.dumps(record) + "\n")


def parse_row(line):
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def read_history(path):
    if not path.exists():
        return []
    rows = [parse_row(line) for line in path.read_text(errors="replace").splitlines()]
    return [row for row in rows if row is not None]


def unmeasured_streak(history, name, unmeasured_now):
    if not unmeasured_now:
        return 0
    streak = 1
    for row in reversed(history):
        if row.get("event"):
            continue
        if name not in (row.get("sources_unmeasured") or []):
            break
        streak += 1
    return streak


def kill_rule(history, limit, pending=None):
    rows = [r for r in history + ([pending] if pending else []) if isinstance(r.get("date"), str)]
    renewals = sorted(r["date"] for r in rows if r.get("event") in KILL_EVENTS)
    weekly = {}
    for row in rows:
        if row.get("event") or row.get("kind", "weekly") != "weekly":
            continue
        held = weekly.get(row["date"])
        if held is None or row.get("adjudicated") or not held.get("adjudicated"):
            weekly[row["date"]] = row
    streak, since = 0, []
    for date in sorted(set(weekly) | set(renewals)):
        row = weekly.get(date)
        if row is not None and "empty_adopt_weeks_since_renewal" in row:
            streak, since = row["empty_adopt_weeks_since_renewal"], []
        elif row is not None:
            since.append(date)
        if date in renewals:
            streak, since = 0, []
    worst = streak + len(since)
    return {
        "consecutive_empty_weeks": streak,
        "unadjudicated_weeks_since": since,
        "worst_case_empty_weeks": worst,
        "warn": worst >= limit - 1,
        "tripped": streak >= limit,
        "possibly_tripped": worst >= limit,
        "weekly_runs_counted": len(weekly),
        "last_renewal": renewals[-1] if renewals else None,
    }
