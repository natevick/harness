import argparse
import contextlib
import datetime as dt
import io
import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest
from unittest import mock

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PACKAGE))

from retro import collect, runs  # noqa: E402
from retro import config as configmod  # noqa: E402

FAKE_GH = PACKAGE / "tests" / "fixtures" / "fake-gh"
END = dt.datetime(2026, 3, 2, 9, 0, tzinfo=dt.timezone.utc).timestamp()
UNTIL = "2026-03-02T09:00:00Z"
DAY = 86400


def stamp(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pasted(text, block="a1b2"):
    return f'<pasted_content id="{block}">\n{text}\n</pasted_content id="{block}">'


def human(epoch, text, **extra):
    record = {"type": "user", "timestamp": stamp(epoch), "origin": {"kind": "human"},
              "promptSource": "typed", "message": {"role": "user", "content": text}}
    record.update(extra)
    return json.dumps(record)


def human_blocks(epoch, texts, **extra):
    record = {"type": "user", "timestamp": stamp(epoch), "origin": {"kind": "human"},
              "promptSource": "typed", "message": {
                  "role": "user", "content": [{"type": "text", "text": t} for t in texts]}}
    record.update(extra)
    return json.dumps(record)


def queued(epoch, text, kind="human", source="src-1", mode="prompt", uuid=None):
    return json.dumps({"type": "attachment", "timestamp": stamp(epoch), "uuid": uuid,
                       "attachment": {"type": "queued_command", "prompt": text,
                                      "source_uuid": source, "commandMode": mode,
                                      "origin": {"kind": kind}}})


def screenshot(epoch, text):
    record = json.loads(human_blocks(epoch, [text]))
    record["message"]["content"].insert(0, {"type": "image", "source": {"type": "base64"}})
    return json.dumps(record)


def assistant(epoch, tools=0, text=None, model="demo-model", message_id=None):
    blocks = [{"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {}}
              for i in range(tools)]
    if text:
        blocks.append({"type": "text", "text": text})
    return json.dumps({"type": "assistant", "timestamp": stamp(epoch),
                       "message": {"role": "assistant", "model": model, "content": blocks,
                                   **({"id": message_id} if message_id else {})}})


def tool_error(epoch, tool_id="t0", text="boom"):
    return json.dumps({"type": "user", "timestamp": stamp(epoch), "message": {
        "role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id,
                                     "is_error": True, "content": text}]}})


def system(epoch, text):
    return json.dumps({"type": "system", "timestamp": stamp(epoch), "content": text})


def busy_session(epoch, prompt="please do the thing"):
    return [human(epoch, prompt), assistant(epoch + 1, tools=6), tool_error(epoch + 2)]


def make_args(**overrides):
    values = {"days": 1, "kind": "daily", "until": UNTIL, "outdir": None, "dry_run": False}
    values.update(overrides)
    return argparse.Namespace(**values)


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.transcripts = self.base / "transcripts" / "-work-demo"
        self.transcripts.mkdir(parents=True)
        self.output = self.base / "runs"
        self.state = self.base / "state"
        self.tripwire = self.base / "tripwire"
        self.tripwire.mkdir()
        gh = self.tripwire / "gh"
        gh.write_text(f"#!/bin/sh\necho reached >> {self.tripwire}/hits\nexit 99\n")
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        env = mock.patch.dict(os.environ, {"PATH": f"{self.tripwire}:{os.environ['PATH']}"})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.assertFalse((self.tripwire / "hits").exists(), "the real gh was reached")

    def config(self, **overrides):
        data = {"transcripts": {"root": str(self.base / "transcripts")},
                "output_dir": str(self.output), "state_dir": str(self.state)}
        for key, value in overrides.items():
            if isinstance(value, dict) and isinstance(data.get(key), dict):
                data[key].update(value)
            else:
                data[key] = value
        path = self.base / "config.json"
        path.write_text(json.dumps(data))
        return configmod.load(path)

    def session(self, name, lines, mtime=None, folder=None):
        path = (folder or self.transcripts) / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n")
        when = END - 3600 if mtime is None else mtime
        os.utime(path, (when, when))
        return path

    def collect(self, cfg, extra=None, **overrides):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code, outdir = collect.run(cfg, make_args(**overrides), extra)
        self.stdout = out.getvalue()
        return code, outdir

    def manifest(self, outdir):
        return json.loads((outdir / "manifest.json").read_text())

    def locked_dir(self, name="locked"):
        path = self.transcripts / name
        path.mkdir()
        (path / "x.jsonl").write_text("{}\n")
        path.chmod(0)
        self.addCleanup(path.chmod, 0o755)
        return path

    def seed_sessions(self, count=6, start=None):
        for i in range(count):
            self.session(f"s{i}", busy_session((start or END - 7200) + i * 60))

    def finished_run(self, name, end, kind="weekly", ok=True, marker=True, tasks=None,
                     synthesis="x" * 900, sources=None, dry_run=False):
        path = self.output / f"{runs.DIR_PREFIX}{name}"
        path.mkdir(parents=True)
        manifest = {"kind": kind, "dry_run": dry_run, "run_gate": {"ok": ok},
                    "window": {"end_epoch": end}, "sources": sources or {}}
        (path / "manifest.json").write_text(json.dumps(manifest))
        (path / "SYNTHESIS.md").write_text(synthesis)
        (path / "TASKS.md").write_text(tasks or "| id | task | status |\n|---|---|---|\n")
        if marker:
            (path / runs.OUTCOME_MARKER).write_text("DELIVERED\n")
        return path
