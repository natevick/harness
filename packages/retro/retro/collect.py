import collections
import json
import os
import pathlib
import sys
import time
import traceback

from . import adapters, command, fixer, gate, prstates, runs, selftest, sessions, sources
from . import config as configmod
from .sessions import iso

CRASH_REPORT = "COLLECTOR-CRASHED.md"
HISTORY_FILE = "history.jsonl"
TEMPLATES = pathlib.Path(__file__).resolve().parent.parent / "templates"


def render_brief(cfg, outdir, start, end, manifest):
    return command.render(TEMPLATES / "cluster-brief.md", {
        "{{WINDOW_START}}": iso(start), "{{WINDOW_END}}": iso(end), "{{OUTDIR}}": str(outdir),
        "{{MANIFEST}}": str(manifest), "{{SITE_NOTES}}": command.site_notes(cfg)})


def week_scanner(cfg, adapter, start, end, scan_result):
    week_start = end - cfg.limits.max_window_days * 86400
    cache = []

    def get():
        if start <= week_start:
            return scan_result
        if not cache:
            cache.append(sessions.scan(adapter, pathlib.Path(cfg.transcripts.root), week_start,
                                       end, cfg))
        return cache[0]

    return get


def source_context(cfg, adapter, start, end, scan_result, extra, week_scan, kind, shared):
    ctx = {"cfg": cfg, "adapter": adapter, "start": start, "end": end, "kind": kind,
           "sessions": scan_result["sessions"], "week_scan": week_scan, "shared": shared,
           "cursors": {name: runs.measured_cursor(cfg, name, end) for name in sources.REGISTRY}}
    ctx.update(extra)
    return ctx


def weekly_view(cfg, adapter, start, end, scan_result, metrics, results, extra, drift,
                week_scan, shared):
    week_start = end - cfg.limits.max_window_days * 86400
    unmeasured = {}
    if start <= week_start:
        wsessions, wmetrics = scan_result["sessions"], dict(metrics)
    else:
        wscan = week_scan()
        wcuts = sessions.cross_cuts(wscan["sessions"], wscan["subagents"], cfg)
        wmetrics = sessions.session_metrics(wscan["sessions"], wcuts, cfg, drift)
        wresults = sources.run_sources(
            source_context(cfg, adapter, week_start, end, wscan, extra, lambda: wscan, "weekly",
                           shared),
            names=sources.WEEKLY_RECOUNT)
        for name, result in results.items():
            recount = wresults.get(name, result)
            wmetrics.update(recount["metrics"])
            if recount["files"]:
                result.update(detail=recount["detail"], files=recount["files"])
        unmeasured = {name: result["reasons"] for name, result in wresults.items()
                      if result["status"] == "UNMEASURED"
                      and results[name]["status"] != "UNMEASURED"}
        wsessions = wscan["sessions"]
    wmetrics["transcripts_in_window"] = len(wsessions)
    unreadable = [] if start <= week_start else wscan["unreadable"]
    return {"start": iso(week_start), "end": iso(end), "transcripts": len(wsessions),
            "recounted_in_code": True, "unreadable": unreadable,
            "unmeasured": unmeasured}, wmetrics


