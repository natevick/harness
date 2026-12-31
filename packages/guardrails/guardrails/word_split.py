import os
import re

from . import PASS, deny
from .shell_text import ASSIGNMENT, commands, strip_prefixes

DECLARATIONS = frozenset(("export", "local", "typeset", "declare", "readonly"))
SPLITTING_SHELLS = frozenset(("sh", "bash", "ksh"))
QUOTED_USE = re.compile(r'"\$(?:\w+|\{\w+\})"')
VARIABLE = re.compile(r"^\$(?:(\w+)|\{(\w+)\})$")
OPT_OUT = re.compile(r"word-split-ok")

DENIAL = """DENIED — zsh runs `$%(name)s` as one word, so this looks for a program literally named
`%(value)s`.

sh and bash split an unquoted variable on spaces. zsh does not, so the command never starts. Behind
`2>/dev/null` or inside a wait loop, that looks the same as a clean, empty result.

Rewrite one of these ways:
  %(name)s() { %(value)s "$@"; }; %(name)s args       # a function, works in every shell
  %(name)s=(%(value)s); "${%(name)s[@]}" args         # an array
  ${=%(name)s} args                                   # zsh: ask for the split

Is it one path with a space in it? Quote it: "$%(name)s". Deliberate? Add `# word-split-ok`."""


def runs_zsh():
    shell = os.environ.get("GUARDRAILS_SHELL") or os.environ.get("SHELL") or ""
    return shell.rsplit("/", 1)[-1] == "zsh"


def turns_splitting_on(argv):
    if argv[0] in ("setopt", "set"):
        return any(word.lower().replace("_", "") == "shwordsplit" for word in argv[1:])
    return argv[0] == "emulate" and any(word in SPLITTING_SHELLS for word in argv[1:])


def assigned(argv):
    words = argv[1:] if argv[0] in DECLARATIONS else argv
    pairs = [word.split("=", 1) for word in words if ASSIGNMENT.match(word)]
    if argv[0] in DECLARATIONS or len(pairs) == len(words):
        return pairs
    return []


def loop_values(argv):
    if argv[0] == "for" and len(argv) > 3 and argv[2] == "in":
        return [(argv[1], max(argv[3:], key=lambda word: len(word.split())))]
    return []


def is_several_words(value):
    return len(value.split()) > 1 and not os.path.exists(os.path.expandvars(value.strip()))


def find(units, values):
    for unit in units:
        found = find(unit.inner, dict(values))
        if found:
            return found
        if not unit.argv:
            continue
        if turns_splitting_on(unit.argv):
            return None
        values.update(assigned(unit.argv) or loop_values(unit.argv))
        head = strip_prefixes(unit.argv)[:1]
        used = VARIABLE.match(head[0]) if head else None
        name = used and (used[1] or used[2])
        if name and is_several_words(values.get(name, "")):
            return name, values[name]
    return None


def check_command(command):
    if not runs_zsh() or not (command or "").strip() or OPT_OUT.search(command):
        return PASS
    found = find(commands(QUOTED_USE.sub("\x00", command)), {})
    if found is None:
        return PASS
    name, value = found
    shown = " ".join(value.replace("\x00", "$(...)").split())
    return deny(DENIAL % {"name": name, "value": shown[:80]})
