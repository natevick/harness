import re

from . import PASS, deny
from .shell_text import ASSIGNMENT, structure_commands

FILTERS = frozenset(("head", "tail", "wc", "cut", "column", "less", "more", "tee", "nl", "fold", "rev", "expand"))
LEADING_KEYWORDS = frozenset(("if", "then", "elif", "else", "do", "while", "until", "!", "{", "time"))
NOT_COMMANDS = frozenset(("done", "fi", "esac", "}", "for", "case", "select"))
PIPEFAIL_SETTERS = frozenset(("set", "setopt"))

STATUS = re.compile(r"\$\{?\?\}?")
PIPESTATUS = re.compile(r"\$\{?(?:PIPESTATUS|pipestatus)")
OPT_OUT = re.compile(r"pipe-exit-ok")

DENIAL = """DENIED — this reads $? after piping into `%(filter)s`.

$? is the exit status of the LAST element of a pipeline. `%(filter)s` almost always exits 0, so the
status you are about to report belongs to the filter, not to the command you care about. pipefail is
off by default in POSIX shells (verified: `false | head` gives $? = 0), so nothing rescues this.

Rewrite one of these ways:
  cmd >/tmp/out 2>&1; rc=$?; head -20 /tmp/out     # capture status, then look
  cmd | head -20; rc=${PIPESTATUS[0]}              # bash: read the right element
  cmd | head -20; rc=${pipestatus[1]}              # zsh: same, arrays start at 1
  if cmd; then …                                     # test directly, no $? at all
  set -o pipefail; cmd | head -20; rc=$?            # make the pipeline inherit the failure

Deliberate and genuinely want the filter's status? Add `# pipe-exit-ok` to the command.

The general rule this enforces: a check that cannot fail proves nothing. Before reporting a probe as
passing, confirm it CAN go red."""


def pipelines(units):
    groups = []
    for unit in units:
        if unit.piped and groups:
            groups[-1].append(unit)
        else:
            groups.append([unit])
    return groups


def body(unit):
    words = list(unit.argv)
    while words and words[0] in LEADING_KEYWORDS:
        words.pop(0)
    return words


def is_command(group):
    if len(group) > 1:
        return True
    words = body(group[0])
    return bool(words) and words[0] not in NOT_COMMANDS


def reads_status(unit):
    return (any(STATUS.search(word) for word in unit.argv)
            and not any(PIPESTATUS.search(word) for word in unit.argv))


def ending_filter(group):
    last = group[-1]
    if last.background:
        return None
    if len(group) == 1:
        words = body(last)
        if last.inner and words and all(ASSIGNMENT.match(word) for word in words):
            return ending_filter(pipelines(last.inner)[-1])
        return None
    name = last.argv[0].rsplit("/", 1)[-1] if last.argv else ""
    return name if name in FILTERS else None


class Scan:
    def __init__(self):
        self.pipefail = False

    def note_pipefail(self, group):
        words = body(group[0])
        if not words or words[0] not in PIPEFAIL_SETTERS:
            return
        names = [word.lower().replace("_", "") for word in words[1:]]
        if "pipefail" in names:
            self.pipefail = "+o" not in words

    def run(self, units, previous=None):
        for group in pipelines(units):
            if previous and any(reads_status(unit) for unit in group):
                return previous
            for unit in group:
                found = self.run(unit.inner, previous)
                if found:
                    return found
            if is_command(group):
                self.note_pipefail(group)
                previous = None if self.pipefail else ending_filter(group)
        return None


def check_command(command):
    if not (command or "").strip() or OPT_OUT.search(command):
        return PASS

    filter_name = Scan().run(structure_commands(command))
    if filter_name is None:
        return PASS

    return deny(DENIAL % {"filter": filter_name})
