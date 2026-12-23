"""Continuously replay a fair mix of level-1 jobs into available pool capacity."""

import argparse
import curses
import logging
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

import taskcluster
from replay_tc_task import positive_int, queue_argument, queue_client, task_id_argument
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table
from rich.text import Text
from worker_health.replay_controller import (
    ControllerState,
    ReplayController,
    SchedulingStopped,
    state_path,
)
from worker_health.replay_dashboard import Dashboard, LogBuffer, run_dashboard
from worker_health.replay_preferences import apply_preferences
from worker_health.replay_report import ReplayReport
from worker_health.replay_session_picker import pick_session
from worker_health.replay_sessions import create_session, list_sessions, load_session, write_json
from worker_health.replay_targets import TargetedReplayController, configure_targets

logger = logging.getLogger(__name__)


def parse_args(argv=None, public=False):
    parser = argparse.ArgumentParser(
        usage=(
            "replay-tc-pool {run,view,resume,publish} [arguments] [options]"
            if public
            else "%(prog)s [--from POOL --to POOL | --session PATH] [options]"
        ),
        description="""Monitor replay of completed level-1 Taskcluster workloads.

With no arguments in a terminal, open the session picker.
Use run to start a new session; use view or resume with a session path.
New and resumed sessions start with submissions paused. Press S in the dashboard
or pass --submit-on-start to enable submissions.""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples (arguments to %(prog)s):
  replay-tc-pool run --from SRC --to DST
      Start fresh coverage for a pool pair.
  replay-tc-pool view PATH
      View a saved report offline.
  replay-tc-pool resume PATH --dry-run --once
      Validate one monitoring cycle for a saved session without submitting.

Active monitoring reads ~/.tc_token, including with --dry-run. Saved-session
viewing works offline. See "Replay client scopes" in README.md for scope details.
""",
    )

    sessions = parser.add_argument_group("Sessions and pools")
    sessions.add_argument(
        "--from",
        dest="from_pool",
        type=queue_argument,
        metavar="POOL",
        help="Source pool as PROVISIONER/WORKER_TYPE or a Firefox CI worker pool URL",
    )
    sessions.add_argument(
        "--to",
        dest="queue",
        type=queue_argument,
        metavar="POOL",
        help="Destination pool as PROVISIONER/WORKER_TYPE or a Firefox CI worker pool URL",
    )
    sessions.add_argument(
        "--session",
        metavar="PATH",
        help=argparse.SUPPRESS if public else "Open a session directory or its report.json",
    )
    sessions.add_argument(
        "--resume",
        action="store_true",
        help=argparse.SUPPRESS if public else "Resume monitoring the selected or latest matching session",
    )
    sessions.add_argument(
        "--new-session",
        action="store_true",
        help=argparse.SUPPRESS if public else "Start fresh session coverage for the specified pools",
    )
    sessions.add_argument(
        "--submit-on-start",
        action="store_true",
        help="Enable submissions immediately in a new or resumed session",
    )

    targets = parser.add_argument_group(
        "Fixed-task replay",
        description="Use --task-id or --task-id-file with --from, --to, and --attempts-per-target.",
    )
    targets.add_argument(
        "--task-id",
        action="append",
        type=task_id_argument,
        default=[],
        help="Fixed source task (repeatable)",
    )
    targets.add_argument(
        "--task-id-file",
        type=Path,
        metavar="PATH",
        help="UTF-8 file with one source task ID per line",
    )
    targets.add_argument(
        "--attempts-per-target",
        metavar="COUNT",
        type=positive_int,
        help="Total submissions per source task, including the first",
    )
    targets.add_argument(
        "--stop-after-success",
        action="store_true",
        default=None,
        help="Smoke mode: stop each target after its first success, within its attempt cap",
    )

    coverage = parser.add_argument_group("Workload coverage")
    coverage.add_argument(
        "--stop-on-full-coverage",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Pause after the attempt sweep when covered (default: project preference or on)",
    )
    coverage.add_argument(
        "--exit-on-full-coverage",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Exit after the attempt sweep when covered (default: project preference or off)",
    )
    coverage.add_argument(
        "--attempts-per-type",
        "--successes-per-type",
        dest="attempts_per_type",
        metavar="COUNT",
        type=positive_int,
        default=None,
        help="Attempts per workload plus one after failure (default: saved target or 2; --successes-per-type is a legacy alias)",
    )

    scheduling = parser.add_argument_group("Scheduling")
    scheduling.add_argument(
        "--worker-active-minutes",
        metavar="MINUTES",
        type=positive_int,
        default=90,
        help="Count non-quarantined workers active within this window (default: %(default)s)",
    )
    scheduling.add_argument(
        "--tasks-per-worker",
        metavar="COUNT",
        type=positive_int,
        default=1,
        help="Maximum outstanding tasks per active worker (default: %(default)s)",
    )
    scheduling.add_argument(
        "--poll-interval",
        metavar="SECONDS",
        type=positive_int,
        default=30,
        help="Seconds between scheduling cycles (default: %(default)s)",
    )
    scheduling.add_argument(
        "--submit-interval",
        metavar="SECONDS",
        type=positive_int,
        default=30,
        help="Minimum seconds between submissions (default: %(default)s)",
    )
    scheduling.add_argument(
        "--source-refresh-minutes",
        metavar="MINUTES",
        type=positive_int,
        default=10,
        help="Minutes between source history refreshes (default: %(default)s)",
    )
    scheduling.add_argument(
        "--failure-backoff",
        metavar="SECONDS",
        type=positive_int,
        default=300,
        help="Initial retry delay in seconds (default: %(default)s), doubling up to one hour",
    )
    scheduling.add_argument(
        "--dry-run",
        action="store_true",
        help="Check permissions and inputs without submitting tasks",
    )
    scheduling.add_argument(
        "--record-worker-checksum",
        action="store_true",
        default=None,
        help="Record the observed Linux Generic Worker binary checksum in new submissions",
    )
    scheduling.add_argument("--once", action="store_true", help="Run one scheduling cycle and exit")

    output = parser.add_argument_group("Output")
    output.add_argument(
        "--output",
        choices=("table", "log"),
        default="table",
        help="Display a table dashboard or plain log output (default: %(default)s)",
    )
    output.add_argument(
        "--report",
        metavar="PATH",
        help="Additional JSON report copy (default report stays in the session directory)",
    )

    args = parser.parse_args(argv)
    supplied = argv if argv is not None else sys.argv[1:]
    if any(option == "--successes-per-type" or option.startswith("--successes-per-type=") for option in supplied):
        logger.warning("--successes-per-type is now a legacy alias for --attempts-per-type; the value counts attempts")
    args.coverage_overrides = {
        name for name in ("stop_on_full_coverage", "exit_on_full_coverage") if getattr(args, name) is not None
    }
    if args.stop_on_full_coverage is None:
        args.stop_on_full_coverage = True
    if args.exit_on_full_coverage is None:
        args.exit_on_full_coverage = False
    try:
        if args.task_id_file:
            args.task_id.extend(
                task_id_argument(line.strip()) for line in args.task_id_file.read_text().splitlines() if line.strip()
            )
    except (OSError, ValueError, argparse.ArgumentTypeError) as exc:
        parser.error(str(exc))
    args.task_ids = list(dict.fromkeys(args.task_id))
    if args.task_id_file and not args.task_ids:
        parser.error("Task ID file must select at least one source task")
    if args.task_ids and (not args.from_pool or args.session):
        parser.error("Task selection requires --from and --to; resume fixed targets using --session")
    if args.task_ids and args.attempts_per_target is None:
        parser.error("Task selection requires --attempts-per-target (total submissions, including the first)")
    if not args.task_ids and (args.attempts_per_target is not None or args.stop_after_success is not None):
        parser.error("--attempts-per-target and --stop-after-success require task selection")
    if args.task_ids and args.resume:
        parser.error("Resume fixed targets using --session PATH --resume")
    if args.task_ids and (
        args.attempts_per_type is not None or args.exit_on_full_coverage or not args.stop_on_full_coverage
    ):
        parser.error("Targeted sessions use their attempt cap and --stop-after-success instead of coverage controls")
    if bool(args.from_pool) != bool(args.queue):
        parser.error("--from and --to must be supplied together")
    if args.from_pool and args.from_pool == args.queue:
        parser.error("Source and destination pools must differ")
    if args.session and (args.from_pool or args.new_session):
        parser.error("--session cannot be combined with pool arguments or --new-session")
    if args.new_session and args.resume:
        parser.error("--new-session and --resume select different actions")
    if not (args.from_pool or args.session) and (args.new_session or args.resume or args.submit_on_start):
        parser.error("Specify both pools or --session for this action")
    if args.failure_backoff > 3600:
        parser.error("--failure-backoff must be at most 3600 seconds")
    return args


