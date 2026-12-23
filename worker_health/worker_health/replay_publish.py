"""Publish a static replay report snapshot with Quick."""

import argparse
import getpass
import html
import json
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote


def render_report(report, live=False):
    def escape(value):
        return html.escape(str(value if value is not None else "—"))

    def pool_link(pool):
        if not isinstance(pool, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,38}/[a-z](?:[-a-z0-9]{0,36}[a-z0-9])?",
            pool,
        ):
            return escape(pool)
        provisioner, worker_type = pool.split("/")
        url = (
            "https://firefox-ci-tc.services.mozilla.com/provisioners/"
            f"{quote(provisioner, safe='')}/worker-types/{quote(worker_type, safe='')}"
            "?sortBy=Last%20Active&sortDirection=desc"
        )
        return f'<a href="{escape(url)}">{escape(pool)}</a>'

    def task_link(task_id, label):
        if not task_id:
            return "—"
        url = "https://firefox-ci-tc.services.mozilla.com/tasks/" + quote(str(task_id), safe="")
        return f'<a href="{escape(url)}">{escape(label)}</a>'

    def run_details(task):
        if task.get("worker_checksum_instrumentation") != "instrumented" and not any(
            run.get("worker_checksum_sha256", "unknown") != "unknown" for run in task.get("runs", [])
        ):
            return ""
        details = []
        for run in task.get("runs", []):
            invocation = run.get("worker_binary_invocation", "unknown")
            if isinstance(invocation, list) and all(isinstance(arg, str) for arg in invocation):
                invocation = shlex.join(invocation)
            details.append(
                "<li>"
                + "; ".join(
                    f"{label}: {escape(value)}"
                    for label, value in (
                        ("Run", run.get("run_id", "unknown")),
                        ("Worker", f"{run.get('worker_group', 'unknown')}/{run.get('worker_id', 'unknown')}"),
                        ("Binary", run.get("worker_binary_path", "unknown")),
                        ("Version", run.get("worker_binary_version", "unknown")),
                        ("Invocation", invocation),
                        ("SHA-256", run.get("worker_checksum_sha256", "unknown")),
                    )
                )
                + "</li>",
            )
        if not details:
            return ""
        return (
            '<details class="binary-details"><summary>Worker binary details</summary><ul>'
            + "".join(details)
            + "</ul></details>"
        )

    rows = []
    for row in report.get("rows", []):
        tasks = row.get("tasks") or []
        if tasks:
            passed = sum(task.get("state") == "completed" for task in tasks)
            history = "".join(
                "<li>"
                + f"{task_link(task.get('task_id'), f'Attempt {i}')}: {escape(task.get('state'))}; "
                + f"source {task_link(task.get('source_task_id'), task.get('source_task_id') or 'unknown')}"
                + run_details(task)
                + "</li>"
                for i, task in enumerate(tasks, 1)
            )
            warning = "<strong>Different source tasks</strong>" if row.get("different_source_tasks") else ""
            links = (
                f"<details><summary>{len(tasks)} {'attempt' if len(tasks) == 1 else 'attempts'} · {passed} passed</summary>"
                f'{warning}<ol class="attempt-history">{history}</ol></details>'
            )
        else:
            links = "—"
        rows.append(
            "<tr>"
            + "".join(
                f"<td>{escape(row.get(key))}</td>" for key in ("name", "coverage", "successes", "attempts", "status")
            )
            + f"<td>{task_link(row.get('source_task_id'), 'current source')}</td><td>{links}</td></tr>",
        )
    refresh = '<meta http-equiv="refresh" content="30">' if live else ""
    notice = (
        "This local report refreshes automatically."
        if live
        else "This page is a published snapshot and does not update automatically."
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{refresh}<title>Replay pool results</title><style>
body{{font:16px system-ui,sans-serif;margin:2rem auto;padding:0 1rem;max-width:100rem;color:#17202a}}
table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;padding:.55rem;border-bottom:1px solid #ddd}}
th{{background:#f1f5f8}} tr:nth-child(even){{background:#f8fafc}} .table{{overflow-x:auto}}
summary{{cursor:pointer}} .attempt-history, .binary-details ul{{list-style:none;margin:.5rem 0;padding-left:1rem}}
.attempt-history > li{{margin:.5rem 0}} .binary-details{{margin:.3rem 0}} .binary-details li{{overflow-wrap:anywhere}}
/* Quick injects the navigation badge on the hosted site. */
#__quick_nav{{top:auto !important;right:.5rem !important;bottom:.5rem !important;left:auto !important;font-size:0 !important}}
#__quick_nav::after{{content:"Quick";font:600 .75rem/1 ui-monospace,SFMono-Regular,Consolas,monospace}}
</style></head><body><h1>Replay pool results</h1>
<p><strong>Source:</strong> {pool_link(report.get("source_pool"))}<br>
<strong>Destination:</strong> {pool_link(report.get("destination_pool"))}<br>
<strong>Session started:</strong> {escape(report.get("started_at"))}<br>
<strong>Last successful check:</strong> {escape(report.get("sampled_at"))}<br>
<strong>Report generated:</strong> {escape(report.get("reported_at"))}</p>
<p><strong>Coverage:</strong> {escape(report.get("passed"))}/{escape(report.get("eligible"))} eligible workloads;
{escape(report.get("excluded"))} excluded. {escape(report.get("coverage_definition"))}</p>
<p>{notice}</p>
<div class="table"><table><thead><tr><th>Workload</th><th>Coverage</th><th>Pass</th><th>Attempts</th><th>Status</th><th>Current source</th><th>Attempt history</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div></body></html>"""


def main(argv=None):
    parser = argparse.ArgumentParser(prog="replay-tc-pool publish", description=__doc__)
    parser.add_argument("session", type=Path, help="Session directory or report.json")
    parser.add_argument("--site", help="Quick site name (default: USER-replay-tc-pool-results)")
    args = parser.parse_args(argv)
    path = args.session.expanduser()
    if path.is_dir():
        path = path / "report.json"
    name = args.site or f"{re.sub(r'[^a-z0-9-]+', '-', getpass.getuser().lower()).strip('-')}-replay-tc-pool-results"
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(report, dict) or not isinstance(report.get("rows"), list):
            raise TypeError("Report must contain a workload rows list")
        with tempfile.TemporaryDirectory(prefix="replay-report-") as directory:
            page = render_report(report)
            for filename in ("index.html", "report.html"):
                (Path(directory) / filename).write_text(page, encoding="utf-8")
            print(f"Publishing snapshot from {path} to Quick site {name}", flush=True)
            result = subprocess.run(["quick", "deploy", directory, name], check=False)
            if result.returncode:
                return result.returncode
            return subprocess.run(["quick", "url", name], check=False).returncode
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"Cannot publish replay report: {exc}", file=sys.stderr)
        return 1
