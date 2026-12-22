import collections
import json
import pathlib
import re

CLASSES = ("steer", "ask", "ack", "unblock")
METRICS = ("steering_tasks", "steering_turns", "steering_steers", "steering_asks",
           "steering_acks", "steering_unblocks", "steers_per_task_pct", "steers_per_task_7d_pct")
INDICATIVE = ("steering_steers", "steers_per_task_pct", "steers_per_task_7d_pct")
BLOCK_RESULT = re.compile(
    r"doesn't want to proceed|was rejected|permission to use .{0,60} has been denied|denied by"
    r"|blocked by|hook .{0,40}(?:block|denied)|not allowed|requires? (?:user )?approval"
    r"|approval (?:timed out|required)|permission denied by|classifier", re.I)
STEER_LEAD = re.compile(
    r"^(?:no\b|nope\b|stop\b|don'?t\b|do not\b|wrong\b|wait\b|hold (?:on|up)\b|actually\b"
    r"|instead\b|revert\b|undo\b|never\b|that'?s (?:not|wrong)|not what|that is not"
    r"|(?:what )?why\b|lets? not\b|let'?s not\b|(?:try|retry|redo) again\b"
    r"|you (?:keep|forgot|missed|should|need|still|never|were|said|didn'?t|haven'?t|already|are)"
    r"|i (?:told|said|asked|already)\b|still (?:not|no|broken|failing|doesn'?t|isn'?t|wrong)"
    r"|again\b)")
STEER_ANYWHERE = re.compile(
    r"\bi (?:already|just) (?:told|said|asked)|\bi told you\b|\bi (?:said|asked) (?:you )?(?:to|for)\b"
    r"|\byou (?:didn'?t|did not|forgot|missed|keep|never)\b|\bthat'?s (?:not|wrong)\b"
    r"|\bnot what i\b|\bwhy (?:did|are|would) you\b|\b(?:this|that|it) (?:is|was) (?:wrong|incorrect|broken)\b"
    r"|\bshouldn'?t have\b|\bstop (?:doing|it|that)\b|\bdo not (?:do|use|add|make|change|touch)\b"
    r"|\bdon'?t (?:do|use|add|make|change|touch|ever)\b|\balready (?:said|told|asked)\b"
    r"|\b(?:it|this|that|they) should\b|\blet'?s (?:change|switch|drop|swap|undo|revert)\b"
    r"|\blets (?:change|switch|drop|swap|undo|revert)\b"
    r"|\bseems to (?:hang|be stuck)\b|\b(?:not|n'?t) working\b|\bdoesn'?t work\b|\bdidn'?t work\b"
    r"|\b(?:keeps?|still) (?:failing|hanging|breaking)\b")
ACK_LEAD = re.compile(
    r"^(?:yes|yep|yeah|y|ok|okay|sure|approved?|go ahead|go|do it|ship it|merged?|deploy(?:ed)?"
    r"|lgtm|sounds good|looks good|good|great|perfect|nice|thanks?|thank you|correct|right"
    r"|continue|proceed|done|signed|got it|confirmed|tapped|allow(?:ed)?)\b")
ACK_MAX_WORDS = 8
REASK_JACCARD = 0.7
REASK_MIN_TOKENS = 4
REASK_LOOKBACK = 6


def tokens(text):
    return set(re.findall(r"[a-z0-9']+", text.lower()))


def is_reask(text, earlier):
    mine = tokens(text)
    if len(mine) < REASK_MIN_TOKENS:
        return False
    for prior in list(earlier)[-REASK_LOOKBACK:]:
        other = tokens(prior)
        if len(other) >= REASK_MIN_TOKENS and len(mine & other) / len(mine | other) >= REASK_JACCARD:
            return True
    return False


def classify_turn(text, earlier=(), blocked=False):
    head = " ".join(text.split())[:200].lower().lstrip("\"'`*_ ")
    acked = len(head.split()) <= ACK_MAX_WORDS and ACK_LEAD.search(head) is not None
    steered = STEER_LEAD.search(head) is not None or STEER_ANYWHERE.search(head) is not None
    if acked and not steered:
        return "unblock" if blocked else "ack"
    if steered or is_reask(text, earlier):
        return "steer"
    return "ask"


def blocked_by(result_text):
    return BLOCK_RESULT.search(result_text[:600]) is not None


def rate_pct(steers, tasks):
    return round(100 * steers / tasks) if tasks > 0 else -1


def tally(turns):
    counts = collections.Counter(turn["class"] for turn in turns)
    return {name: counts.get(name, 0) for name in CLASSES}


def counts(sessions):
    population = [s for s in sessions if s["origin"] == "interactive"]
    turns = [turn for s in population for turn in s["turns"]]
    tasks = sum(1 for s in population if s["turns"])
    tallied = tally(turns)
    missing = sum(s["turns_without_origin"] for s in population)
    unmeasured = bool(turns) and missing == len(turns)
    return {"status": "UNMEASURED" if unmeasured else "MEASURED", "tasks": tasks,
            "turns": len(turns), "turns_without_origin": missing,
            "excluded_non_interactive_sessions": len(sessions) - len(population), **tallied,
            "steers_per_task_pct": -1 if unmeasured else rate_pct(tallied["steer"], tasks)}


