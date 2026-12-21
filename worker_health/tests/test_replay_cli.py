import pytest

from worker_health import replay_cli


def test_actions_dispatch(mocker):
    monitor = mocker.patch.object(replay_cli.replay_pool, "main", return_value=0)
    publish = mocker.patch.object(replay_cli.replay_publish, "main", return_value=0)
    assert replay_cli.main([]) == 0
    monitor.assert_called_with([])
    assert replay_cli.main(["run", "--from", "src/pool", "--to", "dst/pool", "--dry-run"]) == 0
    monitor.assert_called_with(["--from", "src/pool", "--to", "dst/pool", "--new-session", "--dry-run"])
    assert replay_cli.main(["view", "/tmp/a b"]) == 0
    monitor.assert_called_with(["--session", "/tmp/a b"])
    assert replay_cli.main(["resume", "/tmp/a b", "--once"]) == 0
    monitor.assert_called_with(["--session", "/tmp/a b", "--resume", "--once"])
    assert replay_cli.main(["publish", "/tmp/a b", "--site", "my-site"]) == 0
    publish.assert_called_with(["/tmp/a b", "--site", "my-site"])


@pytest.mark.parametrize("argv", [["--from", "s", "--to", "d"], ["run", "--from", "s", "--to", "d", "--resume"]])
def test_reject_legacy_or_conflicting_selectors(argv):
    with pytest.raises(SystemExit):
        replay_cli.main(argv)


def test_help_describes_actions(capsys):
    with pytest.raises(SystemExit) as exc:
        replay_cli.main(["--help"])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert all(action in output for action in ("run", "view", "resume", "publish"))
    assert "ACTION --help" in output
