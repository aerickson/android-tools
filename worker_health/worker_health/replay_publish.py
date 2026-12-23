"""Publish a static replay report snapshot with Quick."""

import argparse
import getpass
import hashlib
import html
import json
import re
import shlex
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import quote


# Local file URLs cannot always be fetched by browsers. In that case, reload
# the page with per-tab state saved first; HTTP-served reports update in place.
LIVE_REFRESH_SCRIPT = r"""<script>
(() => {
    const storageKey = "replay-report-state:" + location.pathname;
    let refreshing = false;
    function captureState() {
        return {
            open: Array.from(document.querySelectorAll("details[id][open]"), el => el.id),
            x: window.scrollX, y: window.scrollY,
            tables: Array.from(document.querySelectorAll(".table, .attempt-table"), el => el.scrollLeft)
        };
    }
    function restoreState(state) {
        if (!state) return;
        for (const id of state.open || []) {
            const el = document.getElementById(id);
            if (el && el.tagName === "DETAILS") el.open = true;
        }
        requestAnimationFrame(() => {
            document.querySelectorAll(".table, .attempt-table").forEach((el, i) => {
                el.scrollLeft = (state.tables || [])[i] || 0;
            });
            window.scrollTo(state.x || 0, state.y || 0);
        });
    }
    function status(message) {
        const el = document.getElementById("refresh-status");
        if (el) el.textContent = message;
    }
    function enableButton() {
        const button = document.getElementById("refresh-button");
        if (button) button.hidden = false;
    }
    try {
        const saved = sessionStorage.getItem(storageKey);
        if (saved) {
            sessionStorage.removeItem(storageKey);
            restoreState(JSON.parse(saved));
        }
    } catch (_) { /* The report remains usable if browser storage is unavailable. */ }
    enableButton();
    async function refresh() {
        if (refreshing) return;
        refreshing = true;
        status("Refreshing…");
        try {
            const response = await fetch(location.href, {cache: "no-store"});
            if (!response.ok) throw new Error("Report unavailable");
            const parsed = new DOMParser().parseFromString(await response.text(), "text/html");
            const updated = parsed.getElementById("report-content");
            const current = document.getElementById("report-content");
            if (!updated || !current) throw new Error("Invalid report");
            const state = captureState();
            current.replaceWith(updated);
            restoreState(state);
            enableButton();
            status("Refreshed " + new Date().toLocaleTimeString());
        } catch (_) {
            if (location.protocol === "file:") {
                try {
                    sessionStorage.setItem(storageKey, JSON.stringify(captureState()));
                    location.reload();
                    return;
                } catch (_) {
                    status("Automatic refresh unavailable; refresh this page manually.");
                }
            } else {
                status("Refresh failed; will retry. You can also refresh this page manually.");
            }
        } finally {
            refreshing = false;
        }
    }
    document.addEventListener("click", event => {
        if (event.target && event.target.id === "refresh-button") refresh();
    });
    setInterval(refresh, 30000);
})();
</script>"""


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

    def identifier(*parts):
        value = json.dumps(parts, ensure_ascii=True)
        return hashlib.sha256(value.encode()).hexdigest()

    def run_details(task, detail_id):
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
                + "<br>".join(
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
            f'<details class="binary-details" id="{detail_id}"><summary>Worker binary details</summary><ul>'
            + "".join(details)
            + "</ul></details>"
        )

    task_states = Counter(
        task.get("state") or "unknown" for row in report.get("rows", []) for task in row.get("tasks", []) or []
    )
    counts = [
        (sum(task_states.values()), "recorded"),
        (task_states["completed"], "succeeded"),
        (task_states["failed"], "failed"),
        (task_states["running"], "running"),
        (task_states["pending"] + task_states["unscheduled"], "queued/waiting"),
    ]
    counts.extend(
        (task_states[state], label if task_states[state] == 1 or state != "exception" else "exceptions")
        for state, label in (("exception", "exception"), ("rejected", "rejected"), ("reserved", "submission uncertain"))
        if task_states[state]
    )
    known_states = {"completed", "failed", "running", "pending", "unscheduled", "exception", "rejected", "reserved"}
    other = sum(count for state, count in task_states.items() if state not in known_states)
    if other:
        counts.append((other, "other/unknown"))
    task_summary = " · ".join(f"{count} {label}" for count, label in counts)

    rows = []
    for index, row in enumerate(report.get("rows", [])):
        tasks = row.get("tasks") or []
        row_id = identifier("workload", row.get("key") or [row.get("name"), row.get("source_task_id"), index])
        rows.append(
            '<tr class="workload-row">'
            + "".join(
                f"<td>{escape(row.get(key))}</td>" for key in ("name", "coverage", "successes", "attempts", "status")
            )
            + f"<td>{task_link(row.get('source_task_id'), 'current source')}</td></tr>",
        )
        if not tasks:
            continue
        passed = sum(task.get("state") == "completed" for task in tasks)
        history = []
        for i, task in reversed(list(enumerate(tasks, 1))):
            runs = task.get("runs") or []
            workers = list(
                dict.fromkeys(
                    f"{run.get('worker_group', 'unknown')}/{run.get('worker_id', 'unknown')}" for run in runs
                ),
            )
            worker = ", ".join(workers) if workers else "unknown"
            detail_id = identifier("binary", row_id, task.get("task_id") or i)
            binary = run_details(task, detail_id) or "—"
            history.append(
                "<tr>"
                f"<td>{task_link(task.get('task_id'), f'Attempt {i}')}</td>"
                f"<td>{escape(task.get('state'))}</td>"
                f"<td>{task_link(task.get('source_task_id'), task.get('source_task_id') or 'unknown')}</td>"
                f"<td>{escape(worker)}</td><td>{binary}</td></tr>",
            )
        warning = "<p><strong>Different source tasks</strong></p>" if row.get("different_source_tasks") else ""
        rows.append(
            f'<tr class="history-row"><td colspan="6"><details id="{row_id}">'
            f"<summary>{len(tasks)} {'attempt' if len(tasks) == 1 else 'attempts'} · {passed} passed</summary>"
            f'{warning}<div class="attempt-table"><table><thead><tr><th>Attempt</th><th>Result</th>'
            "<th>Source</th><th>Worker</th><th>Details</th></tr></thead>"
            f"<tbody>{''.join(history)}</tbody></table></div></details></td></tr>",
        )
    notice = (
        'Live report. <span id="refresh-status" role="status">Automatic refresh every 30 seconds.</span> '
        '<button id="refresh-button" type="button" hidden>Refresh now</button>'
        "<noscript>JavaScript is disabled; refresh this page manually for updates.</noscript>"
        if live
        else "This page is a published snapshot and does not update automatically."
    )
    script = LIVE_REFRESH_SCRIPT if live else ""
    attempt_target = report.get("attempts_per_type")
    retry_limited = sum(row.get("status") == "retry limit reached" for row in report.get("rows", []))
    target_note = (
        f"<p><strong>Attempt target:</strong> {escape(attempt_target)} per workload, plus one after failure. "
        f"<strong>Retry-limited workloads:</strong> {retry_limited}</p>"
        if attempt_target is not None
        else ""
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Replay pool results</title><style>
body{{font:16px system-ui,sans-serif;margin:2rem auto;padding:0 1rem;max-width:100rem;color:#17202a}}
table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;padding:.55rem;border-bottom:1px solid #ddd}}
th{{background:#f1f5f8}} .table, .attempt-table{{overflow-x:auto}}
.workload-row td{{vertical-align:top;border-bottom:0}} .history-row > td{{padding:.15rem .55rem .65rem}}
.history-row:nth-of-type(4n+3), .history-row:nth-of-type(4n+4),
.workload-row:nth-of-type(4n+3), .workload-row:nth-of-type(4n+4){{background:#f8fafc}}
summary{{cursor:pointer}} .attempt-table{{margin:.6rem 0 0 1rem}}
.attempt-table table{{font-size:.94rem}} .attempt-table th, .attempt-table td{{vertical-align:top}}
.binary-details ul{{list-style:none;margin:.5rem 0;padding-left:1rem}} .binary-details li{{overflow-wrap:anywhere}}
#refresh-button{{margin-left:.5rem}}
/* Quick injects the navigation badge on the hosted site. */
#__quick_nav{{top:auto !important;right:.5rem !important;bottom:.5rem !important;left:auto !important;font-size:0 !important}}
#__quick_nav::after{{content:"Quick";font:600 .75rem/1 ui-monospace,SFMono-Regular,Consolas,monospace}}
</style></head><body><main id="report-content"><h1>Replay pool results</h1>
<p><strong>Source:</strong> {pool_link(report.get("source_pool"))}<br>
<strong>Destination:</strong> {pool_link(report.get("destination_pool"))}<br>
<strong>Session started:</strong> {escape(report.get("started_at"))}<br>
<strong>Last successful check:</strong> {escape(report.get("sampled_at"))}<br>
<strong>Report generated:</strong> {escape(report.get("reported_at"))}</p>
<p><strong>Coverage:</strong> {escape(report.get("passed"))}/{escape(report.get("eligible"))} eligible workloads;
{escape(report.get("excluded"))} excluded. {escape(report.get("coverage_definition"))}</p>
<p><strong>Replay tasks:</strong> {task_summary}</p>
{target_note}<p>{notice}</p>
<div class="table"><table><thead><tr><th>Workload</th><th>Coverage</th><th>Pass</th><th>Attempts</th><th>Status</th><th>Current source</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div></main>{script}</body></html>"""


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
