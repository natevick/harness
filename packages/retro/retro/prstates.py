import collections
import concurrent.futures
import re
import time

from .prfeedback import GhError, GhMissing, iso_z, shared_guard

STATES = ("open", "merged", "closed", "UNMEASURED")
REF = re.compile(
    r"github\.com/(?P<url_owner>[\w.-]+)/(?P<url_repo>[\w.-]+)/pull/(?P<url_number>\d{1,6})\b"
    r"|(?<![\w./#-])(?:(?P<owner>[\w.-]+)/)?(?P<repo>[\w.-]*\w)#(?P<number>\d{1,6})\b"
    r"|(?<![\w./#-])(?:(?P<spaced_owner>[\w.-]+)/(?P<owned_repo>[\w.-]*\w)"
    r"|(?P<spaced_repo>[A-Za-z][\w.]*(?:-[\w.]+)+)) #(?P<spaced_number>\d{1,6})\b"
    r"|(?<!\w)#(?P<bare_number>\d{1,6})\b")
JOIN = re.compile(r"[\s,/&+]*(?:and\s+)?")


def refs(text):
    found, named = [], collections.defaultdict(set)
    for m in REF.finditer(text):
        owner = (m["url_owner"] or m["owner"] or m["spaced_owner"] or "").lower() or None
        repo = (m["url_repo"] or m["repo"] or m["spaced_repo"] or m["owned_repo"] or "").lower() \
            or None
        number = int(m["url_number"] or m["number"] or m["spaced_number"] or m["bare_number"])
        found.append((owner, repo, number, m.start(), m.end()))
        if repo:
            named[number].add((owner, repo))
    out, last, last_end = [], (None, None), None
    for owner, repo, number, start, end in found:
        if repo is None and len(named[number]) == 1:
            owner, repo = next(iter(named[number]))
        elif repo is None and not named[number] and last[1] \
                and JOIN.fullmatch(text[last_end:start]):
            owner, repo = last
        last, last_end = (owner, repo), end
        if (owner, repo, number) not in out:
            out.append((owner, repo, number))
    return out


def name_of(owner, repo, number):
    return f"{owner + '/' if owner else ''}{repo or ''}#{number}"


def state_row(name, state, at=None, reason=None):
    return {"pr": name, "state": state, "at": at, "reason": reason}


def read(run, owner, repo, number):
    path = f"repos/{owner}/{repo}/pulls/{number}"
    row = run(path)
    state = row.get("state") if isinstance(row, dict) else None
    if state not in ("open", "closed"):
        raise GhError(f"{path} returned no pull request state")
    if row.get("merged_at"):
        state = "merged"
    at = None if state == "open" else row.get("merged_at") or row.get("closed_at")
    return state_row(name_of(owner, repo, number), state, at)


def read_if_present(run, owner, repo, number):
    try:
        return read(run, owner, repo, number)
    except GhMissing:
        return None


def look_up(run, owners, ref):
    owner, repo, number = ref
    name = name_of(*ref)
    if repo is None:
        return state_row(name, "UNMEASURED", reason="the row names no repository for it"), None
    if owner and owner not in owners:
        return state_row(name, "UNMEASURED", reason="owner not allowlisted"), None
    hits, failures = [], []
    for candidate in [owner] if owner else owners:
        try:
            hits.append(read_if_present(run, candidate, repo, number))
        except Exception as exc:
            failures.append(str(exc) if isinstance(exc, GhError)
                            else f"unexpected {type(exc).__name__}: {exc}")
    hits = [hit for hit in hits if hit]
    if failures:
        reason = " | ".join(failures)
        return state_row(name, "UNMEASURED", reason=reason), f"{name}: {reason}"
    if len(hits) > 1:
        return state_row(name, "UNMEASURED", reason="more than one repository matches: "
                         + ", ".join(h["pr"] for h in hits)), None
    if not hits:
        return state_row(name, "UNMEASURED", reason="no such pull request found"), None
    return hits[0], None


def fetch(ctx, refs_by_row):
    cfg = ctx["cfg"]
    if not cfg.pr_feedback.enabled:
        return {"status": "DISABLED", "reasons": ["pr_feedback.enabled is false"], "prs": []}
    run, owners = shared_guard(ctx), [o.lower() for o in cfg.pr_feedback.owners]
    rows_by_ref = collections.defaultdict(list)
    for row_id, found in refs_by_row.items():
        for ref in found:
            rows_by_ref[ref].append(row_id)
    calls_before, reasons, prs = run.calls, [], {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.limits.pr_workers) as pool:
        looked_up = list(pool.map(lambda ref: look_up(run, owners, ref), rows_by_ref))
    for ref, (row, failure) in zip(rows_by_ref, looked_up):
        kept = prs.setdefault(row["pr"], dict(row, rows=[]))
        kept["rows"].extend(r for r in rows_by_ref[ref] if r not in kept["rows"])
        if failure and failure not in reasons:
            reasons.append(failure)
    counts = collections.Counter(p["state"] for p in prs.values())
    return {"status": "UNMEASURED" if reasons else "MEASURED", "reasons": reasons[:10],
            "reasons_total": len(reasons), "checked_at": iso_z(time.time()),
            "calls": run.calls - calls_before, "by_state": {s: counts[s] for s in STATES},
            "prs": list(prs.values())}


def line_of(row):
    detail = row["at"] or (f"({row['reason']})" if row["reason"] else "")
    return f"{row['pr']}: {row['state']} {detail}".rstrip()


def quote(rows, states):
    lines = collections.defaultdict(list)
    for pr in states["prs"]:
        for row_id in pr["rows"]:
            lines[row_id].append(line_of(pr))
    for row in rows:
        row["prs"] = lines[row["id"]]


def show(ctx, texts):
    states = fetch(ctx, {text: refs(text) for text in texts})
    for text in texts:
        named = [p for p in states["prs"] if text in p["rows"]]
        for pr in named or [state_row(text, "UNMEASURED", reason="names no pull request that "
                                      "could be looked up")]:
            print(line_of(pr))
    return 0
