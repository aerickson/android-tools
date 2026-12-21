"""Command-line entry point for replay sessions."""

import argparse
import sys

from worker_health import replay_pool, replay_publish


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="replay-tc-pool",
        description="Monitor and publish pool replay sessions. With no arguments, open the session picker.",
        epilog="Examples: replay-tc-pool run --from SRC --to DST; replay-tc-pool resume PATH. "
        "Use ACTION --help for options.",
    )
    sub = parser.add_subparsers(dest="action")
    run = sub.add_parser("run", help="Start a new replay session", add_help=False)
    run.add_argument("--from", dest="source", required=True)
    run.add_argument("--to", dest="destination", required=True)
    for action in ("view", "resume"):
        command = sub.add_parser(action, help=f"{action.capitalize()} a saved session", add_help=False)
        command.add_argument("session")
    sub.add_parser("publish", help="Publish a saved report with Quick", add_help=False)
    if argv and argv[0] == "publish":
        return replay_publish.main(argv[1:])
    if argv and argv[-1] in ("-h", "--help") and argv[0] in ("run", "view", "resume"):
        return replay_pool.parse_args(["--help"], public=True)
    args, remaining = parser.parse_known_args(argv)
    forbidden = {"--session", "--resume", "--new-session", "--from", "--to"}
    if any(option.split("=", 1)[0] in forbidden for option in remaining):
        parser.error("Select pools or a session using the action's arguments")
    if args.action == "run":
        forwarded = ["--from", args.source, "--to", args.destination, "--new-session", *remaining]
    elif args.action in ("view", "resume"):
        forwarded = ["--session", args.session, *(["--resume"] if args.action == "resume" else []), *remaining]
    else:
        if remaining:
            parser.error("Choose run, view, resume, or publish")
        forwarded = []
    return replay_pool.main(forwarded)


if __name__ == "__main__":
    raise SystemExit(main())
