"""Optional, best-effort Generic Worker provenance in Linux task logs."""

import re
import shlex

MARKER = "[replay-worker-checksum]"
DETAILS_MARKER = "[replay-worker-details]"

# Run in a child process so neither discovery nor hashing changes the workload's status.
SCRIPT = r"""import hashlib, json, os, re, subprocess
marker = "[replay-worker-checksum]"
path = None
invocation = None
try:
    candidates = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/" + pid + "/cmdline", "rb") as f:
                args = f.read().split(b"\0")
            if len(args) < 2 or args[1] != b"run":
                continue
            name = os.path.basename(os.fsdecode(args[0]))
            if name != "generic-worker" and not name.startswith("generic-worker-"):
                continue
            try:
                path = os.readlink("/proc/" + pid + "/exe")
            except OSError:
                path = os.fsdecode(args[0])
                if not os.path.isabs(path):
                    continue
            candidates.append((path, os.fsdecode(args[0])))
        except (OSError, ValueError):
            continue
    if len(candidates) != 1:
        raise ValueError("missing or ambiguous controller")
    path, executable_arg = candidates[0]
    invocation = [executable_arg, "run"]
    with open(path, "rb") as f:
        digest = hashlib.sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    print(marker + " sha256=" + digest.hexdigest(), flush=True)
except Exception:
    print(marker + " unknown", flush=True)
details = {"binary_path": path, "invocation": invocation, "version": None}
if path:
    try:
        result = subprocess.run([path, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3, check=True)
        text = result.stdout.decode("utf-8", errors="replace")[:1024]
        match = re.search(r"(?<![0-9])([0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9._-]+)?)", text)
        if match:
            details["version"] = match.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
print("[replay-worker-details] " + json.dumps(details, ensure_ascii=True), flush=True)
"""
COMMAND = f"python3 -c {shlex.quote(SCRIPT)} || printf '%s\\n' '{MARKER} unknown'"


def instrument(definition, source):
    """Instrument only recognizably Linux Generic Worker shell-command payloads."""
    if source.get("tags", {}).get("worker-implementation") != "generic-worker":
        return "unsupported_worker"
    platform = source.get("extra", {}).get("treeherder", {}).get("machine", {}).get("platform", "")
    command = definition.get("payload", {}).get("command")
    if not isinstance(platform, str) or not re.search(r"(?:^|[-_/])linux", platform, re.IGNORECASE):
        return "unsupported_os"
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(item, list) and item and all(isinstance(arg, str) for arg in item) for item in command)
    ):
        return "unsupported_payload"
    command.insert(0, ["/bin/sh", "-c", COMMAND])
    return "instrumented"
