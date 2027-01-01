import collections
import datetime as dt
import os
import pathlib
import re

from . import adapters, steering

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
SOURCE_SUFFIXES = (".py", ".sh", ".js", ".ts", ".json")
SKIP_DIRS = ("__pycache__", "tests", "node_modules")


def iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def source_text(root):
    chunks = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            path = pathlib.Path(dirpath) / name
            if name.endswith(SOURCE_SUFFIXES) and path.is_file():
                chunks.append(path.read_text(errors="replace"))
    return "\n".join(chunks)


def marker_drift(cfg):
    names = [n for n in cfg.markers if n not in cfg.harness_emitted_markers]
    if not cfg.markers:
        return {"checked": False, "drifted": [], "unverified": None}
    root = pathlib.Path(cfg.marker_source_dir) if cfg.marker_source_dir else None
    text = source_text(root) if root and root.is_dir() else ""
    if not text:
        return {"checked": False, "drifted": [],
                "unverified": "no source under marker_source_dir: a drift check that did not "
                              "run is not a clean one"}
    return {"checked": True, "unverified": None,
            "drifted": [n for n in names if cfg.markers[n] not in text]}


def new_facts(path):
    return {
        "session": path.stem, "path": str(path),
        "project": adapters.session_path(path).parent.name,
        "records_in_window": 0, "records_recognised": 0, "records_without_timestamp": 0, "records_timestamped": 0,
        "first_record": None, "last_record": None, "tool_calls": 0, "agent_spawns": 0,
        "tool_errors": 0, "human_turns": 0, "operator_messages": 0, "origin": "interactive",
        "models": collections.Counter(), "tools": collections.Counter(),
        "errors_by_tool": collections.Counter(), "markers": collections.Counter(),
        "commands": collections.Counter(), "error_samples": [], "first_message": None,
        "is_own_run": False, "turns": [], "turns_without_origin": 0, "scripted_turns": 0,
    }


def tally_event(facts, event, cfg, tool_names):
    for tool in event["tool_uses"]:
        facts["tool_calls"] += 1
        facts["tools"][tool["name"]] += 1
        if tool["id"]:
            tool_names[tool["id"]] = tool["name"]
        if tool["name"] in cfg.delegation_tools:
            facts["agent_spawns"] += 1
    for result in event["tool_results"]:
        if not result["is_error"]:
            continue
        name = tool_names.get(result["id"], "?")
        facts["tool_errors"] += 1
        facts["errors_by_tool"][name] += 1
        if len(facts["error_samples"]) < 5:
            facts["error_samples"].append({"tool": name, "chars": len(result["text"])})
    if event["role"] != "assistant":
        for name, needle in cfg.markers.items():
            if needle in event["raw"]:
                facts["markers"][name] += 1


def scan_session(adapter, path, start, end, cfg):
    facts = new_facts(path)
    tool_names = {}
    unattended = re.compile(cfg.unattended_prompt_regex)
    launcher = re.compile(cfg.launcher_prompt_regex)
    first_user_seen = False
    earlier, answered, preceding = [], set(), ""
    for event in adapter.events(path):
        if event["role"] == "assistant" and event["text"]:
            preceding = event["text"]
        if not first_user_seen and event["role"] in ("human", "synthetic"):
            first_user_seen = True
            if cfg.own_run_marker in event["text"]:
                facts["is_own_run"] = True
        when = event["when"]
        if when is None:
            facts["records_without_timestamp"] += 1
            continue
        facts["records_timestamped"] += 1
        if not start <= when < end:
            continue
        facts["records_in_window"] += 1
        if event["role"] != "other" or event["tool_results"] or event["tool_uses"]:
            facts["records_recognised"] += 1
        facts["first_record"] = when if facts["first_record"] is None else min(
            facts["first_record"], when)
        facts["last_record"] = when if facts["last_record"] is None else max(
            facts["last_record"], when)
        message_id = event.get("message_id")
        if event["model"] and (not message_id or message_id not in answered):
            answered.add(message_id)
            facts["models"][event["model"]] += 1
        tally_event(facts, event, cfg, tool_names)
        if event["role"] not in ("human", "synthetic"):
            continue
        facts["commands"].update(event["commands"])
        if cfg.own_run_marker in event["text"]:
            facts["is_own_run"] = True
        if event["role"] == "synthetic":
            continue
        facts["human_turns"] += 1
        if facts["human_turns"] == 1 and unattended.search(event["text"]):
            facts["origin"] = "unattended"
        if facts["first_message"] is None and len(event["text"]) > 12:
            facts["first_message"] = event["text"][:220]
        if event.get("scripted"):
            facts["scripted_turns"] += 1
        elif not launcher.search(event["text"]):
            facts["turns_without_origin"] += not event["origin_known"]
            typed = event.get("typed") or event["text"]
            facts["turns"].append({"epoch": when, "class": steering.classify_turn(
                typed, earlier, preceding)})
            earlier.append(typed)
    prefixes = tuple(cfg.transcripts.agent_project_prefixes)
    if facts["project"].startswith(prefixes) and facts["origin"] == "interactive":
        facts["origin"] = "agent"
    facts["operator_messages"] = facts["human_turns"] - (
        1 if facts["origin"] != "interactive" and facts["human_turns"] > 0 else 0)
    return facts


