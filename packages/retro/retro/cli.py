import argparse
import os
import pathlib
import sys
import time

from . import adapters, check, collect, driver, gate, runs, selftest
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
    renew = sub.add_parser("renew")
    renew.add_argument("--date", default=None)
    return parser


def append_row(cfg, row):
    gate.append_history(pathlib.Path(cfg.state_dir) / collect.HISTORY_FILE, row)
    print(f"recorded {row}")
    return 0


def dispatch(args, cfg):
    if args.command == "collect":
        return collect.run(cfg, args)[0]
    if args.command == "run":
        return driver.drive(cfg, args)
    if args.command == "check":
        verdict = check.check(cfg, sys.stdin.read(), args.job_start, args.job_end,
                              args.manifest_sha256)
        print(verdict["message"])
        if verdict["ok"]:
            print(f"RUN_DIR={verdict['run_dir']}")
        return 0 if verdict["ok"] else 1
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
