import datetime as dt
import json
import os
import pathlib
import re

NOT_HUMAN = re.compile(
    r"^(?:PreToolUse|PostToolUse|Stop|UserPromptSubmit|SessionStart)\b"
    r"|hook additional context"
    r"|^\[Request interrupted"
    r"|^Caveat: The messages below"
    r"|^This session is being continued"
    r"|^API Error"
    r"|^<")
PASTED = re.compile(r'<pasted_content id="([^"]*)">(.*?)</pasted_content id="\1">', re.S)
GENUINE_SOURCES = ("typed", "queued", "suggestion_accepted", "sdk", None)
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
        return not any(isinstance(item, dict) and item.get("type") == "tool_result"
                       for item in content)
    return True


def user_parts(content):
    if isinstance(content, str):
        return [content.strip()] if content.strip() else []
    if not isinstance(content, list):
        return []
    return [b["text"].strip() for b in content
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
            and b["text"].strip()]


def operator_message(parts):
    kept, typed = [], []
    for part in parts:
        outside = PASTED.sub(" ", part).strip()
        if outside and NOT_HUMAN.search(outside):
            continue
        kept.append(PASTED.sub(r"\2", part).strip())
        typed.append(outside)
    text = " ".join(filter(None, kept))
    return text, " ".join(filter(None, typed)) or text


def genuine_origin(rec):
    origin = rec.get("origin")
    if isinstance(origin, dict) and origin.get("kind"):
        return origin["kind"] == "human" and rec.get("promptSource") in GENUINE_SOURCES
    return True


def has_origin(rec):
    origin = rec.get("origin")
    return isinstance(origin, dict) and bool(origin.get("kind"))


def queued_turn(rec):
    attached = rec.get("attachment")
    if not isinstance(attached, dict) or attached.get("type") != "queued_command":
        return None
    origin = attached.get("origin")
    if not isinstance(origin, dict) or origin.get("kind") != "human":
        return None
    if attached.get("commandMode") not in (None, "prompt"):
        return None
    prompt = attached.get("prompt")
    parts = user_parts(prompt)
    if not parts:
        return None
    text, typed = operator_message(parts)
    return ("human", text, typed) if text else ("synthetic", " ".join(parts), "")


def classify_user(rec):
    parts = user_parts((rec.get("message") or {}).get("content"))
    meta = rec.get("isMeta") or rec.get("isCompactSummary") or not genuine_origin(rec)
    text, typed = ("", "") if meta else operator_message(parts)
    return ("human", text, typed) if text else ("synthetic", " ".join(parts), "")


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


def session_path(path):
    if path.parent.name == "remote-control" and path.stem == path.parent.parent.name:
        return path.parent.parent.with_name(path.name)
    return path


def duplicates_parent(path):
    original = session_path(path)
    return original != path and original.is_file()


class ClaudeCode:
    name = "claude-code"

    def files(self, root):
        main, sub, errors = [], [], []
        for dirpath, dirnames, filenames in os.walk(
                root, onerror=lambda exc: errors.append(f"{exc.filename}: {exc.strerror}")):
            dirnames.sort()
            for name in sorted(filenames):
                path = pathlib.Path(dirpath) / name
                if name.endswith(".jsonl") and not duplicates_parent(path):
                    (sub if "subagents" in path.parts[len(root.parts):] else main).append(path)
        return sorted(main), sorted(sub), errors

    def events(self, path):
        seen = set()
        with open(path, errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                event = self.event(line.rstrip("\n"))
                if event["role"] == "human" and event["uuid"] and not event["queued"]:
                    seen.add(event["uuid"])
                if event["queued"] and event["source_uuid"] in seen:
                    event = dict(event, role="other", text="")
                yield event

    def event(self, line):
        rec = parse_record(line)
        if rec is None:
            return {"when": None, "role": "other", "raw": line, "text": "", "typed": "",
                    "model": None,
                    "message_id": None,
                    "uuid": None, "parent": None, "commands": [], "tool_uses": [],
                    "tool_results": [], "origin_known": False, "queued": False, "scripted": False,
                    "source_uuid": None}
        message = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        role = {"assistant": "assistant", "system": "system"}.get(rec.get("type"), "other")
        text = typed = ""
        queued = queued_turn(rec)
        if queued:
            role, text, typed = queued
        elif is_user_turn(rec):
            role, text, typed = classify_user(rec)
        elif role == "assistant":
            text = " ".join(user_parts(message.get("content")))
        tool_uses, tool_results = [], []
        for block in blocks(rec):
            if block.get("type") == "tool_use":
                tool_uses.append({"id": block.get("id"), "name": block.get("name") or "?"})
            elif block.get("type") == "tool_result":
                tool_results.append({"id": block.get("tool_use_id"),
                                     "is_error": bool(block.get("is_error")),
                                     "text": joined(texts(block.get("content")))})
        model, message_id = message.get("model"), message.get("id")
        return {"when": epoch_of(rec.get("timestamp")), "role": role, "raw": line, "text": text,
                "typed": typed,
                "model": model if isinstance(model, str) and model else None,
                "message_id": message_id if isinstance(message_id, str) else None,
                "uuid": rec.get("uuid"), "parent": rec.get("parentUuid"),
                "commands": COMMAND.findall(line) if role in ("human", "synthetic") else [],
                "tool_uses": tool_uses, "tool_results": tool_results,
                "origin_known": bool(queued) or has_origin(rec), "queued": bool(queued),
                "scripted": rec.get("entrypoint") == "sdk-cli" and not queued
                and not has_origin(rec),
                "source_uuid": (rec.get("attachment") or {}).get("source_uuid") if queued
                else None}


ADAPTERS = {ClaudeCode.name: ClaudeCode}


def get_adapter(name):
    if name not in ADAPTERS:
        raise UnknownAdapter(f"no transcript adapter named {name!r}; shipped: {sorted(ADAPTERS)}. "
                             "An adapter needs files(root) and events(path); see README.")
    return ADAPTERS[name]()