def mtime_in(path, start, end):
    try:
        return start <= path.stat().st_mtime < end
    except OSError:
        return False


def subagent_parent(root, path):
    parts = path.relative_to(root).parts
    index = parts.index("subagents")
    if index < 1:
        return None
    return root.joinpath(*parts[:index - 1], parts[index - 1] + ".jsonl")


def scan_subagents(adapter, root, sub, start, end, cfg, own_ids, other_ids, unreadable):
    found = {"logs": [], "own_run_excluded": 0}
    for path in sub:
        if not mtime_in(path, start, float("inf")):
            continue
        try:
            facts = scan_session(adapter, path, start, end, cfg)
        except OSError as exc:
            unreadable.append(f"{path.name}: {exc.strerror}")
            continue
        if facts["records_in_window"] == 0:
            continue
        parent = subagent_parent(root, path)
        if parent is not None and (parent.stem in own_ids or (
                parent.stem not in other_ids and is_own_run_file(parent, cfg))):
            found["own_run_excluded"] += 1
            continue
        found["logs"].append(facts)
    return found


def scan(adapter, root, start, end, cfg):
    main, sub, walk_errors = adapter.files(root)
    sessions, own_run, unreadable = [], [], list(walk_errors)
    dropped = timestamped = in_window = recognised = 0
    for path in main:
        if not mtime_in(path, start, float("inf")):
            continue
        try:
            facts = scan_session(adapter, path, start, end, cfg)
        except OSError as exc:
            unreadable.append(f"{path.name}: {exc.strerror}")
            continue
        if facts["is_own_run"]:
            if facts["records_in_window"]:
                own_run.append(facts)
            continue
        dropped += facts["records_without_timestamp"]
        in_window += facts["records_in_window"]
        recognised += facts["records_recognised"]
        timestamped += facts["records_timestamped"]
        if facts["records_in_window"] == 0:
            continue
        sessions.append(facts)
    subagents = scan_subagents(adapter, root, sub, start, end, cfg,
                               {s["session"] for s in own_run}, {s["session"] for s in sessions},
                               unreadable)
    return {"sessions": sessions, "own_run": own_run, "subagents": subagents,
            "dropped": dropped, "timestamped": timestamped, "unreadable": unreadable,
            "in_window": in_window, "recognised": recognised}


def is_own_run_file(path, cfg):
    try:
        with open(path, "rb") as handle:
            return cfg.own_run_marker.encode() in handle.read(cfg.limits.own_run_head_bytes)
    except OSError:
        return False


def recent_files(adapter, root, since, cfg):
    if not root.is_dir():
        return 0
    main = adapter.files(root)[0]
    return sum(1 for p in main if mtime_in(p, since, float("inf"))
               and not is_own_run_file(p, cfg))