def select_session(args, interactive):
    if not args.session and not args.from_pool:
        if not interactive:
            raise ValueError("Specify --session PATH or both --from and --to; the picker requires a terminal")
        choice = pick_session()
        if choice is None:
            return None
        args.session = choice.path
        args.from_pool, args.queue = choice.source, choice.destination
        args.resume = choice.action == "resume"
        args.new_session = choice.action == "new"
    if args.session:
        session = load_session(args.session)
        existing = True
    else:
        matching = [
            session
            for session in list_sessions()
            if session.source == args.from_pool
            and session.destination == args.queue
            and not session.configuration().get("targets")
        ]
        existing = bool(matching) and not args.new_session and not args.task_ids
        if existing:
            session = matching[0]
        else:
            if args.resume:
                raise ValueError("No matching session to resume; use --new-session to start one")
            session = create_session(args.from_pool, args.queue)
    config = session.configuration()
    saved_checksum = config.get("record_worker_checksum", False)
    if existing and args.record_worker_checksum and not saved_checksum:
        if not args.resume:
            raise ValueError("Resume the session to enable checksum recording")
        args.persist_worker_checksum = True
        saved_checksum = True
    if not existing:
        saved_checksum = bool(args.record_worker_checksum)
        write_json(session.path / "session.json", {**config, "record_worker_checksum": saved_checksum})
    args.record_worker_checksum = saved_checksum
    configure_targets(args, session, existing)
    if args.task_ids and args.attempts_per_type is not None:
        raise ValueError("Targeted sessions use --attempts-per-target instead of --attempts-per-type")
    if not args.task_ids:
        apply_preferences(args)
    if args.attempts_per_type is None:
        args.attempts_per_type = session.report().get("attempts_per_type", 2)
    args.view_only = existing and not args.resume
    if args.view_only and args.submit_on_start:
        raise ValueError("Viewing does not submit tasks; add --resume or select --new-session")
    args.from_pool, args.queue = session.source, session.destination
    args.session_info = session
    args.session = str(session.path)
    args.submissions_enabled = args.submit_on_start
    args.session_warning = " | ".join(session.warnings())
    return session


