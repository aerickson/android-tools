import json
from pathlib import Path
from types import SimpleNamespace

from worker_health import replay_publish as publish


def test_report_escapes_content_and_links_only_task_ids():
    page = publish.render_report(
        {
            "source_pool": "<source>",
            "rows": [
                {
                    "name": "<script>",
                    "source_task_id": "a/b",
                    "tasks": [{"task_id": "replay", "url": "javascript:alert(1)"}],
                },
            ],
        },
    )
    assert "&lt;script&gt;" in page and "<script>" not in page
    assert "/tasks/a%2Fb" in page and "/tasks/replay" in page
    assert "javascript:" not in page
    assert "does not update automatically" in page
    assert "#__quick_nav" in page and 'content:"Quick"' in page


def test_report_displays_attempt_sources_and_mixed_sources():
    page = publish.render_report(
        {
            "rows": [
                {
                    "name": "example",
                    "source_task_id": "current",
                    "different_source_tasks": True,
                    "tasks": [
                        {"task_id": "first", "source_task_id": "source-a", "state": "failed"},
                        {"task_id": "second", "source_task_id": "source-b", "state": "completed"},
                        {"task_id": "old", "state": "failed"},
                    ],
                },
            ],
        },
    )
    assert "Attempt 1" in page and "/tasks/first" in page and "/tasks/source-a" in page
    assert "Attempt 2" in page and "/tasks/second" in page and "/tasks/source-b" in page
    assert "Different source tasks" in page and "source —" in page


def test_publish_creates_only_html_and_respects_quick_result(tmp_path, mocker):
    (tmp_path / "report.json").write_text(json.dumps({"rows": []}))
    mocker.patch("sys.argv", ["publish_replay_report.py", str(tmp_path), "--site", "test-replay"])
    calls = []

    def run(command, check):
        calls.append(command)
        if command[1] == "deploy":
            files = {path.name: path for path in Path(command[2]).iterdir()}
            assert set(files) == {"index.html", "report.html"}
            assert "Replay pool results" in files["index.html"].read_text()
            assert files["report.html"].read_text() == files["index.html"].read_text()
        return SimpleNamespace(returncode=0)

    mocker.patch("worker_health.replay_publish.subprocess.run", side_effect=run)
    assert publish.main() == 0
    assert calls[0][0:2] == ["quick", "deploy"]
    assert calls[0][-1] == "test-replay"
    assert calls[1] == ["quick", "url", "test-replay"]


def test_failed_deploy_does_not_print_site_url(tmp_path, mocker):
    (tmp_path / "report.json").write_text('{"rows": []}')
    mocker.patch("sys.argv", ["publish_replay_report.py", str(tmp_path)])
    run = mocker.patch("worker_health.replay_publish.subprocess.run", return_value=SimpleNamespace(returncode=1))
    assert publish.main() == 1
    assert run.call_count == 1


def test_report_links_valid_pools_and_keeps_invalid_values_as_text():
    page = publish.render_report(
        {
            "source_pool": "releng-hardware/gecko-t-linux-talos-2404",
            "destination_pool": "releng-hardware/gecko-t-linux-talos-2404-multi",
            "rows": [],
        },
    )
    for pool in ("gecko-t-linux-talos-2404", "gecko-t-linux-talos-2404-multi"):
        assert (
            f'href="https://firefox-ci-tc.services.mozilla.com/provisioners/releng-hardware/'
            f'worker-types/{pool}?sortBy=Last%20Active&amp;sortDirection=desc"'
        ) in page
        assert f">releng-hardware/{pool}</a>" in page
    invalid = publish.render_report({"source_pool": "<script>/foo", "destination_pool": None, "rows": []})
    assert "&lt;script&gt;/foo" in invalid
    assert "<script>" not in invalid
    assert "/provisioners/" not in invalid


def test_report_shows_observed_worker_binary_details():
    page = publish.render_report(
        {
            "rows": [
                {
                    "name": "work",
                    "tasks": [
                        {
                            "task_id": "attempt",
                            "state": "completed",
                            "worker_checksum_instrumentation": "instrumented",
                            "runs": [
                                {
                                    "run_id": 0,
                                    "worker_group": "group",
                                    "worker_id": "host",
                                    "worker_binary_path": "/path with spaces/generic-worker",
                                    "worker_binary_version": "119.0.0",
                                    "worker_binary_invocation": ["/path with spaces/generic-worker", "run"],
                                    "worker_checksum_sha256": "a" * 64,
                                },
                            ],
                        },
                    ],
                },
            ],
        },
    )
    assert "Worker: group/host" in page
    assert "Binary: /path with spaces/generic-worker" in page
    assert "Version: 119.0.0" in page
    assert "Invocation:" in page and "generic-worker&#x27; run" in page
    assert "SHA-256: " + "a" * 64 in page


def test_attempt_history_and_binary_details_start_collapsed():
    task = {
        "task_id": "example",
        "state": "completed",
        "worker_checksum_instrumentation": "instrumented",
        "runs": [{"run_id": 0, "worker_checksum_sha256": "a" * 64}],
    }
    for live in (False, True):
        page = publish.render_report({"rows": [{"tasks": [task, {"task_id": "failed", "state": "failed"}]}]}, live=live)
        assert "<details><summary>2 attempts · 1 passed</summary>" in page
        assert '<details class="binary-details"><summary>Worker binary details</summary>' in page
        assert "<details open" not in page and " open>" not in page
        assert "/tasks/example" in page and "/tasks/failed" in page
        assert ('http-equiv="refresh"' in page) == live


def test_empty_attempt_history_does_not_show_disclosure():
    page = publish.render_report({"rows": [{"name": "untested", "tasks": []}]})
    assert "<details" not in page
    assert "<td>—</td>" in page
