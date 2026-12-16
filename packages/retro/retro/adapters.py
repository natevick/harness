import datetime as dt
import json
import re

NOT_HUMAN = re.compile(
    r"^(?:PreToolUse|PostToolUse|Stop|UserPromptSubmit|SessionStart)\b"
    r"|hook additional context"
    r"|^\[Request interrupted"
    r"|^Caveat: The messages below"
    r"|^This session is being continued"
    r"|^API Error"
    r"|^<")
COMMAND = re.compile(r"<command-name>(/[a-z][a-z-]*)</command-name>")


class UnknownAdapter(Exception):
    pass


def texts(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for value in obj.values():
            yield from texts(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from texts(value)


def blocks(rec):
    message = rec.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                yield item


def is_user_turn(rec):
    message = rec.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return False
    content = message.get("content")
    if isinstance(content, list):
        return not any(isinstance(item, dict) and item.get("type") in ("tool_result", "image")
                       for item in content)
    return True


def epoch_of(stamp):
    if not isinstance(stamp, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.timestamp() if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc).timestamp()


def parse_record(line):
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


def joined(parts):
    return " ".join(p.strip() for p in parts if isinstance(p, str) and p.strip())


class ClaudeCode:
    name = "claude-code"

    def files(self, root):
        main, sub = [], []
        for path in sorted(root.rglob("*.jsonl")):
            (sub if "subagents" in path.parts[len(root.parts):] else main).append(path)
        return main, sub

    def events(self, path):
        with open(path, errors="replace") as handle:
            for line in handle:
                if line.strip():
                    yield self.event(line.rstrip("\n"))

    def event(self, line):
        rec = parse_record(line)
        if rec is None:
            return {"when": None, "role": "other", "raw": line, "text": "", "model": None,
                    "uuid": None, "parent": None, "commands": [], "tool_uses": [],
                    "tool_results": []}
        message = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        role = {"assistant": "assistant", "system": "system"}.get(rec.get("type"), "other")
        text = ""
        if is_user_turn(rec):
            text = joined(texts(message.get("content")))
            role = "synthetic" if NOT_HUMAN.search(text) or not text else "human"
        tool_uses, tool_results = [], []
        for block in blocks(rec):
            if block.get("type") == "tool_use":
                tool_uses.append({"id": block.get("id"), "name": block.get("name") or "?"})
            elif block.get("type") == "tool_result":
                tool_results.append({"id": block.get("tool_use_id"),
                                     "is_error": bool(block.get("is_error")),
                                     "text": joined(texts(block.get("content")))})
        model = message.get("model")
        return {"when": epoch_of(rec.get("timestamp")), "role": role, "raw": line, "text": text,
                "model": model if isinstance(model, str) and model else None,
                "uuid": rec.get("uuid"), "parent": rec.get("parentUuid"),
                "commands": COMMAND.findall(line) if role in ("human", "synthetic") else [],
                "tool_uses": tool_uses, "tool_results": tool_results}


ADAPTERS = {ClaudeCode.name: ClaudeCode}


def get_adapter(name):
    if name not in ADAPTERS:
        raise UnknownAdapter(f"no transcript adapter named {name!r}; shipped: {sorted(ADAPTERS)}. "
                             "An adapter needs files(root) and events(path); see README.")
    return ADAPTERS[name]()
