import types

from . import adapters, gate, joblogs, prfeedback, runs, sessions, steering

HUMAN = '{"type":"user","timestamp":"2026-01-01T00:00:00Z","message":{"role":"user","content":"no, that is wrong"}}'
TOOL_RESULT = ('{"type":"user","timestamp":"2026-01-01T00:00:00Z","message":{"role":"user",'
               '"content":[{"type":"tool_result","tool_use_id":"t1","is_error":true,"content":"boom"}]}}')
HOOK_OUTPUT = ('{"type":"user","timestamp":"2026-01-01T00:00:00Z","message":{"role":"user",'
               '"content":"PreToolUse:Bash hook additional context: stop"}}')
LIST_REMINDER = ('{"type":"user","timestamp":"2026-01-01T00:00:00Z","message":{"role":"user",'
                 '"content":[{"type":"text","text":"<system-reminder>x</system-reminder>"}]}}')
LIST_TYPED = ('{"type":"user","timestamp":"2026-01-01T00:00:00Z","message":{"role":"user",'
              '"content":[{"type":"text","text":"please check the parser"}]}}')
META_TYPED = ('{"type":"user","isMeta":true,"timestamp":"2026-01-01T00:00:00Z","message":'
              '{"role":"user","content":"please check the parser"}}')
QUEUED_HUMAN = ('{"type":"attachment","timestamp":"2026-01-01T00:00:00Z","attachment":{"type":'
                '"queued_command","prompt":"also check the parser","source_uuid":"s","commandMode":'
                '"prompt","origin":{"kind":"human"}}}')
QUEUED_NOTICE = ('{"type":"attachment","timestamp":"2026-01-01T00:00:00Z","attachment":{"type":'
                 '"queued_command","prompt":"job finished","source_uuid":"s","commandMode":'
                 '"task-notification","origin":{"kind":"task-notification"}}}')
ASSISTANT = ('{"type":"assistant","timestamp":"2026-01-01T00:00:00Z","message":{"role":"assistant",'
             '"content":[{"type":"text","text":"the MARKER-X guard now covers this"}]}}')
SYSTEM = '{"type":"system","timestamp":"2026-01-01T00:00:00Z","content":"MARKER-X fired"}'
PREREG = """## Pre-registered expectations for next retro
- T1 · `tool_errors` `<= 3` — fewer
- T2 · `tool_errors` `>= 100` — more
- T3 · `hand` — judged
- T4 · `not_a_metric` `== 0` — typo
- T5 · `source_down` `== 0` — source missing
- this row is malformed
"""


def adapter_cases(failures):
    adapter = adapters.ClaudeCode()
    roles = {name: adapter.event(line)["role"] for name, line in
             (("human", HUMAN), ("result", TOOL_RESULT), ("hook", HOOK_OUTPUT),
              ("assistant", ASSISTANT), ("junk", "not json"), ("list_reminder", LIST_REMINDER),
              ("list_typed", LIST_TYPED), ("meta", META_TYPED), ("queued", QUEUED_HUMAN),
              ("queued_notice", QUEUED_NOTICE))}
    expected = {"human": "human", "result": "other", "hook": "synthetic",
                "assistant": "assistant", "junk": "other", "list_reminder": "synthetic",
                "list_typed": "human", "meta": "synthetic", "queued": "human",
                "queued_notice": "other"}
    failures.extend(f"adapter role for {k} was {roles[k]}, wanted {v}"
                    for k, v in expected.items() if roles[k] != v)
    if adapter.event("not json")["when"] is not None:
        failures.append("an unparseable line carried a timestamp")


def marker_cases(failures):
    cfg = types.SimpleNamespace(markers={"x": "MARKER-X"}, delegation_tools=[])
    facts = sessions.new_facts(types.SimpleNamespace(stem="s", parent=types.SimpleNamespace(
        name="p")))
    adapter = adapters.ClaudeCode()
    for line in (ASSISTANT, SYSTEM):
        sessions.tally_event(facts, adapter.event(line), cfg, {})
    if facts["markers"]["x"] != 1:
        failures.append(f"marker fires were {facts['markers']['x']}: assistant prose must not "
                        "count and a system record must")


def log_cases(failures):
    cases = {"[t] end: failed=0": False, "Traceback (most recent call last)": True,
             "exit code 0": False, "exit code 2": True}
    failures.extend(f"is_failure_line({line!r}) was not {want}"
                    for line, want in cases.items() if joblogs.is_failure_line(line) is not want)


def expectation_cases(failures):
    parsed = runs.parse_expectations(PREREG)
    verdicts = {r["id"]: r["verdict"] for r in
                runs.evaluate(parsed["expectations"], {"tool_errors": 5, "source_down": -1})}
    expected = {"T1": "FAIL", "T2": "FAIL", "T3": "UNMEASURED", "T4": "UNMEASURED",
                "T5": "UNMEASURED"}
    failures.extend(f"expectation {k} scored {verdicts.get(k)}, wanted {v}"
                    for k, v in expected.items() if verdicts.get(k) != v)
    if len(parsed["malformed"]) != 1:
        failures.append("a malformed pre-registration row was not named")


def kill_cases(failures):
    adjudicated = [{"date": f"2026-01-{d:02d}", "adjudicated": True,
                    "empty_adopt_weeks_since_renewal": n} for d, n in ((4, 1), (11, 2), (18, 3))]
    if not gate.kill_rule(adjudicated, 3)["tripped"]:
        failures.append("three empty adjudicated weeks did not trip the kill rule")
    renewed = adjudicated + [{"date": "2026-01-19", "event": "operator_renewed"}]
    if gate.kill_rule(renewed, 3)["tripped"]:
        failures.append("a renewal did not reset the kill rule")


def trust_cases(failures):
    trusted = ["scanner[bot]"]
    cases = [({"tag": "human", "association": "NONE", "author": "x"}, False),
             ({"tag": "human", "association": "MEMBER", "author": "x"}, True),
             ({"tag": "bot", "association": "NONE", "author": "scanner[bot]"}, True),
             ({"tag": "bot", "association": "NONE", "author": "other[bot]"}, False)]
    failures.extend(f"body_trusted({item}) was not {want}" for item, want in cases
                    if prfeedback.body_trusted(item, trusted) is not want)


def steering_cases(failures):
    said = "The fetch is fixed and the tests pass."
    asked = "The fetch is fixed. Should I deploy it to staging?"
    cases = [("no, that is not what I asked for", said, "steer"),
             ("add a timeout to the fetch", "", "ask"),
             ("approved, ship it", said, "ack"),
             ("staging", asked, "unblock"),
             ("no", asked, "unblock"),
             ("no", said, "steer")]
    failures.extend(f"steering class of {text!r} was not {want}" for text, before, want in cases
                    if steering.classify_turn(text, (), before) != want)


def run():
    failures = []
    for case in (adapter_cases, marker_cases, log_cases, expectation_cases, kill_cases,
                 trust_cases, steering_cases):
        case(failures)
    return failures

