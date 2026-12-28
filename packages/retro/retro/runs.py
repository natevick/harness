import collections
import datetime as dt
import hashlib
import json
import pathlib
import re

from . import config as configmod
from . import prstates
from .sessions import iso

DIR_PREFIX = "retro-"
KINDS = ("daily", "weekly")
OUTCOME_MARKER = "OUTCOME-OK"
PREREG_HEADING = "Pre-registered expectations for next retro"
STAMP = re.compile(r"(\d{4}-\d{2}-\d{2})(?:-r(\d+))?")
TASK_ID = re.compile(r"T\d+")
ROW_NUMBER = re.compile(r"T(\d+)")
UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
STALE_STATUSES = ("todo", "operator", "running")
EXPECT_ROW = re.compile(
    r"^\s*[-*]\s*(?P<id>[A-Za-z][\w.-]*)\s*(?:·|:|\|)\s*"
    r"`(?P<metric>[a-z_0-9]+)`"
    r"(?:\s*`\s*(?P<op>==|!=|<=|>=|<|>)\s*(?P<value>-?\d+)\s*`)?"
    r"(?:\s*(?:—|--|–)\s*(?P<note>.*))?$")
OPS = {
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "<=": lambda a, b: a <= b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    ">": lambda a, b: a > b,
}


def dir_key(path, prefix=DIR_PREFIX):
    name = path.name
    hit = STAMP.fullmatch(name[len(prefix):]) if name.startswith(prefix) else None
    return (hit.group(1), int(hit.group(2) or 1)) if hit else None


def retro_dirs(output_dir, prefix=DIR_PREFIX):
    root = pathlib.Path(output_dir)
    if not root.is_dir():
        return []
    keyed = [(dir_key(p, prefix), p) for p in root.glob(f"{prefix}*") if p.is_dir()]
    return [p for key, p in sorted((k, p) for k, p in keyed if k)]


def dirs(cfg):
    return retro_dirs(cfg.output_dir, cfg.run_dir_prefix)


def key(cfg, path):
    return dir_key(path, cfg.run_dir_prefix)


def manifest_digest(outdir):
    return hashlib.sha256((pathlib.Path(outdir) / "manifest.json").read_bytes()).hexdigest()


def digest_file(cfg, outdir):
    return pathlib.Path(cfg.state_dir) / "manifest-digests" / f"{pathlib.Path(outdir).name}.sha256"


