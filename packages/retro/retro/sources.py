from . import escaped, joblogs, prfeedback, steering

REGISTRY = {
    "job_logs": joblogs.collect,
    "pr_feedback": prfeedback.collect,
    "escaped_defects": escaped.collect,
    "steering": steering.collect,
}

WEEKLY_RECOUNT = ("job_logs", "escaped_defects", "steering")
STATUSES = ("MEASURED", "UNMEASURED", "DISABLED")


def run_sources(ctx, registry=None, names=None):
    out = {}
    for name, collect in (REGISTRY if registry is None else registry).items():
        if names is not None and name not in names:
            continue
        result = collect(dict(ctx, cursor=ctx["cursors"].get(name)))
        if result["status"] not in STATUSES:
            raise ValueError(f"source {name} returned status {result['status']!r}")
        out[name] = result
    return out


def merged_metrics(results):
    metrics = {}
    for name, result in results.items():
        clash = set(metrics) & set(result["metrics"])
        if clash:
            raise ValueError(f"source {name} redefines metrics {sorted(clash)}")
        metrics.update(result["metrics"])
    return metrics


def indicative_metrics(results):
    return sorted({name for result in results.values() for name in result.get("indicative", [])})


def streak_lines(streaks, threshold):
    return {name: [f"{name} UNMEASURED {n} runs in a row"] if n >= threshold else []
            for name, n in streaks.items()}


def manifest_entries(results, streaks, threshold):
    lines = streak_lines(streaks, threshold)
    return {name: {"status": r["status"], "reasons": r["reasons"], "section": r["section"],
                   **r.get("detail", {}), "unmeasured_runs_in_a_row": streaks[name],
                   "must_say": lines[name]} for name, r in results.items()}


def alert_reasons(results, streaks, threshold):
    out = []
    for name, result in results.items():
        reasons = list(result["alert_reasons"])
        if result["status"] == "UNMEASURED":
            reasons.append(f"{name}_unmeasured")
        if streaks[name] >= threshold:
            reasons.append(f"{name}_unmeasured_streak")
        out.extend(reason for reason in reasons if reason not in out)
    return out
