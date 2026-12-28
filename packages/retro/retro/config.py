import copy
import datetime as dt
import json
import pathlib
import types
import zoneinfo

DEFAULTS = {
    "transcripts": {
        "adapter": "claude-code",
        "root": "~/.claude/projects",
        "agent_project_prefixes": [],
        "min_session_tool_calls": 5,
    },
    "output_dir": "~/.harness/retro/runs",
    "run_dir_prefix": "retro-",
    "state_dir": "~/.harness/retro/state",
    "timezone": "UTC",
    "weekly_day": "sunday",
    "operator_status": "operator",
    "metric_aliases": {},
    "site_notes": None,
    "own_run_marker": "harness-retro-run",
    "unattended_prompt_regex": "(?!)",
    "launcher_prompt_regex": "(?!)",
    "steering": {"enabled": True, "labels": None, "min_precision": 0.7, "min_recall": 0.6,
                 "min_true_steers": 8},
    "delegation_tools": ["Agent", "Task"],
    "model_families": [],
    "markers": {},
    "harness_emitted_markers": [],
    "marker_source_dir": None,
    "job_logs": {"dir": None, "glob": "*.log"},
    "escaped_defects": {"enabled": False},
    "pr_feedback": {
        "enabled": False,
        "author": None,
        "owners": [],
        "trusted_bots": [],
        "self_bots": [],
        "gh_command": "gh",
        "owner_commands": {},
    },
    "limits": {
        "cluster_size": 6,
        "max_clusters": 8,
        "max_window_days": 7,
        "blind_window_days": 7,
        "quiet_below_transcripts": 5,
        "empty_window_floor_hours": None,
        "kill_after_empty_weeks": 3,
        "own_run_head_bytes": 262144,
        "min_weekly_synthesis_bytes": 800,
        "min_daily_synthesis_bytes": 400,
        "min_report_bytes": 1200,
        "pr_call_timeout": 60,
        "pr_workers": 6,
        "pr_max_pages": 10,
        "pr_body_limit": 2000,
        "pr_max_items": 200,
        "pr_retry_budget": 4,
        "pr_failure_budget": 8,
        "pr_fetch_deadline": 300,
        "pr_call_budget": 400,
        "unmeasured_streak_alert": 3,
        "esc_max_cohort": 60,
        "esc_max_file_calls": 30,
        "pr_cursor_max_days": 7,
        "pr_search_slack": 3600,
        "agent_timeout": 3600,
        "notify_timeout": 60,
        "session_open_timeout": 60,
    },
    "fix": {
        "enabled": False,
        "session_command": [],
        "repos": [],
        "skip_sections": [],
        "max_open_prs": 3,
        "max_skips": 8,
        "overdue_minutes": 180,
        "abandoned_days": 3,
    },
    "agent_command": [],
    "notify_command": None,
}

FREEFORM = ("markers", "metric_aliases", "owner_commands")
PATH_KEYS = (("transcripts", "root"), ("steering", "labels"), ("job_logs", "dir"), ("marker_source_dir",),
             ("output_dir",), ("state_dir",), ("site_notes",))
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class ConfigError(Exception):
    pass


def type_matches(default, value):
    if default is None:
        return True
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, float):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, type(default))


def merge(defaults, given, trail=""):
    if not isinstance(given, dict):
        raise ConfigError(f"{trail or 'config'} must be an object")
    unknown = sorted(set(given) - set(defaults))
    if unknown:
        raise ConfigError(f"unknown config keys under {trail or 'top level'}: {unknown}")
    out = {}
    for key, default in defaults.items():
        if key not in given:
            out[key] = copy.deepcopy(default)
        elif isinstance(default, dict) and default and key not in FREEFORM:
            out[key] = merge(default, given[key], f"{trail}{key}.")
        elif type_matches(default, given[key]):
            out[key] = given[key]
        else:
            raise ConfigError(f"{trail}{key} must be {type(default).__name__}")
    return out


def resolve_paths(data, base):
    for keys in PATH_KEYS:
        holder = data
        for key in keys[:-1]:
            holder = holder[key]
        if holder[keys[-1]] is not None:
            path = pathlib.Path(holder[keys[-1]]).expanduser()
            holder[keys[-1]] = str(path if path.is_absolute() else (base / path).resolve())


def namespace(data):
    return types.SimpleNamespace(**{
        key: namespace(value) if isinstance(value, dict) and key not in FREEFORM else value
        for key, value in data.items()})


def validate(data):
    if data["weekly_day"] not in WEEKDAYS:
        raise ConfigError(f"weekly_day must be one of {WEEKDAYS}")
    if data["timezone"] != "UTC":
        try:
            zoneinfo.ZoneInfo(data["timezone"])
        except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigError(f"timezone {data['timezone']!r} is not known: {exc}")
    pr = data["pr_feedback"]
    if (pr["enabled"] or data["escaped_defects"]["enabled"]) and not (pr["author"] and pr["owners"]):
        raise ConfigError("pr_feedback.enabled and escaped_defects.enabled need "
                          "pr_feedback.author and a non-empty pr_feedback.owners allowlist")
    for owner, argv in data["pr_feedback"]["owner_commands"].items():
        if not argv or not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
            raise ConfigError(f"pr_feedback.owner_commands.{owner} must be a list of arguments")
    for bot in data["pr_feedback"]["self_bots"]:
        if not isinstance(bot, dict) or set(bot) != {"repo", "login_regex"}:
            raise ConfigError("each pr_feedback.self_bots entry needs repo and login_regex")
    if data["site_notes"] and not pathlib.Path(data["site_notes"]).is_file():
        raise ConfigError(f"site_notes {data['site_notes']} is not a file")
    fix = data["fix"]
    if fix["enabled"] and not (fix["session_command"] and fix["repos"]):
        raise ConfigError("fix.enabled needs fix.session_command and a non-empty fix.repos allowlist")


def load(path):
    path = pathlib.Path(path).expanduser()
    try:
        given = json.loads(path.read_text())
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc.strerror}")
    except ValueError as exc:
        raise ConfigError(f"config {path} is not valid JSON: {exc}")
    data = merge(DEFAULTS, given)
    resolve_paths(data, path.parent.resolve())
    validate(data)
    cfg = namespace(data)
    cfg.path = str(path.resolve())
    return cfg


def tzinfo(cfg):
    if cfg.timezone == "UTC":
        return dt.timezone.utc
    return zoneinfo.ZoneInfo(cfg.timezone)


def local_date(cfg, epoch):
    return dt.datetime.fromtimestamp(epoch, tzinfo(cfg)).strftime("%Y-%m-%d")


def local_weekday(cfg, epoch):
    return WEEKDAYS[dt.datetime.fromtimestamp(epoch, tzinfo(cfg)).weekday()]
