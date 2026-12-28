import os
import re
import signal

from . import PASS, deny, warn
from .shell_text import KEYWORDS, PLACEHOLDER, commands, strip_prefixes

FULL_FLAG = re.compile(r"^-[a-zA-Z]*f$|^--full$")

DENIAL = """DENIED - pkill -f matches the shell running it.

The pattern you are searching for is, by construction, part of this command's own argv, so pkill
signals your own shell call. That terminates the tool call mid-run (exit 144) and leaves the
processes it was meant to replace still running.

Instead:
  * to stop your own:       record its process group when you start it, then  kill -- -<pgid>
  * to LOOK, not kill:      /bin/ps -eo pid,etime,cmd | grep -E '[m]ypattern'

Override when you are certain: GUARDRAILS_ALLOW_PKILL_F=1"""

NAME_DENIAL = """DENIED - killing by name or user can hit processes you did not start, including ones in containers.

To stop your own processes, signal the process group you recorded:
  kill -- -<pgid>      or      pkill -g <pgid>

If a kill by name or user is truly needed, ask the person you work for to run it. Where a
credential broker is installed, a kill they approve through `broker-run --sudo` passes this check.

Inside a container, kill the recorded pgid inside the container instead."""

LOOKUP_DENIAL = """DENIED - killing a parent PID, or a PID this same command looked up. A lookup can match a process
you did not start, and an orphan's parent can be the manager that runs the whole login.

To stop something you started, record its process group at the start and signal that:
  setsid <command> & echo $! > run.pgid
  kill -- -$(cat run.pgid)

If nothing was recorded, look first and stop there:
  /bin/ps -o pid,ppid,pgid,args -p <pid>
Read the name. If it is yours, kill that number in the next call."""

CAUTION = (
    "pgrep -f also matches this shell's own argv, so a hit may be your own command rather "
    "than the process you are checking. A count of 0 or 1 here is not evidence. Prefer: "
    "/bin/ps -eo pid,etime,cmd | grep -E '[m]ypattern'"
)


LOOKUPS = ("pgrep", "pidof")
GROUP_FIELDS = ("pgid", "pgrp", "pid")
PS_FORMAT = ("-o", "--format")
PS_SELECT = ("-p", "-q", "--pid", "--quick-pid")
PS_NO_HEADER = ("h", "-h", "--no-headers", "--no-heading")
LOOPS = ("while", "until", "for", "select")
ASSIGN = re.compile(r"^([A-Za-z_]\w*)(\+?)=(.*)$", re.DOTALL)
DECLARERS = ("export", "local", "declare", "typeset", "readonly")
READERS = ("read", "mapfile", "readarray")
NAME_WORD = re.compile(r"^[A-Za-z_]\w*$")
REFERENCE = re.compile(r"\$(?:([A-Za-z_]\w*)|\{(?:\([^)]*\))?[=!~^]*([A-Za-z_]\w*))")
SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
CONTAINER_RUNNERS = ("docker", "podman")
CONTAINER_VALUE_OPTIONS = ("-e", "--env", "-u", "--user", "-w", "--workdir", "--env-file", "--detach-keys")
SHELL_VALUE_OPTIONS = ("-o", "-O", "+o", "+O")
SHORT_SELECTORS = "gPs"
SHORT_MODIFIERS = "ecfinoxAH"
LONG_SELECTORS = ("pgroup", "parent", "session")
LONG_MODIFIERS = ("echo", "count", "full", "ignore-case", "newest", "oldest", "exact",
                  "ignore-ancestors", "require-handler")

SIGNAL_NAMES = "|".join(name[3:] for name in signal.Signals.__members__)
SIGNAL_WORD = rf"(?:\d+|(?:SIG)?(?:{SIGNAL_NAMES})|(?:SIG)?RT(?:MIN|MAX)(?:[+-]\d+)?)"
SIGNAL_FLAG = re.compile(rf"^-{SIGNAL_WORD}$")
SIGNAL_VALUE = re.compile(rf"^{SIGNAL_WORD}$")
IDS = re.compile(rf"^(?:\d+(?:,\d+)*|\$(?:\w+|\{{\w+\}}|\$|!)|{PLACEHOLDER})$")

