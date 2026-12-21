"""Project-local defaults for the replay dashboard's coverage controls."""

import json
import logging
from pathlib import Path

from worker_health.replay_sessions import write_json

logger = logging.getLogger(__name__)
SETTINGS = ("stop_on_full_coverage", "exit_on_full_coverage")


def preferences_path():
    return Path.cwd() / ".replay-tc-pool.json"


def read_preferences(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or any(key in data and not isinstance(data[key], bool) for key in SETTINGS):
        raise ValueError(f"Invalid replay preferences: {path}")
    return data


def apply_preferences(args):
    path = preferences_path()
    args.replay_preferences_path = path
    try:
        data = read_preferences(path)
    except (OSError, ValueError) as exc:
        logger.warning("Could not read replay preferences: %s", exc)
        return
    for key in SETTINGS:
        if key not in args.coverage_overrides and key in data:
            setattr(args, key, data[key])


def save_preference(path, key, value):
    if key not in SETTINGS:
        raise ValueError(f"Unsupported replay preference: {key}")
    try:
        data = read_preferences(path)
        data[key] = value
        write_json(path, data)
    except (OSError, ValueError) as exc:
        logger.warning("Could not save replay preference: %s", exc)
