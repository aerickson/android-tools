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