def view_session(args, console, interactive):
    snapshot = args.session_info.report()
    if args.report and args.session_info.report_path.resolve() != Path(args.report).expanduser().resolve():
        write_json(Path(args.report).expanduser(), snapshot)
    if interactive and args.output == "table" and not args.once:
        Dashboard(args, LogBuffer(), lambda: snapshot, threading.Event(), threading.Event()).run()
        return bool(getattr(args, "resume_requested", False))
    console.print(Text(f"Saved snapshot — last sampled: {snapshot.get('sampled_at') or 'never'}", style="bold"))
    table = Table("Workload", "Coverage", "Pass", "Try", "Status")
    for row in snapshot.get("rows", []):
        table.add_row(*(str(row.get(key, "-")) for key in ("name", "coverage", "successes", "attempts", "status")))
    console.print(table)
    return False


def run_controller(args, console, stop=None, publish=None):
    stop = stop or threading.Event()
    wake = getattr(args, "replay_wake", None)
    report = None
    data = {"full_coverage": False}
    reason = "manual_stop"
    result = 0
    try:
        session = getattr(args, "session_info", None)
        if session and session.report().get("sampled_at") and not session.state_path.exists():
            raise ValueError("Session database is missing; view the saved report or start a new session")
        database_path = session.state_path if session else state_path(args.queue)
        with ControllerState(database_path, lock_path=str(state_path(args.queue)) + ".lock") as state:
            if session and getattr(args, "persist_worker_checksum", False):
                config = session.configuration()
                write_json(session.path / "session.json", {**config, "record_worker_checksum": True})
            report = ReplayReport(args)
            args.replay_report = report
            data = dict(report.latest)
            logger.info("Coverage report: %s", report.path)
            queue = queue_client(authenticated=True)
            controller_type = TargetedReplayController if getattr(args, "task_ids", []) else ReplayController
            controller = controller_type(
                queue,
                taskcluster.WorkerManager(queue.options),
                taskcluster.Auth(queue.options),
                state,
                args,
                stop_requested=stop.is_set,
            )
            if publish:
                original_progress = controller.progress

                def progress(message):
                    original_progress(message)
                    publish({**controller.snapshot(), "busy": True})

                controller.progress = progress
            try:
                while not stop.is_set():
                    if wake:
                        wake.clear()
                    failed = False
                    if publish:
                        publish({**controller.snapshot(), "busy": True})
                    try:
                        controller.tick()
                    except SchedulingStopped:
                        break
                    except (taskcluster.exceptions.TaskclusterFailure, ValueError, KeyError) as exc:
                        controller.coverage_confirmed = False
                        controller.exit_ready = controller.paused = False
                        controller.message = f"Cycle paused: {exc}"
                        logger.warning("%s", controller.message)
                        failed = True
                    finally:
                        controller.refresh_view()
                    data = controller.report()
                    if not failed:
                        data["sampled_at"] = datetime.now(timezone.utc).isoformat()
                        controller.sampled_at = data["sampled_at"]
                    report.write(data)
                    if session:
                        args.session_warning = " | ".join(session.warnings())
                    if publish:
                        publish({**controller.snapshot(), "busy": False})
                    elif args.output == "table":
                        console.print(controller.render())
                    summary = (
                        controller.workers,
                        controller.outstanding,
                        controller.limit,
                        data["passed"],
                        data["eligible"],
                        data["excluded"],
                        controller.message,
                    )
                    logger.info(
                        "Workers=%s outstanding=%s/%s | Coverage=%s/%s (%s excluded) | %s",
                        controller.workers,
                        controller.outstanding,
                        controller.limit,
                        data["passed"],
                        data["eligible"],
                        data["excluded"],
                        controller.message,
                        extra={"replay_summary": summary},
                    )
                    if not failed and controller.exit_ready:
                        reason = "targeted_batch_finished" if getattr(args, "task_ids", []) else "full_coverage"
                        break
                    if args.once:
                        reason = "cycle_failed" if failed else "once"
                        result = int(failed)
                        break
                    (wake or stop).wait(args.poll_interval)
            finally:
                controller.refresh_view()
                final_data = controller.report()
                if data.get("sampled_at"):
                    final_data["sampled_at"] = data["sampled_at"]
                data = final_data
    except KeyboardInterrupt:
        logger.info("Stopped scheduling; submitted tasks keep running. Restart to resume tracking.")
    except (OSError, sqlite3.Error, ValueError, taskcluster.exceptions.TaskclusterFailure) as exc:
        reason = "error"
        data["error"] = str(exc)
        logger.error("Controller stopped: %s", exc)
        result = 1
    finally:
        if report:
            try:
                report.write(data, exit_reason=reason)
                logger.info("Coverage report: %s (%s)", report.path, reason)
                args.replay_exit_summary = (
                    "Targeted replay batch finished. "
                    if reason == "targeted_batch_finished"
                    else f"★ Full coverage: {data['passed']}/{data['eligible']} eligible types. "
                    if reason == "full_coverage"
                    else "Stopped scheduling; submitted tasks keep running. "
                ) + f"Report: {report.path}"
            except OSError as exc:
                logger.error("Could not write coverage report %s: %s", report.path, exc)
                result = 1
    return result