def record_digest(cfg, outdir):
    target = digest_file(cfg, outdir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(manifest_digest(outdir) + "\n")


def recorded_digest(cfg, outdir):
    target = digest_file(cfg, outdir)
    return target.read_text().strip() if target.exists() else None


def has_output(path):
    return (path / "TASKS.md").exists() or (path / "SYNTHESIS.md").exists()


def read_manifest(path):
    try:
        data = json.loads((path / "manifest.json").read_text(errors="replace"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def dir_kind(path):
    kind = (read_manifest(path) or {}).get("kind")
    return kind if kind in KINDS else "weekly"


def window_end_of(manifest):
    window = (manifest or {}).get("window") or {}
    value = window.get("end_epoch")
    return float(value) if isinstance(value, (int, float)) else None


def finished_end(path):
    manifest = read_manifest(path)
    if not manifest or manifest.get("dry_run") or not (manifest.get("run_gate") or {}).get("ok"):
        return None
    if not all((path / name).exists() for name in ("SYNTHESIS.md", "TASKS.md", OUTCOME_MARKER)):
        return None
    return window_end_of(manifest)


def choose_window(cfg, end, days):
    if days is not None:
        return end - days * 86400, f"explicit {days}d"
    cap = cfg.limits.max_window_days
    ends = [e for e in (finished_end(p) for p in dirs(cfg))
            if e is not None and e <= end]
    if not ends:
        return end - 86400, "no earlier finished run: default 1d"
    last = max(ends)
    if last < end - cap * 86400:
        return end - cap * 86400, f"capped at {cap}d (last finished run ended {iso(last)})"
    return last, f"since the last finished run ended {iso(last)}"


def choose_kind(cfg, end, requested):
    if requested in KINDS:
        return requested
    return "weekly" if configmod.local_weekday(cfg, end) == cfg.weekly_day else "daily"


def choose_outdir(cfg, this_date, dry_run):
    root = pathlib.Path(cfg.output_dir)
    if dry_run:
        return root / f"{cfg.run_dir_prefix}{this_date}-dryrun"
    candidate, revision = root / f"{cfg.run_dir_prefix}{this_date}", 1
    while (candidate / "manifest.json").exists():
        revision += 1
        candidate = root / f"{cfg.run_dir_prefix}{this_date}-r{revision}"
    return candidate


def measured_cursor(cfg, source, end):
    best = None
    for path in dirs(cfg):
        manifest = read_manifest(path) or {}
        info = (manifest.get("sources") or {}).get(source) or {}
        fetched_to = info.get("fetch_end_epoch")
        if manifest.get("dry_run") or info.get("status") != "MEASURED" or finished_end(path) is None:
            continue
        if isinstance(fetched_to, (int, float)) and fetched_to <= end:
            best = max(best or fetched_to, fetched_to)
    return None if best is None else max(best, end - cfg.limits.pr_cursor_max_days * 86400)


def previous_retro(cfg, this_date, outdir, same_date_counts):
    limit = key(cfg, outdir) or (this_date, 10 ** 6)
    earlier = [p for p in dirs(cfg) if p != outdir and key(cfg, p) < limit
               and (same_date_counts or key(cfg, p)[0] < this_date)]
    real = [p for p in earlier if has_output(p)]
    weeklies = [p for p in real if dir_kind(p) == "weekly"]
    if not weeklies:
        return None, [p for p in earlier if not has_output(p)], []
    last = weeklies[-1]
    after = [p for p in earlier if key(cfg, p) > key(cfg, last)]
    return (last, [p for p in after if not has_output(p)],
            [p for p in after if has_output(p) and dir_kind(p) == "daily"])


def parse_tasks(text, operator=STALE_STATUSES[1]):
    rows = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in UNESCAPED_PIPE.split(stripped)]
        cells = cells[1:len(cells) - 1] if len(cells) > 2 else []
        if len(cells) < 2 or not TASK_ID.fullmatch(cells[0]):
            continue
        status = cells[-1].strip()
        low = status.lower().lstrip("*_ ")
        rows.append({"id": cells[0], "task": cells[1][:160], "status": status[:200],
                     "stale": (not low) or low.startswith((*STALE_STATUSES, operator)),
                     "pr_refs": prstates.refs(stripped)})
    return rows


def read_tasks(cfg, path):
    return parse_tasks((path / "TASKS.md").read_text(errors="replace"), cfg.operator_status)


def status_head(status):
    head = re.split(r"[(\s—:]", status.strip().strip("*"), maxsplit=1)[0]
    return head.lower().strip("*_ ") or "(blank)"


def first_seen_dates(cfg):
    seen = {}
    for path in dirs(cfg):
        if (path / "TASKS.md").exists():
            for row in read_tasks(cfg, path):
                seen.setdefault(row["id"], key(cfg, path)[0])
    return seen


def merged_board(cfg, last_weekly, dailies, today):
    rows = {}
    for path in [last_weekly, *dailies]:
        if (path / "TASKS.md").exists():
            for row in read_tasks(cfg, path):
                rows[row["id"]] = dict(row, source=path.name)
    seen = first_seen_dates(cfg)
    today_date = dt.date.fromisoformat(today)
    for row in rows.values():
        first = seen.get(row["id"])
        row["first_seen"] = first
        row["age_days"] = (today_date - dt.date.fromisoformat(first)).days if first else None
    ordered = sorted(rows.values(), key=lambda r: int(ROW_NUMBER.fullmatch(r["id"]).group(1)))
    refs = {r["id"]: r.pop("pr_refs") for r in ordered}
    stale = [r for r in ordered if r["stale"]]
    open_ids = [r["id"] for r in ordered if r["stale"] or status_head(r["status"]) == "pr"]
    ages = [r["age_days"] for r in stale if r["age_days"] is not None]
    board = str(last_weekly / "TASKS.md")
    return {
        "total": len(ordered), "stale": stale,
        "open_pr_refs": {i: refs[i] for i in open_ids if refs[i]},
        "by_status_head": dict(collections.Counter(status_head(r["status"]) for r in ordered)),
        "max_id": max([int(ROW_NUMBER.fullmatch(r["id"]).group(1)) for r in ordered] or [0]),
        "last_weekly_tasks": board,
        "summary_line": f"{len(stale)} stale rows, oldest {max(ages or [0])} days, "
                        f"full board: {board}",
    }


def parse_expectations(text):
    lines = text.splitlines()
    start = next((i + 1 for i, line in enumerate(lines)
                  if line.lstrip("#").strip().startswith(PREREG_HEADING)), None)
    if start is None:
        return None
    out, malformed = [], []
    for line in lines[start:]:
        stripped = line.strip()
        if line.startswith("## "):
            break
        if not stripped.startswith(("-", "*")):
            continue
        hit = EXPECT_ROW.match(stripped)
        if not hit:
            malformed.append(stripped[:160])
            continue
        value = hit.group("value")
        out.append({"id": hit.group("id"), "metric": hit.group("metric"), "op": hit.group("op"),
                    "threshold": int(value) if value is not None else None,
                    "note": (hit.group("note") or "").strip()})
    return {"expectations": out, "malformed": malformed}


def evaluate(expectations, metrics, indicative=()):
    out = []
    for exp in expectations:
        row = dict(exp, observed=None, verdict="UNMEASURED", why="")
        name = exp["metric"]
        if name == "hand":
            row["why"] = "hand-assessed: the synthesis must state PASS or FAIL with evidence"
        elif name not in metrics:
            row["why"] = f"metric '{name}' is not in the collector's registry"
        elif name in indicative:
            row["observed"] = metrics[name]
            row["why"] = "indicative measure: it is not validated against hand labels, so it " \
                         "cannot pass or fail an expectation"
        else:
            row["observed"] = metrics[name]
            if exp["op"] is None or exp["threshold"] is None:
                row["why"] = "no comparator was pre-registered"
            elif metrics[name] < 0:
                row["why"] = "source file or command unavailable this run"
            else:
                row["verdict"] = "PASS" if OPS[exp["op"]](metrics[name], exp["threshold"]) \
                    else "FAIL"
        out.append(row)
    return out


def scored(previous_dir, kind, metrics, indicative=(), aliases=None):
    note = {"results": [], "malformed": []}
    if kind == "daily":
        return dict(note, note="daily run: the weekly run scores pre-registered expectations")
    synthesis = previous_dir / "SYNTHESIS.md"
    if not synthesis.exists():
        return dict(note, note=f"no SYNTHESIS.md in {previous_dir}")
    parsed = parse_expectations(synthesis.read_text(errors="replace"))
    if parsed is None:
        return dict(note, note=f"'{PREREG_HEADING}' section absent from {synthesis}: nothing was "
                               "pre-registered, so no adjustment can be scored this run")
    renamed = [dict(e, metric=(aliases or {}).get(e["metric"], e["metric"]))
               for e in parsed["expectations"]]
    return {"results": evaluate(renamed, metrics, indicative),
            "malformed": parsed["malformed"]}


def read_previous(cfg, this_date, outdir, metrics, kind, indicative=()):
    last, stubs, dailies = previous_retro(cfg, this_date, outdir, kind == "daily")
    skipped = [str(p) for p in stubs]
    if last is None:
        return {"dir": None, "note": "no earlier weekly retro directory: nothing to recurse on",
                "skipped_without_output": skipped}
    info = {"dir": str(last), "date": key(cfg, last)[0], "skipped_without_output": skipped,
            "runs_since": len(skipped), "daily_dirs_since": [str(p) for p in dailies],
            "daily_syntheses": [str(p / "SYNTHESIS.md") for p in dailies
                                if (p / "SYNTHESIS.md").exists()],
            "tasks": merged_board(cfg, last, dailies, this_date)}
    if not (last / "TASKS.md").exists():
        info["tasks"]["note"] = f"no TASKS.md in {last}: the previous weekly left no task board"
    info["expectations"] = scored(last, kind, metrics, indicative, cfg.metric_aliases)
    return info
