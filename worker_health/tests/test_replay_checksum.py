import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from worker_health import replay_checksum as checksum
from worker_health import replay_targets as targets


def source():
    return json.loads((Path(__file__).parent / "fixtures/replay_browsertime_task.json").read_text())


def test_instrumentation_preserves_commands_and_rejects_unsupported():
    original = source()
    clone = copy.deepcopy(original)
    assert checksum.instrument(clone, original) == "instrumented"
    assert clone["payload"]["command"][1:] == original["payload"]["command"]
    assert original == source()
    docker = copy.deepcopy(original)
    docker["tags"]["worker-implementation"] = "docker-worker"
    untouched = copy.deepcopy(docker)
    assert checksum.instrument(docker, docker) == "unsupported_worker"
    assert docker == untouched
    clone = copy.deepcopy(original)
    clone["payload"]["command"] = ["echo", "hello"]
    assert checksum.instrument(clone, original) == "unsupported_payload"


def run_diagnostic(tmp_path, candidates):
    proc = tmp_path / "proc"
    proc.mkdir(parents=True)
    for index, (name, verb, data) in enumerate(candidates):
        pid = proc / str(index + 10)
        pid.mkdir()
        binary = tmp_path / name
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(data)
        binary.chmod(0o755)
        (pid / "cmdline").write_bytes(str(binary).encode() + b"\0" + verb.encode() + b"\0")
        (pid / "exe").symlink_to(binary)
    script = checksum.SCRIPT.replace('"/proc"', repr(str(proc))).replace('"/proc/"', repr(str(proc) + "/"))
    return subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True).stdout.strip()


def test_process_discovery_and_ambiguity(tmp_path):
    data = b"worker binary"
    result = run_diagnostic(
        tmp_path,
        [("path with spaces/generic-worker-session-test", "run", data), ("generic-worker", "launch-agent", b"agent")],
    )
    checksum_line, details_line = result.splitlines()
    assert checksum_line == f"{checksum.MARKER} sha256={hashlib.sha256(data).hexdigest()}"
    details = json.loads(details_line.removeprefix(checksum.DETAILS_MARKER + " "))
    assert details["binary_path"].endswith("path with spaces/generic-worker-session-test")
    assert details["invocation"] == [details["binary_path"], "run"]
    assert details["version"] is None


def test_missing_process_and_multiple_controllers(tmp_path):
    assert run_diagnostic(tmp_path / "empty", []).splitlines()[0] == f"{checksum.MARKER} unknown"
    assert (
        run_diagnostic(
            tmp_path / "multiple",
            [("generic-worker", "run", b"x"), ("generic-worker-test", "run", b"y")],
        ).splitlines()[0]
        == f"{checksum.MARKER} unknown"
    )


def test_checksum_log_evidence_requires_one_valid_marker(mocker):
    response = mocker.MagicMock()
    response.__enter__.return_value = response
    response.iter_content.return_value = [f"{checksum.MARKER} sha256={'a' * 64}\n".encode()]
    mocker.patch.object(targets.requests, "get", return_value=response)
    queue = mocker.Mock()
    queue.buildUrl.return_value = "https://example.test/log"
    run = targets.execution_evidence("task", {"runs": [{"runId": 2, "workerId": "worker", "state": "completed"}]})[
        "runs"
    ][0]
    targets.collect_log_evidence(queue, "task", run)
    assert run["worker_checksum_sha256"] == "a" * 64
    assert run["run_id"] == 2 and run["worker_id"] == "worker"
    assert run["worker_checksum_source"]["artifact"] == "https://example.test/log"


def test_diagnostic_failure_does_not_fail_command(mocker):
    command = checksum.COMMAND.replace("python3 -c", "/definitely/missing/python3 -c", 1)
    result = subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert result.stdout.strip() == f"{checksum.MARKER} unknown"


def test_conflicting_log_markers_remain_unknown(mocker):
    response = mocker.MagicMock()
    response.__enter__.return_value = response
    response.iter_content.return_value = [
        f"{checksum.MARKER} sha256={'a' * 64}\n{checksum.MARKER} sha256={'b' * 64}\n".encode(),
    ]
    mocker.patch.object(targets.requests, "get", return_value=response)
    queue = mocker.Mock()
    run = targets.execution_evidence("task", {"runs": [{"runId": 0, "state": "completed"}]})["runs"][0]
    targets.collect_log_evidence(queue, "task", run)
    assert run["worker_checksum_sha256"] == "unknown"


def test_details_are_recorded_from_log(mocker):
    response = mocker.MagicMock()
    response.__enter__.return_value = response
    details = {
        "binary_path": "/some path/generic-worker",
        "invocation": ["/some path/generic-worker", "run"],
        "version": "119.0.0",
    }
    response.iter_content.return_value = [f"{checksum.DETAILS_MARKER} {json.dumps(details)}\n".encode()]
    mocker.patch.object(targets.requests, "get", return_value=response)
    queue = mocker.Mock()
    queue.buildUrl.return_value = "https://example.test/log"
    run = targets.execution_evidence("task", {"runs": [{"runId": 0, "state": "completed"}]})["runs"][0]
    targets.collect_log_evidence(queue, "task", run)
    assert run["worker_binary_path"] == details["binary_path"]
    assert run["worker_binary_invocation"] == details["invocation"]
    assert run["worker_binary_version"] == "119.0.0"
    assert run["worker_binary_details_source"]["artifact"] == "https://example.test/log"
    assert run["worker_checksum_sha256"] == "unknown"


def test_diagnostic_reads_worker_version(tmp_path):
    data = b"#!/bin/sh\nprintf 'generic-worker 119.0.0\\n'\n"
    lines = run_diagnostic(tmp_path, [("generic-worker", "run", data)]).splitlines()
    details = json.loads(lines[1].removeprefix(checksum.DETAILS_MARKER + " "))
    assert details["version"] == "119.0.0"
    assert lines[0] == f"{checksum.MARKER} sha256={hashlib.sha256(data).hexdigest()}"
