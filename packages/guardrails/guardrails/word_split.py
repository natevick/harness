import glob
import os
import re
from itertools import dropwhile

from . import PASS, deny
from .shell_text import ASSIGNMENT, KEYWORDS, commands, strip_prefixes

DECLARATIONS = frozenset(("export", "local", "typeset", "declare", "readonly"))
SPLITTING_SHELLS = frozenset(("sh", "bash", "ksh"))
QUOTED_USE = re.compile(r'"\$(?:(\w+)|\{(\w+)\})"')
USE = re.compile(r"\$(\w+)|\$\{(\w+)\}|\x01(\w+)\x01")
UNKNOWN = re.compile(r"[$\x00\x01]")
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


def turns_splitting_on(argv):
    if argv[0] in ("setopt", "set"):
        return any(word.lower().replace("_", "") == "shwordsplit" for word in argv[1:])
    return argv[0] == "emulate" and any(word in SPLITTING_SHELLS for word in argv[1:])


def resolve(text, values):
    known = USE.sub(lambda use: values.get(next(filter(None, use.groups())), use[0]), text)
    return os.path.expanduser(os.path.expandvars(known))


def is_command_line(value):
    words = value.split()
    if len(words) < 2 or ASSIGNMENT.match(value):
        return False
    if UNKNOWN.search(value):
        return "/" not in words[0] or any(word.startswith("-") for word in words[1:])
    return not os.path.exists(value) and not glob.glob(value)


def assignments(argv, values):
    if argv[0] == "for" and len(argv) > 3 and argv[2] == "in":
        items = [resolve(word, values) for word in argv[3:]]
        return [(argv[1], next(filter(is_command_line, items), items[0]))]
    words = argv[1:] if argv[0] in DECLARATIONS else argv
    pairs = [word.split("=", 1) for word in words if ASSIGNMENT.match(word)]
    if argv[0] not in DECLARATIONS and len(pairs) < len(words):
        return []
    return [(name, resolve(value, values)) for name, value in pairs]


def find(units, values):
    for unit in units:
        found = find(unit.inner, dict(values))
        if found:
            return found
        argv = list(dropwhile(KEYWORDS.__contains__, unit.argv))
        if not argv:
            continue
        if turns_splitting_on(argv):
            return None
        values.update(assignments(argv, values))
        head = strip_prefixes(argv)[:1]
        used = USE.fullmatch(head[0]) if head else None
        name = used and (used[1] or used[2])
        if name and is_command_line(values.get(name, "")):
            return name, values[name]
    return None


def check_command(command, shell):
    if os.path.basename(shell or "") != "zsh" or OPT_OUT.search(command or ""):
        return PASS
    marked = QUOTED_USE.sub(lambda use: "\x01%s\x01" % (use[1] or use[2]), command or "")
    found = find(commands(marked), {})
    if found is None:
        return PASS
    name, value = found
    shown = " ".join(re.sub(r"\x01(\w+)\x01", r"$\1", value).replace("\x00", "$(...)").split())
    return deny(DENIAL % {"name": name, "value": shown[:80]})