FULL = "full"
NAME = "name"
LOOKUP = "lookup"
PGREP_FULL = "pgrep-full"


def matches_full(argv):
    return any(FULL_FLAG.match(token) for token in argv[1:])


def basename(token):
    return token.rsplit("/", 1)[-1]


def option_value(tokens, index, attached):
    if attached is not None:
        return attached, index
    if index < len(tokens):
        return tokens[index], index + 1
    return None, index


def scoped_to_ids(argv):
    tokens, index, selectors = argv[1:], 0, 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token.startswith("--") and len(token) > 2:
            option, equals, attached = token[2:].partition("=")
            if option in LONG_MODIFIERS and not equals:
                continue
            if option != "signal" and option not in LONG_SELECTORS:
                return False
            value, index = option_value(tokens, index, attached if equals else None)
            pattern = SIGNAL_VALUE if option == "signal" else IDS
            if not pattern.match(value or ""):
                return False
            selectors += option in LONG_SELECTORS
        elif token.startswith("-") and token != "-":
            if SIGNAL_FLAG.match(token):
                continue
            body, position = token[1:], 0
            while position < len(body):
                letter = body[position]
                position += 1
                if letter in SHORT_MODIFIERS:
                    continue
                if letter not in SHORT_SELECTORS:
                    return False
                value, index = option_value(tokens, index, body[position:] or None)
                if not IDS.match(value or ""):
                    return False
                selectors += 1
                break
        else:
            return False
    return selectors > 0


def container_command(rest):
    index = 0
    while index < len(rest) and rest[index].startswith("-"):
        index += 2 if rest[index] in CONTAINER_VALUE_OPTIONS else 1
    return rest[index + 1:]


def unwrap(argv):
    via_xargs = False
    while argv:
        stripped = strip_prefixes(argv)
        via_xargs = via_xargs or any(basename(token) == "xargs" for token in argv[:len(argv) - len(stripped)])
        argv = stripped
        if argv and basename(argv[0]) in CONTAINER_RUNNERS and argv[1:2] == ["exec"]:
            argv = container_command(argv[2:])
            continue
        break
    return argv, via_xargs


def shell_payload(argv):
    name = basename(argv[0])
    if name == "eval":
        return " ".join(argv[1:])
    if name not in SHELLS:
        return None
    index = 1
    while index < len(argv) and argv[index].startswith(("-", "+")):
        option = argv[index]
        if not option.startswith("--") and "c" in option[1:]:
            return argv[index + 1] if index + 1 < len(argv) else None
        index += 2 if option in SHELL_VALUE_OPTIONS else 1
    return None


def brokered(argv):
    options = argv[1:argv.index("--")] if "--" in argv else argv[1:]
    return "--sudo" in options


def references(argv, tracked):
    return any((match[1] or match[2]) in tracked for token in argv for match in REFERENCE.finditer(token))


def reads_recorded_group(argv):
    tokens, index, fields, selected = argv[1:], 0, [], False
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token in PS_NO_HEADER:
            continue
        if IDS.match(token):
            selected = True
            continue
        flag, attached = token[:2], token[2:] or None
        if token.startswith("--"):
            flag, equals, attached = token.partition("=")
            attached = attached if equals else None
        if flag not in PS_FORMAT + PS_SELECT:
            return False
        value, index = option_value(tokens, index, attached)
        if flag in PS_FORMAT:
            fields += [field.rstrip("=") for field in (value or "").split(",")]
        elif IDS.match(value or ""):
            selected = True
        else:
            return False
    return selected and bool(fields) and all(field in GROUP_FIELDS for field in fields)


def is_lookup(argv):
    name = basename(argv[0])
    return name in LOOKUPS or (name == "ps" and not reads_recorded_group(argv))


def has_lookup(parsed, tracked=()):
    for command in parsed:
        argv, _ = unwrap(command.argv)
        if argv and is_lookup(argv):
            return True
        if references(command.argv, tracked) or has_lookup(command.inner, tracked):
            return True
    return False