def cross_cuts(sessions, subagents, cfg):
    totals = {name: collections.Counter() for name in
              ("tools", "models", "markers", "commands", "errors_by_tool")}
    samples = []
    shared = {name: collections.Counter() for name in ("tools", "models", "markers")}
    sub_errors = 0
    for log in subagents["logs"]:
        for name, counter in shared.items():
            counter.update(log[name])
        totals["errors_by_tool"].update(log["errors_by_tool"])
        sub_errors += log["tool_errors"]
        samples.extend(dict(sample, session=log["session"], subagent=True)
                       for sample in log["error_samples"])
    for name, counter in shared.items():
        totals[name].update(counter)
    operator = []
    for s in sessions:
        for name, counter in totals.items():
            counter.update(s[name])
        samples.extend(dict(sample, session=s["session"]) for sample in s["error_samples"])
        if s["operator_messages"]:
            operator.append({"session": s["session"], "messages": s["operator_messages"],
                             "first": s["first_message"]})
    operator.sort(key=lambda x: -x["messages"])
    return {
        "tool_histogram": dict(totals["tools"].most_common()),
        "tool_errors": {"total": sum(s["tool_errors"] for s in sessions) + sub_errors,
                        "by_tool": dict(totals["errors_by_tool"].most_common()),
                        "samples": samples[:40]},
        "model_calls": dict(totals["models"].most_common()),
        "marker_fires": {name: totals["markers"].get(name, 0) for name in cfg.markers},
        "commands": dict(totals["commands"].most_common()),
        "operator_by_session": operator,
        "subagent_logs": len(subagents["logs"]),
        "subagent_logs_own_run_excluded": subagents["own_run_excluded"],
        "from_subagents": {
            "tool_calls": sum(shared["tools"].values()), "tool_errors": sub_errors,
            "model_calls": dict(shared["models"].most_common()),
            "marker_fires": {name: shared["markers"][name] for name in cfg.markers
                             if shared["markers"].get(name)},
        },
    }


def session_metrics(sessions, cuts, cfg, drift):
    metrics = {
        "sessions_in_window": len(sessions),
        "tool_calls": sum(s["tool_calls"] for s in sessions),
        "agent_spawns": sum(s["agent_spawns"] for s in sessions),
        "tool_errors": cuts["tool_errors"]["total"],
        "operator_messages": sum(s["operator_messages"] for s in sessions),
        "subagent_logs": cuts["subagent_logs"],
        "subagent_logs_own_run_excluded": cuts["subagent_logs_own_run_excluded"],
        "subagent_tool_calls": cuts["from_subagents"]["tool_calls"],
        "subagent_model_calls": sum(cuts["from_subagents"]["model_calls"].values()),
        "cross_cuts_include_subagents": 1,
        "model_calls_total": sum(cuts["model_calls"].values()),
    }
    for family in cfg.model_families:
        metrics[f"model_calls_{family}"] = sum(
            v for k, v in cuts["model_calls"].items() if family in k.lower())
    unverifiable = bool(drift["unverified"])
    for name, fires in cuts["marker_fires"].items():
        metrics[f"marker_{name}"] = -1 if unverifiable or name in drift["drifted"] else fires
    return metrics


def project_slug(project):
    slug = re.sub(r"^(?:home|Users)-[^-]+-?", "", project.strip("-").replace("_", "-"))
    return (slug or "misc")[:40]


def is_eligible(s, cfg):
    if s["origin"] == "interactive":
        return s["tool_calls"] >= cfg.transcripts.min_session_tool_calls \
            or s["operator_messages"] >= 2
    return s["tool_errors"] > 0 or sum(s["markers"].values()) > 0


def rank(s):
    return (0 if s["origin"] == "interactive" else 1, -s["operator_messages"],
            -s["tool_errors"], -s["tool_calls"], s["session"])


def cluster_entry(letter, members):
    slug = project_slug(collections.Counter(m["project"] for m in members).most_common(1)[0][0])
    return {
        "id": letter, "slug": slug, "report": f"{letter}-{slug}.md",
        "sessions": [{
            "session": m["session"], "path": m["path"], "project": m["project"],
            "origin": m["origin"],
            "first_record": iso(m["first_record"]) if m["first_record"] else None,
            "last_record": iso(m["last_record"]) if m["last_record"] else None,
            "tool_calls": m["tool_calls"], "operator_messages": m["operator_messages"],
            "tool_errors": m["tool_errors"], "models": dict(m["models"].most_common(4)),
            "first_message": m["first_message"],
        } for m in members],
    }


def cluster(sessions, cfg):
    size, limit = cfg.limits.cluster_size, cfg.limits.max_clusters
    eligible = sorted((s for s in sessions if is_eligible(s, cfg)), key=rank)
    chosen = sorted(eligible[:size * limit], key=lambda s: (s["first_record"] or 0, s["session"]))
    clusters = [cluster_entry(LETTERS[i // size % len(LETTERS)], chosen[i:i + size])
                for i in range(0, len(chosen), size)]
    unread = [{"session": s["session"], "project": s["project"], "origin": s["origin"],
               "tool_calls": s["tool_calls"], "tool_errors": s["tool_errors"],
               "operator_messages": s["operator_messages"]} for s in eligible[size * limit:]]
    return clusters, eligible, unread
