#!/usr/bin/env python3
import os
import sys

import hookio
from guardrails import ALLOW, pipes, word_split


def shell_of(event):
    login_shell = os.environ.get("SHELL") if event.harness == "claude" else ""
    return os.environ.get("GUARDRAILS_SHELL") or login_shell


def main():
    event = hookio.read("PreToolUse")
    if event is None or not event.is_shell:
        return 0
    guard, verdict = "pipes", pipes.check_command(event.command)
    if verdict.decision == ALLOW:
        split = word_split.check_command(event.command, shell_of(event))
        if split.decision != ALLOW:
            guard, verdict = "word-split", split
    return hookio.decide(event, guard, verdict)


if __name__ == "__main__":
    sys.exit(main())