def without_keywords(argv):
    tokens = list(argv)
    while tokens and tokens[0] in KEYWORDS and tokens[0] not in LOOPS:
        tokens.pop(0)
    return tokens


def assignments(argv):
    tokens = [token for token in without_keywords(argv) if token not in LOOPS]
    if tokens and tokens[0] in DECLARERS:
        tokens = [token for token in tokens[1:] if not token.startswith("-")]
    found = [ASSIGN.match(token) for token in tokens]
    return [match.groups() for match in found] if all(found) else []


def loop_ends(parsed):
    ends, opened = {}, []
    for index, command in enumerate(parsed):
        head = without_keywords(command.argv)[:1]
        if head and head[0] in LOOPS:
            opened.append(index)
        elif head == ["done"] and opened:
            ends[opened.pop()] = index
    return ends


def array_words(parsed, index):
    following = parsed[index + 1] if index + 1 < len(parsed) else None
    if following and following.argv and following.argv[0].startswith((PLACEHOLDER, "$")):
        return [following]
    return []


def track(names, looked_up, tracked):
    if looked_up:
        tracked.update(names)
    else:
        tracked.difference_update(names)


def sends_no_signal(argv):
    return argv[1:2] in (["-0"], ["-l"], ["-L"]) or argv[1:3] in (["-s", "0"], ["-n", "0"])


def scan(parsed, findings, outer=(), tracked=()):
    tracked = set(tracked)
    lookup_in_pipe = False
    ends, fed_until = loop_ends(parsed), -1
    for index, command in enumerate(parsed):
        if index in ends and has_lookup([parsed[ends[index]]], tracked):
            fed_until = max(fed_until, ends[index])
        if not command.piped:
            lookup_in_pipe = False
        scan(command.inner, findings, tracked=tracked)
        substituted = command.inner
        if not substituted and any(PLACEHOLDER in token for token in command.argv):
            substituted = list(outer)
        for name, appended, value in assignments(command.argv):
            fed = PLACEHOLDER in value and has_lookup(substituted, tracked)
            fed = fed or references([value], tracked)
            fed = fed or (not value and has_lookup(array_words(parsed, index), tracked))
            if fed or not appended:
                track([name], fed, tracked)
        argv, via_xargs = unwrap(command.argv)
        if not argv:
            continue
        name = basename(argv[0])
        looked_up = references(argv, tracked) or has_lookup(substituted, tracked)
        payload = shell_payload(argv)
        if payload is not None:
            scan(commands(payload), findings, list(outer) + command.inner, tracked)
        elif name == "broker-run" and brokered(argv):
            continue
        elif name == "for":
            track(argv[1:2], looked_up, tracked)
        elif name in READERS:
            fed = looked_up or lookup_in_pipe or index < fed_until
            track([token for token in argv[1:] if NAME_WORD.match(token)], fed, tracked)
        elif name == "pkill":
            if matches_full(argv):
                findings.add(FULL)
            if not scoped_to_ids(argv):
                findings.add(NAME)
            elif looked_up:
                findings.add(LOOKUP)
        elif name == "killall":
            findings.add(NAME)
        elif name == "kill" and not sends_no_signal(argv) and (looked_up or (via_xargs and lookup_in_pipe)):
            findings.add(LOOKUP)
        elif name == "pgrep" and matches_full(argv):
            findings.add(PGREP_FULL)
        lookup_in_pipe = lookup_in_pipe or looked_up or is_lookup(argv)


def check_command(command):
    if not (command or "").strip():
        return PASS

    findings = set()
    scan(commands(command), findings, tracked=("PPID",))
    if NAME in findings:
        return deny(NAME_DENIAL)
    if LOOKUP in findings:
        return deny(LOOKUP_DENIAL)
    if FULL in findings and not os.environ.get("GUARDRAILS_ALLOW_PKILL_F"):
        return deny(DENIAL)
    if PGREP_FULL in findings:
        return warn(CAUTION)
    return PASS
