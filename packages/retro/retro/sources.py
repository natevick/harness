from . import joblogs, prfeedback, steering

REGISTRY = {
    "job_logs": joblogs.collect,
    "pr_feedback": prfeedback.collect,
    "steering": steering.collect,
}

WEEKLY_RECOUNT = ("job_logs", "steering")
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


def manifest_entries(results):
    return {name: {"status": r["status"], "reasons": r["reasons"], "section": r["section"],
                   **r.get("detail", {})} for name, r in results.items()}


def alert_reasons(results):
    out = []
    for name, result in results.items():
        reasons = list(result["alert_reasons"])
        if result["status"] == "UNMEASURED":
            reasons.append(f"{name}_unmeasured")
        out.extend(reason for reason in reasons if reason not in out)
    return out