def collect(cfg, args, start, end, this_date, outdir, kind, window_source, extra=None):
    extra = extra or {}
    if os.environ.get("RETRO_FORCE_CRASH") == "1":
        raise RuntimeError("RETRO_FORCE_CRASH")
    adapter = adapters.get_adapter(cfg.transcripts.adapter)
    root = pathlib.Path(cfg.transcripts.root)
    scan_result = sessions.scan(adapter, root, start, end, cfg)
    cuts = sessions.cross_cuts(scan_result["sessions"], scan_result["subagents"], cfg)
    clusters, eligible, unread = sessions.cluster(scan_result["sessions"], cfg)
    files_recent = sessions.recent_files(adapter, root, end - cfg.limits.blind_window_days * 86400,
                                         cfg)
    run_gate = gate.run_gate(cfg, scan_result, clusters, eligible, unread, files_recent,
                             end - start)
    week_scan = week_scanner(cfg, adapter, start, end, scan_result)
    shared = {}
    results = sources.run_sources(
        source_context(cfg, adapter, start, end, scan_result, extra, week_scan, kind, shared))
    drift = sessions.marker_drift(cfg)
    metrics = sessions.session_metrics(scan_result["sessions"], cuts, cfg, drift)
    metrics.update(sources.merged_metrics(results))
    metrics["transcripts_in_window"] = run_gate["transcripts_in_window"]
    week, scored_metrics = None, metrics
    if kind == "weekly":
        week, scored_metrics = weekly_view(cfg, adapter, start, end, scan_result, metrics,
                                           results, extra, drift, week_scan, shared)
        if week["unreadable"]:
            run_gate["ok"] = False
            run_gate["reasons"].append("transcript files in the 7-day recount could not be read: "
                                       + "; ".join(week["unreadable"][:5]))
    for key in ("coverage_pct", "interactive_unread"):
        scored_metrics[key] = run_gate[key]
    indicative = sources.indicative_metrics(results)
    history_path = pathlib.Path(cfg.state_dir) / HISTORY_FILE
    history = gate.read_history(history_path)
    streaks = {name: gate.unmeasured_streak(history, name, result["status"] == "UNMEASURED")
               for name, result in results.items()}
    threshold = cfg.limits.unmeasured_streak_alert
    previous = runs.read_previous(cfg, this_date, outdir, scored_metrics, kind, indicative)
    board = previous.get("tasks", {})
    pr_states = prstates.fetch({"cfg": cfg, "shared": shared, **(extra or {})},
                               board.pop("open_pr_refs", {}))
    prstates.quote(board.get("stale", []), pr_states)
    verdicts = collections.Counter(r["verdict"] for r in
                                   previous.get("expectations", {}).get("results", []))
    stale = len(previous.get("tasks", {}).get("stale", []))
    pending = {"date": this_date, "kind": kind, "window_start_epoch": start,
               "window_end_epoch": end, "window_days": round((end - start) / 86400, 2),
               "transcripts": run_gate["transcripts_in_window"], "clusters": len(clusters),
               "stale_rows_previous": stale, "expectations": dict(verdicts),
               "sources_unmeasured": [n for n, r in results.items() if r["status"] == "UNMEASURED"]}
    kill = gate.kill_rule(history, cfg.limits.kill_after_empty_weeks,
                          pending if kind == "weekly" else None)
    alert_reasons = (["window_capped"] if window_source.startswith("capped at") else []) \
        + sources.alert_reasons(results, streaks, threshold) \
        + (["marker_drift"] if drift["drifted"] or drift["unverified"] else []) \
        + [f"{name}_recount_unmeasured" for name in (week or {}).get("unmeasured", {})]
    manifest_path = outdir / "manifest.json"
    manifest = {
        "generated_at": iso(time.time()), "kind": kind, "dry_run": args.dry_run,
        "window": {"start": iso(start), "end": iso(end), "start_epoch": start, "end_epoch": end,
                   "days": round((end - start) / 86400, 2), "source": window_source},
        "week_recount": week, "outdir": str(outdir), "transcripts_root": str(root),
        "adapter": adapter.name, "run_gate": run_gate, "clusters": clusters,
        "sessions_unread": unread,
        "own_run_sessions_excluded": [s["session"] for s in scan_result["own_run"]],
        "cross_cuts": cuts, "metrics": scored_metrics, "indicative_metrics": indicative,
        "metrics_window": metrics if kind == "weekly" else None,
        "sources": sources.manifest_entries(results, streaks, threshold),
        "alert_known_reasons": alert_reasons,
        "kill_rule": kill, "records_without_timestamp": scan_result["dropped"],
        "unreadable_transcripts": scan_result["unreadable"], "marker_drift": drift,
        "previous_retro": previous, "fix_outcomes": fixer.outcomes(cfg),
        "pr_states": pr_states,
    }
    for result in results.values():
        for name, text in result["files"].items():
            (outdir / name).write_text(text)
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    runs.record_digest(cfg, outdir)
    (outdir / "BRIEF.md").write_text(
        render_brief(cfg, outdir, start, end, manifest_path))
    report(manifest, verdicts, stale, kill, cfg)
    if not run_gate["ok"]:
        for reason in run_gate["reasons"]:
            print(f"  DID-NOT-RUN: {reason}")
        return 3
    if not args.dry_run:
        gate.append_history(history_path, pending)
    return 0


def report(manifest, verdicts, stale, kill, cfg):
    gate_info, window = manifest["run_gate"], manifest["window"]
    print(f"outdir {manifest['outdir']}")
    print(f"  {manifest['kind']} run · window {window['start']} → {window['end']} "
          f"({window['days']}d, {window['source']}) · transcripts "
          f"{gate_info['transcripts_in_window']}{' (quiet)' if gate_info['quiet'] else ''} · "
          f"eligible {gate_info['sessions_eligible']} · clustered "
          f"{gate_info['sessions_clustered']} in {len(manifest['clusters'])} clusters · "
          f"coverage {gate_info['coverage_pct']}%")
    for name, entry in manifest["sources"].items():
        print(f"  source {name} {entry['status']}"
              + (f" · {len(entry['reasons'])} reasons" if entry["reasons"] else ""))
        if entry.get("headline_line"):
            print(f"    {entry['headline_line']}")
        for line in entry["must_say"]:
            print(f"  !! {line}")
    for name in (manifest["week_recount"] or {}).get("unmeasured", {}):
        print(f"  !! 7-day recount of {name} UNMEASURED")
    print(f"  previous weekly {manifest['previous_retro'].get('dir') or 'none'} · stale rows "
          f"{stale} · expectations PASS {verdicts['PASS']} FAIL {verdicts['FAIL']} UNMEASURED "
          f"{verdicts['UNMEASURED']} · kill rule streak {kill['consecutive_empty_weeks']}/"
          f"{cfg.limits.kill_after_empty_weeks}")


def parse_until(text):
    stamp = text if "T" in text else f"{text}T00:00:00Z"
    return adapters.epoch_of(stamp)


def run(cfg, args, extra=None):
    end = time.time()
    if args.until:
        end = parse_until(args.until)
        if end is None:
            print(f"unparseable --until {args.until}", file=sys.stderr)
            return 1, None
    this_date = configmod.local_date(cfg, end)
    kind = runs.choose_kind(cfg, end, args.kind)
    start, window_source = runs.choose_window(cfg, end, args.days)
    outdir = pathlib.Path(args.outdir) if args.outdir \
        else runs.choose_outdir(cfg, this_date, args.dry_run)
    outdir.mkdir(parents=True, exist_ok=True)
    try:
        failures = selftest.run()
        if failures:
            raise RuntimeError("self-test failed, the instruments are not measuring what they "
                               "claim: " + "; ".join(failures))
        return collect(cfg, args, start, end, this_date, outdir, kind, window_source, extra), \
            outdir
    except Exception:
        written = "after" if (outdir / "manifest.json").exists() else "before"
        (outdir / CRASH_REPORT).write_text(
            f"collector crashed at {iso(time.time())} {written} writing manifest.json\n\n"
            + traceback.format_exc())
        raise