def series(sessions, end, days):
    population = [s for s in sessions if s["origin"] == "interactive"]
    out = []
    for k in range(days):
        lo, hi = end - (days - k) * 86400, end - (days - k - 1) * 86400
        day = [[t for t in s["turns"] if lo <= t["epoch"] < hi] for s in population]
        found = tally([t for part in day for t in part])
        tasks = sum(1 for part in day if part)
        out.append({"start_epoch": lo, "tasks": tasks, **found,
                    "steers_per_task_pct": rate_pct(found["steer"], tasks)})
    return out


def read_labels(path):
    rows, problems = [], []
    try:
        lines = pathlib.Path(path).read_text(errors="replace").splitlines()
    except OSError as exc:
        return [], [f"cannot read {path}: {exc.strerror}"]
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            problems.append(f"line {number} is not JSON")
            continue
        if not isinstance(row, dict) or not isinstance(row.get("text"), str) \
                or row.get("label") not in CLASSES:
            problems.append(f"line {number} needs a text and a label in {list(CLASSES)}")
            continue
        rows.append(row)
    return rows, problems


def score(rows):
    steer_true = [r for r in rows if r["label"] == "steer"]
    predicted = [classify_turn(r["text"], r.get("earlier") or (), bool(r.get("blocked")))
                 for r in rows]
    caught = sum(1 for r, p in zip(rows, predicted) if r["label"] == "steer" and p == "steer")
    flagged = sum(1 for p in predicted if p == "steer")
    return {"labelled": len(rows), "true_steers": len(steer_true),
            "precision": round(caught / flagged, 2) if flagged else None,
            "recall": round(caught / len(steer_true), 2) if steer_true else None}


def accuracy(cfg):
    gate = {"min_precision": cfg.steering.min_precision, "min_recall": cfg.steering.min_recall,
            "min_true_steers": cfg.steering.min_true_steers}
    if not cfg.steering.labels:
        return {"status": "UNSCORED", "gate": gate, "headline": False,
                "why": "no hand-labelled sample is configured (steering.labels)"}
    rows, problems = read_labels(cfg.steering.labels)
    if problems or not rows:
        return {"status": "UNSCORED", "gate": gate, "headline": False,
                "why": "; ".join(problems[:3]) or "the labels file holds no rows"}
    scored = score(rows)
    passes = (scored["precision"] is not None and scored["recall"] is not None
              and scored["precision"] >= gate["min_precision"]
              and scored["recall"] >= gate["min_recall"]
              and scored["true_steers"] >= gate["min_true_steers"])
    return {"status": "SCORED", "gate": gate, "headline": passes, **scored}


def label_of(acc):
    if acc["headline"]:
        return ""
    if acc["status"] != "SCORED":
        return " (indicative)"
    return f" (indicative: below the gate, precision {acc['precision']}, recall {acc['recall']})"


def short(window, acc):
    if window["status"] != "MEASURED":
        return "steers/task UNMEASURED"
    if window["steers_per_task_pct"] < 0:
        return f"steers/task n/a, no operator task{label_of(acc)}"
    return f"steers/task {window['steers_per_task_pct'] / 100:.2f}{label_of(acc)}"


def headline(window, week, acc):
    def text(c):
        if c["status"] != "MEASURED":
            return "UNMEASURED (no transcript record carries an origin field)"
        if c["steers_per_task_pct"] < 0:
            return f"no operator task ({c['tasks']} sessions with an operator turn)"
        return (f"{c['steers_per_task_pct'] / 100:.2f} steers per task "
                f"({c['steer']} steers over {c['tasks']} tasks; {c['ask']} asks, "
                f"{c['ack']} acks, {c['unblock']} unblocks)")
    note = "" if acc["headline"] else " [indicative: an undercount, not validated against hand labels]"
    return f"Steering: {text(window)} · trailing 7d: {text(week)}{note}"


def metrics_of(window, week):
    names = {"tasks": "steering_tasks", "turns": "steering_turns", "steer": "steering_steers",
             "ask": "steering_asks", "ack": "steering_acks", "unblock": "steering_unblocks",
             "steers_per_task_pct": "steers_per_task_pct"}
    measured = window["status"] == "MEASURED"
    out = {name: window[key] if measured else -1 for key, name in names.items()}
    out["steers_per_task_7d_pct"] = week["steers_per_task_pct"]
    return out


def collect(ctx):
    cfg = ctx["cfg"]
    if not cfg.steering.enabled:
        return {"metrics": {m: -1 for m in METRICS}, "status": "DISABLED",
                "reasons": ["steering.enabled is false"], "section": None, "alert_reasons": [],
                "files": {}, "indicative": []}
    window = counts(ctx["sessions"])
    week = counts(ctx["week_scan"]()["sessions"])
    acc = accuracy(cfg)
    kind_week = ctx.get("kind") == "weekly"
    reasons = [] if window["status"] == "MEASURED" else [
        "every operator turn in the window lacks an origin field, so none can be told apart "
        "from injected text"]
    detail = {"window": window, "trailing_7d": week, "accuracy": acc,
              "series_7d": series(ctx["week_scan"]()["sessions"], ctx["end"], cfg.limits.max_window_days),
              "headline_line": headline(window, week, acc),
              "short": short(week if kind_week else window, acc)}
    return {"metrics": metrics_of(window, week), "status": "MEASURED" if not reasons else "UNMEASURED",
            "reasons": reasons, "section": None, "alert_reasons": [], "detail": detail,
            "files": {}, "indicative": [] if acc["headline"] else list(INDICATIVE)}
