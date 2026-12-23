"""Smoke-test the packaged command targets without accessing remote services."""

import subprocess
import sys
from pathlib import Path

import pytest
import toml


COMMANDS = (
    "tc-task",
    "create-tc-task",
    "replay-tc-task",
    "replay-tc-pool",
    "fitness-check",
    "list-workers",
    "missing-workers",
    "quarantine-tool",
    "safe-runner",
    "workers-idle",
    "wait-for-tc-idle",
)


@pytest.mark.parametrize("command", COMMANDS)
def test_command_help(command):
    config = toml.load(Path(__file__).resolve().parents[1] / "pyproject.toml")
    module, function = config["project"]["scripts"][command].split(":")
    result = subprocess.run(
        [sys.executable, "-c", f"from {module} import {function}; raise SystemExit({function}())", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout.lower()
