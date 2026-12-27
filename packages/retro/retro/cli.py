import argparse
import json
import os
import pathlib
import sys
import time

from . import adapters, check, collect, driver, fixer, gate, prstates, runs, selftest, steering
from . import config as configmod

DEFAULT_CONFIG = "~/.harness/retro/config.json"


def window_flags(parser):
    days = os.environ.get("RETRO_DAYS")
    parser.add_argument("--days", type=int, default=int(days) if days else None)
    parser.add_argument("--kind", choices=("auto", *runs.KINDS),
                        default=os.environ.get("RETRO_KIND", "auto"))
    parser.add_argument("--until", default=None)
    parser.add_argument("--outdir", default=None)
    parser.add_argument("--dry-run", action="store_true",
                        default=os.environ.get("RETRO_DRYRUN") == "1")


def build_parser():
    parser = argparse.ArgumentParser(prog="retro")
    parser.add_argument("--config", default=os.environ.get("HARNESS_RETRO_CONFIG", DEFAULT_CONFIG))
    sub = parser.add_subparsers(dest="command", required=True)
    window_flags(sub.add_parser("collect"))
    window_flags(sub.add_parser("run"))
    checker = sub.add_parser("check")
    checker.add_argument("--job-start", type=float, required=True)
    checker.add_argument("--job-end", type=float, default=None)
    checker.add_argument("--manifest-sha256", default=None)
    sub.add_parser("self-test")
    adjudicate = sub.add_parser("adjudicate")
    adjudicate.add_argument("--date", required=True)
    adjudicate.add_argument("--empty-weeks", type=int, required=True)
    scorer = sub.add_parser("steering-check")
    scorer.add_argument("--labels", default=None)
    renew = sub.add_parser("renew")
    renew.add_argument("--date", default=None)
    sub.add_parser("pr-state").add_argument("prs", nargs="+")
    fix_parser(sub.add_parser("fix"))
    return parser


def fix_parser(parser):
    sub = parser.add_subparsers(dest="fix_command", required=True)
    for name in ("launch", "queue"):
        sub.add_parser(name).add_argument("--run-dir", required=True)
    for name, flags in (("done", ("--rows", "--pr", "--summary")), ("claim", ("--row",)),
                        ("skip", ("--row", "--reason")),                        ("none", ("--reason",))):
        child = sub.add_parser(name)
        for flag in ("--launch", *flags):
            child.add_argument(flag, required=True)
    sub.add_parser("watch")
    sub.add_parser("outcomes")


def show(value):
    print(json.dumps(value, indent=2, ensure_ascii=False))
    return 0


def fix(args, cfg):
    actions = {
        "launch": lambda: fixer.launch(cfg, args.run_dir),
        "queue": lambda: show(fixer.queue(cfg, pathlib.Path(args.run_dir).resolve())),
        "claim": lambda: fixer.claim(cfg, args.launch, args.row),
        "done": lambda: fixer.done(cfg, args.launch, args.rows.replace(",", " ").split(), args.pr,
                                   args.summary),
        "skip": lambda: fixer.skip(cfg, args.launch, args.row, args.reason),
        "none": lambda: fixer.none(cfg, args.launch, args.reason),
        "watch": lambda: fixer.watch(cfg),
        "outcomes": lambda: show(fixer.outcomes(cfg)),
    }
    try:
        return actions[args.fix_command]()
    except fixer.FixError as exc:
        print(f"retro fix: {exc}", file=sys.stderr)
        return 1


def append_row(cfg, row):
    gate.append_history(pathlib.Path(cfg.state_dir) / collect.HISTORY_FILE, row)
    print(f"recorded {row}")
    return 0


def dispatch(args, cfg):
    if args.command == "collect":
        return collect.run(cfg, args)[0]
    if args.command == "run":
        return driver.drive(cfg, args)
    if args.command == "pr-state":
        return prstates.show({"cfg": cfg, "shared": {}}, args.prs)
    if args.command == "fix":
        return fix(args, cfg)
    if args.command == "check":
        verdict = check.check(cfg, sys.stdin.read(), args.job_start, args.job_end,
                              args.manifest_sha256)
        print(verdict["message"])
        if verdict["ok"]:
            print(f"RUN_DIR={verdict['run_dir']}")
        return 0 if verdict["ok"] else 1
    if args.command == "steering-check":
        cfg.steering.labels = str(pathlib.Path(args.labels).resolve()) if args.labels \
            else cfg.steering.labels
        accuracy = steering.accuracy(cfg)
        print(json.dumps(accuracy, indent=2))
        return 0 if accuracy["headline"] else 1
    if args.command == "adjudicate":
        return append_row(cfg, {"date": args.date, "kind": "weekly", "adjudicated": True,
                                "empty_adopt_weeks_since_renewal": args.empty_weeks})
    date = args.date or configmod.local_date(cfg, time.time())
    return append_row(cfg, {"date": date, "event": "operator_renewed"})


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "self-test":
        failures = selftest.run()
        print("\n".join(failures) if failures else "self-test passed")
        return 1 if failures else 0
    try:
        cfg = configmod.load(args.config)
        adapters.get_adapter(cfg.transcripts.adapter)
    except (configmod.ConfigError, adapters.UnknownAdapter) as exc:
        print(f"retro: {exc}", file=sys.stderr)
        return 2
    return dispatch(args, cfg)
