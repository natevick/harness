import subprocess
import sys


def fill(parts, values):
    out = []
    for part in parts:
        for key, value in values.items():
            part = part.replace(key, value)
        out.append(part)
    return out


def render(path, values):
    text = path.read_text()
    for key, value in values.items():
        text = text.replace(key, value)
    return text


def deliver(cfg, text):
    if not cfg.notify_command:
        print(text)
        return True
    try:
        done = subprocess.run(cfg.notify_command, input=text, text=True, capture_output=True,
                              timeout=cfg.limits.notify_timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"notify failed: {type(exc).__name__}", file=sys.stderr)
        return False
    return done.returncode == 0
