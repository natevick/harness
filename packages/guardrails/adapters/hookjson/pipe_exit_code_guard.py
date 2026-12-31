#!/usr/bin/env python3
import sys

import hookio
from guardrails import ALLOW, pipes, word_split

CHECKS = (("pipes", pipes.check_command), ("word-split", word_split.check_command))


def main():
    event = hookio.read("PreToolUse")
    if event is None or not event.is_shell:
        return 0
    for guard, check in CHECKS:
        verdict = check(event.command)
        if verdict.decision != ALLOW:
            break
    return hookio.decide(event, guard, verdict)


if __name__ == "__main__":
    sys.exit(main())