def main(argv=None):
    args = parse_args(argv)
    console = Console(stderr=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(message)s",
        handlers=[RichHandler(console=console, show_time=False, show_path=False)],
    )
    interactive = console.is_terminal and sys.stdin.isatty()
    try:
        session = select_session(args, interactive)
        if session is None:
            return 0
        action = "Viewing" if args.view_only else "Resuming" if args.resume else "Monitoring new"
        console.print(Text(f"{action} session started {session.started_at}"))
        for warning in session.warnings():
            console.print(Text("⚠ " + warning, style="bold yellow"))
        if args.view_only:
            if not view_session(args, console, interactive):
                console.print(
                    Text(f"Report: {session.report_path}\nResume monitoring: {session.resume_command()}"),
                    soft_wrap=True,
                )
                return 0
            args.view_only = False
            args.submissions_enabled = False
        if args.output != "table" or args.once or not interactive:
            result = run_controller(args, console)
            console.print(
                Text(
                    f"Report: {session.report_path}\nResume monitoring: {session.resume_command()}\n"
                    "Add --submit-on-start to enable submissions immediately; use run for fresh coverage.",
                ),
                soft_wrap=True,
            )
            return result
    except (OSError, ValueError, KeyError, TypeError, curses.error) as exc:
        logger.error("Cannot open session: %s", exc)
        return 1
    except (KeyboardInterrupt, EOFError):
        return 0
    logs = LogBuffer()
    root = logging.getLogger()
    previous_handlers = root.handlers[:]
    previous_level = root.level
    root.handlers = [logs]
    root.setLevel(logging.INFO)
    try:
        result = run_dashboard(args, logs, lambda stop, publish: run_controller(args, console, stop, publish))
    finally:
        root.handlers = previous_handlers
        root.setLevel(previous_level)
    if result:
        for _, _, line in logs.snapshot()[-5:]:
            console.print(Text(line))
    else:
        logger.info("%s", getattr(args, "replay_exit_summary", "Stopped scheduling; submitted tasks keep running."))
    console.print(
        Text(
            f"Resume monitoring: {session.resume_command()}\nAdd --submit-on-start to enable submissions immediately.",
        ),
        soft_wrap=True,
    )
    return result
