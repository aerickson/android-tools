# worker health tools

Tools to ensure Taskcluster workers are not idle and performing well (success rate).

## Pool Classifier moved

Pool Classifier now lives in its own repository:

```text
git@github.com:mozilla-platform-ops/pool-classifier.git
```

Use that repository for Pool Classifier development, deployment, issues, and
operator documentation. Do not deploy Pool Classifier from this repository.

## TODO

- move code into https://github.com/mozilla-platform-ops/relops-infra

## setup

### Python and related

Pipenv and uv are both supported during a gradual migration to uv. Deployed
tools still use Pipenv, so retain `Pipfile` and `Pipfile.lock` and verify their
workflow when changing dependencies or packaging. uv uses `pyproject.toml` and
`uv.lock`; update both dependency declarations and both locks when dependencies
change. The locks are independent and may resolve different versions. uv normally
uses `.venv`, while Pipenv uses its configured virtual environment.
The project and uv lock target Python 3.10 and newer. Python 3.10 is past its
upstream security support; upgrade deployed runtimes when practical.

```
# one-time setup
# install pipenv
pipenv install

# for every use
pipenv shell
# run command
```

Alternatively, install [uv](https://docs.astral.sh/uv/) and run:

```bash
uv sync
uv run replay-tc-pool --help
uv run tc-task --help
uv run pytest
```

Common commands are also available as `tc-task`, `create-tc-task`,
`replay-tc-task`, `fitness-check`, `list-workers`, `missing-workers`,
`quarantine-tool`, `safe-runner`, `workers-idle`, and `wait-for-tc-idle`.
Run them with `uv run <command>` or `pipenv run <command>`; the original
Python scripts remain available as well. The examples below use both runners.

### Taskcluster credentials

Many of the tools make calls against Taskcluster. We use a token stored in ~/.tc_token.

```bash
{
    "clientId": "mozilla-auth0/ad|Mozilla-LDAP|aerickson/quarantine-workers",
    "accessToken": "REDACTED"
}
```

You can create a client token at https://firefox-ci-tc.services.mozilla.com/auth/clients.

For worker quarantine operations, the required scope is:

```bash
queue:quarantine-worker:*
```

### Replay client scopes

`replay_tc_task.py` reads `clientId` and `accessToken` from `~/.tc_token` when
submitting jobs. Configure the client at the
[Taskcluster clients page](https://firefox-ci-tc.services.mozilla.com/auth/clients).
For level-1 Talos/Browsertime replays into the `tc-v115` pool, use:

```text
queue:create-task:lowest:releng-hardware/gecko-t-linux-talos-2404-tc-v115
queue:create-task:project:none
queue:scheduler-id:-
secrets:get:project/perftest/gecko/level-1/*
generic-worker:cache:gecko-level-1-*
```

The first three scopes allow submission at lowest priority, in project `none`,
with scheduler `-`. Replace the destination pool in the first scope when
targeting another pool. Existing `queue:create-task:*` and
`queue:scheduler-id:*` grants already cover those three requirements.

The secret wildcard covers level-1 perftest secrets, including `perftest-login`.
The cache wildcard covers level-1 pip and uv caches, including versioned and
hashed names, without updating the client for each new cache name. Both cache
and secret permissions are needed for jobs that request them; granting secret
access alone does not authorize cache use. These scopes covered all payload
requirements in a sample of 62 level-1 jobs from the source Talos pool.

The
[`cli-tools` client](https://firefox-ci-tc.services.mozilla.com/auth/clients/mozilla-auth0%2Fad%7CMozilla-LDAP%7Caerickson%2Fcli-tools)
also has these workload permissions:

```text
secrets:get:project/releng/gecko/build/level-1/*
queue:get-artifact:project/gecko/*
```

The first covers level-1 build-related secrets, including
`conditioned-profiles`, which lives outside the perftest secret namespace. The
second covers private Gecko artifact namespaces requested by some workloads,
including `project/gecko/talos-pdfs/*`. Artifact namespaces are not inherently
SCM-level-specific; this grant covers matching Gecko artifacts across levels.
Replay's level-1 source checks still apply. The client has no level-3 secret or
cache grants.

Together with its existing `queue:create-task:*`, `queue:scheduler-id:*`,
`generic-worker:cache:gecko-level-1-*`, and
`secrets:get:project/perftest/gecko/level-1/*`, these grants cover submission,
level-1 caches, both known level-1 secret namespaces, and private Gecko
artifacts. New workloads may still request permissions in other namespaces.

Keep this client limited to level 1. Do not grant level-3 secret or cache scopes,
or broader wildcards that include level 3. Select a completed level-1 source
task, such as one from try. The tool preserves source scopes and resource
references. Replay rejects sources with non-level-1 SCM markers, resource scopes,
or cache names, and sources without an explicit level-1 marker. Wildcard source
scopes that cover level-3 perftest secrets or Gecko caches are also rejected.
There is no level-3 override or automatic downgrade.

Keep secret wildcard prefixes inside each `level-1/` subtree to retain the
level-1 boundary. Use the missing-scope details in the picker to identify
additional permissions requested by a chosen level-1 workload.

A public `--dry-run` can run without a token; an existing token is used when
available. A successful preview checks task state and explicit artifact inputs,
but does not verify that the client can delegate every source scope or submit
the clone. Task creation enforces those permissions and reports missing scopes
as `InsufficientScopes` (HTTP 403). Compare the preview's `tasks[].task.scopes`
with the client's configured scopes when diagnosing a failure. Interactive
picker submissions additionally check the client's effective scopes before
asking for confirmation. The picker fetches current client scopes before
displaying jobs, dims entries with missing permissions, and prevents selecting
those entries for submission. Missing scopes appear in the selected row's
details. Dry-run mode allows inspecting their previews.

## overview

### tc_task.py

Inspect one or more Taskcluster tasks, showing the latest run's state, worker,
timestamps, duration, and total run count. Optionally fetch the task log or
filter its lines with a regular expression.

```bash
# Inspect one or more tasks
uv run tc-task TASK_ID [TASK_ID ...]

# Fetch the latest run's log
uv run tc-task TASK_ID --logs

# Filter log lines (implies --logs)
uv run tc-task TASK_ID --grep 'ERROR|FAIL'

# Fetch a specific run's log (run IDs are zero-based)
uv run tc-task TASK_ID --run 0 --logs

# Print results as JSON
uv run tc-task TASK_ID --json

# Inspect a run using its Taskcluster URL
uv run tc-task \
  https://firefox-ci-tc.services.mozilla.com/tasks/TASK_ID/runs/0

# Fetch a private text log using ~/.tc_token
uv run tc-task TASK_ID --auth --artifact private/logs/example.log
```

Requests are anonymous by default. Add `--auth` to read `clientId` and
`accessToken` from `~/.tc_token` and sign artifact requests. The client needs
`queue:get-artifact:<artifact-path>` permission for private artifacts. Missing
or invalid credentials with `--auth` produce an error; anonymous use never reads
the token file.

Log fetching defaults to `public/logs/live_backing.log`. `--artifact PATH`
selects another text artifact and implies `--logs`. `--grep` filters either
artifact. `--run` selects the run for both the summary and log, overriding a run
ID in the URL; otherwise the URL's run or the latest run is used. Tasks with no
runs still show their task state, but cannot provide a log.

JSON output is always an array, including for one task or no successful lookups
(`[]`). Lookup failures are reported on stderr and omitted from the array; log
failures retain the summary with a `log_error` field. Other tasks continue after
a failure. Exit status is 0 on success, 1 for lookup, credential, or log failures,
and 2 for invalid arguments. Invalid regexes and negative run IDs are rejected
before making requests.

### create_tc_task.py

Submit test tasks to a Taskcluster worker queue. By default, each task sleeps
for 60 seconds and prints an increasing counter once per second in its live log.

For two tasks that each sleep for five minutes with the counter:

```bash
uv run create-tc-task \
  -q releng-hardware/gecko-t-linux-talos-2404-tc-v115 \
  -c 2 --command-timeout 310
```

The default loop runs for `--command-timeout` minus a 10-second buffer, so
`310` gives 300 seconds of sleep. `--bash-command` or `--script-file` replaces
that loop; for example, `--bash-command 'sleep 300' --command-timeout 330`
sleeps silently for five minutes with a 30-second timeout buffer.

Add `--wait` to monitor task status in the CLI; the per-second counter appears
in the task's live log. Use `uv run create-tc-task --help` for
all options.

With `--wait`, an interactive terminal shows a live table with task status and
worker names, followed by results and a summary. Task IDs link to Taskcluster
in terminals that support links. Redirected table output shows the final table
and summary.

The live table shows elapsed time as `HH:MM:SS`, refreshed while waiting even
when task status does not change. This measures time since monitoring began,
including time pending in the queue. The final table and log summary retain the
elapsed time; wait-mode JSON adds a top-level `elapsed_seconds` value.
In a terminal, the live table footer offers Q or Escape to stop watching without
cancelling tasks. Ctrl+C also exits monitoring. Single-key input is enabled only
for the interactive table, and terminal settings are restored when it closes.

Use `--wait --output log` for status updates in logs, or
`--wait --output json` for a JSON object containing a `tasks` list with each
task's ID, state, result, worker ID, and URL. JSON results go to stdout;
submission progress and diagnostics go to stderr. Wait mode exits nonzero if
any submission fails or any task finishes as failed or exception.

### replay-tc-pool

Continuously replay a mix of completed level-1 workloads into another pool:

Run these commands from the `worker_health` directory. You can substitute
`uv run` for `pipenv run` for this command.

```bash
pipenv run replay-tc-pool run \
  --from releng-hardware/gecko-t-linux-talos-2404 \
  --to releng-hardware/gecko-t-linux-talos-2404-tc-v115
```

With no arguments, the tool opens a local session picker. Sessions are sorted
by last successful sample, newest first; the newest is highlighted. Sessions
started 7+ days ago and those not sampled for 7+ days have separate warnings.
Enter views a saved snapshot, R resumes monitoring, and N creates a new session
(using the selected pools as editable defaults).

| Arguments | Behavior |
| --- | --- |
| `run --from SRC --to DST` | Start a fresh session, preserving previous sessions |
| `view PATH` | View a saved session offline, with no scans, credentials, SQLite writes, or report updates |
| `resume PATH` | Resume monitoring and update that session, with submissions paused |
| `publish PATH` | Publish a saved report snapshot with Quick |
| Add `--submit-on-start` to a new/resumed session | Enable submissions immediately |

Use `pipenv run replay-tc-pool --help` for actions and `pipenv run
replay-tc-pool run --help` for monitoring options. The dashboard's F and E
coverage controls are saved in `.replay-tc-pool.json` in the current project
directory and apply to later runs there; command-line coverage options override
them for that invocation. S is never saved: submissions start paused unless
`--submit-on-start` is given. The preferences file is ignored by git.

Supplying `--submit-on-start` while viewing is an error; explicitly resume or
start a new session. Monitoring continues with submissions paused until S is
pressed in the dashboard or `--submit-on-start` is supplied. Active monitoring
reads `~/.tc_token`; viewing does not. Use `resume PATH --dry-run --once` to
validate a scheduling cycle without submitting.

Sessions are stored under `$XDG_STATE_HOME/worker-health/replay-sessions`
(default: `~/.local/state/worker-health/replay-sessions`). Each directory is
named with its UTC start timestamp, sanitized source and destination pool names,
and a unique suffix, and contains `session.json`, private `state.sqlite3`, and
`report.json`. Active monitoring also writes `report.html` alongside the JSON;
open it locally to watch the snapshot refresh automatically every 30 seconds.
The report summarizes recorded replay tasks by outcome, with running and queued
tasks shown separately; exceptions, rejected submissions, and uncertain
submissions are reported separately when present. These counts describe task
records, not per-run retries or input-validation failures.
Attempt histories expand into a full-width attempts table, with worker binary
details available for each attempt. The live report preserves open disclosures
and scroll position when it refreshes, and includes a Refresh now button.
JavaScript is required for automatic refresh; without it, refresh the page
manually. Published snapshots do not refresh automatically.
Both reports update after each monitoring cycle and on clean exit. On exit, the
tool prints the report path and exact resume command.
Resuming keeps the original session start time; a new invocation alone never
enables submissions. Old per-destination controller databases are left intact
and are not automatically imported into fresh sessions.

Defaults count non-quarantined destination workers active within 90 minutes and
allow one outstanding task per worker. Standalone workers count as one even
when their API `capacity` field is zero. Pool-wide pending and claimed task
counts include other submitters' work; locally tracked tasks also provide a
minimum outstanding count. Queue counts are approximate, so simultaneous
external submissions can briefly exceed the target. No workers, unavailable
capacity data, or failed permission checks prevent new submissions.

The controller checks every 60 seconds and submits at most one task per cycle,
with at least 60 seconds between submission attempts. Configure these defaults
with `--worker-active-minutes`, `--tasks-per-worker`, `--poll-interval`, and
`--submit-interval`. Capacity and scopes are checked again after input validation.

Source history is refreshed every 10 minutes (`--source-refresh-minutes`). As
with the interactive picker, discovery groups workload types by name and scopes,
uses their latest completed source tasks, and sees bounded recent worker
history. Automatic discovery excludes diagnostic replay tasks using the
`extra.replay.sourceTaskId` marker. Previously saved
replay sources are also excluded from automatic scheduling and coverage; their
task history is retained. Explicit task-ID selection remains available.
Every other discovered type is retained for the lifetime of its session,
including across restarts. The session saves full source definitions and their
observed completion evidence. Types absent from the latest scan show
`saved source available` when idle and can still be replayed from that definition;
they retain their coverage and remain in the totals. Older sessions without a
saved definition show `history only` until discovery finds a source again.
An untested type disappearing
does not make coverage complete. Start a new session for a fresh workload set;
there is no rolling expiration of types within a session.

Types without a successful session replay are prioritized; ties
rotate by fewest attempts and oldest attempt, with equally ranked types shuffled
for variety in the initial sweep. A type has at most one controller
replay in flight. Each type is scheduled up to the attempt target, with one
additional retry after a failure. By default, once all eligible types have
succeeded and the attempt sweep is finished, submissions pause while monitoring
and discovery continue. Newly discovered types can resume scheduling when
submissions are enabled. Use `--no-stop-on-full-coverage` to keep monitoring
without the coverage pause, or `--exit-on-full-coverage` to exit after a
successful sweep. Exit is off by default and works independently of pausing.
Types missing scopes are skipped and counted separately. Invalid inputs and failed tasks
receive an exponential retry delay starting at five minutes and capped at one
hour (`--failure-backoff` sets the initial delay).
Missing or expired artifacts and missing dependency tasks instead show
`Inputs expired; waiting for newer job`. The same source is not retried;
scanning continues and a newer completed source replaces the saved definition
and its input references without resetting coverage. Scheduling resumes only
when submissions are enabled and the coverage settings allow that type to run.
Current permissions, level-1 restrictions, dependencies, and artifacts are still
validated before submission; saving a definition does not extend input lifetimes.

The live table shows active workers, outstanding tasks, and per-type successes,
attempts, and readiness. Rows are green for `passed`, red for `unsuccessful`,
cyan for `awaiting result`, or dim for `untested`. Running tasks are cyan and
queued tasks yellow regardless of previous results; Coverage and Status text
still shows the previous outcome and current state. A passed type can still be ready to run again. In-flight rows show running or queued status and an Elapsed column:
running time uses the current run's actual start timestamp, while queued time
is measured from submission. Timers update between API polls, and restarting
recovers running start timestamps from Taskcluster.

Interactive table mode uses a fullscreen dashboard with a fixed summary,
scrollable task table, and a log pane below it. The table continuously prioritizes
in-flight types, types with failures, and covered types, preserving the selected
workload's cursor identity as statuses change. All workloads remain accessible through
scrolling. Scheduling and API calls run independently of keyboard navigation.
Both pane headers show the visible row range and total, with `↑ earlier` and
`↓ more` when content is offscreen. Log positions refer to the retained buffer.

- `?` opens a key-command popup for the current screen; `?`, Esc, or Q closes it.
- R opens the web report and W opens the destination worker-pool page in your browser.
- Tab switches between task and log panes; the focused pane is highlighted.
- I opens session info with the start date, full source and destination pool
  names, complete session/report paths, and an invocation reflecting the current
  settings. R opens the report in your browser. Scroll with Up/Down, Page Up/Page
  Down, or Home/End; I, Esc, or Q returns to the dashboard. Commands assume the
  `worker_health` project directory. Saved-view invocations stay read-only;
  live invocations resume the same session and preserve submission settings.
  The main dashboard keeps full pool names in its header (wrapping when needed)
  and a compact start date plus I shortcut above the colored action bar.
- P opens permissions: blocked workload count, exact missing scopes and affected
  workloads, suggested grants, and a link to the current Taskcluster client
  (or the clients page when its ID is unavailable). C opens that Firefox CI
  page in your browser. Missing scopes are red, suggested grants green, headings
  and links cyan, and warnings yellow. A switches between currently
  needed grants and the full recommended setup. Suggestions use the known
  level-1 secret/cache wildcards; unfamiliar permissions stay exact. The Gecko
  artifact wildcard is labeled separately because it spans SCM levels.
  Scroll with Up/Down, Page Up/Page Down, or Home/End. P, Esc, or Q returns to
  the dashboard; Ctrl+C stops monitoring.
- Within permissions, K wakes active monitoring to recheck effective client
  scopes without changing submission or coverage settings. Saved views show
  saved permissions; return to the dashboard and resume monitoring to recheck.
- In view mode, M resumes monitoring; load controls are disabled and elapsed
  times remain frozen at the saved sample.
- In active monitoring, S toggles submissions (default off on every launch).
  The action bar uses black text on cyan during live monitoring and black on
  yellow in view-only mode, with reverse video on terminals without color.
  Enabled settings are bold; the bar explicitly labels submissions as enabled
  or paused. View-only mode puts M: Resume monitoring before the saved timestamp.
- F toggles pause-when-covered (default on); E independently toggles
  exit-when-covered (default off). Both wait for the current attempt sweep. Changes wake the scheduler; they take effect
  at its next coverage check. The settings remain visible in the dashboard.
- Up/Down moves the cursor one row and scrolls as needed.
- Page Up/Left and Page Down/Right move one screen.
- Home/End jumps to the first/last row.
- Logs follow new messages until you scroll back. Scrolling down to the newest
  line resumes following; End jumps there immediately and resumes following.
  A new lines counter shows arrivals while paused. The log buffer retains 2,000 lines.
  Repeated unchanged summary lines are reduced to a 10-minute heartbeat in the
  TUI; changes to the summary stats or scheduling state appear immediately.
  Plain-log output still records every monitoring cycle (every minute by default).
- A subtle cyan spinner beside MONITORING shows that the dashboard is alive,
  including while submissions are paused or capacity is full. It does not mean
  an API call or task is progressing. Last check shows the most recent successful
  monitoring cycle; failed cycles leave that timestamp unchanged. View-only
  mode is static. These indicators do not add log entries.
- Q or Ctrl+C exits and restores the terminal. Submitted tasks keep running;
  an already-issued API request may complete after exit.

Terminal resizing adjusts both panes. `--once` and non-interactive table output
print a regular table; `--output log` keeps plain logging for unattended runs.

A bold green `★ Full coverage: N/N eligible types` marks confirmed coverage;
`0/0` and incomplete discovery do not count as complete. Coverage means observed
successful session replays across restarts, not coverage of every worker or
a newly deployed image. The denominator includes every eligible type observed
during this session, even those absent from the current bounded source history.

Active sessions update their canonical `report.json`; `--report PATH` also
writes a copy at the requested location. In view mode it exports the saved
snapshot without changing the original. The path is shown at startup, in the
session info panel, and on exit. Reports update atomically after each active cycle and
on clean exit, including incomplete runs. `sampled_at` records the last successful
monitoring cycle; simply viewing, saving, or failing a cycle does not advance it.
Reports include coverage and
discovery details, settings, exclusions and missing scopes, per-workload
attempts/successes/failures, task links, outstanding work, and an exit reason.
Task entries distinguish existing tasks from submissions during this invocation.
Each attempt links its actual source task; the HTML report flags workloads whose
attempts used different source task IDs. A different ID does not necessarily mean
a different build or inputs. Attempts created before this feature may lack an
original source definition even when their source ID is available.
Active reports also write `suggested-scopes.txt` alongside the canonical report
and any `--report` copy. It contains only the currently suggested missing grants,
one per line for copying into the client editor, and becomes empty when none
are missing. Permissions and suggestions refresh after each monitoring cycle.
Credentials and replay task definitions are omitted. Report write failures are
reported as errors. See the [coverage design notes](docs/REPLAY_COVERAGE_PLAN.md).

To publish a static snapshot with the installed `quick` CLI:

```bash
pipenv run replay-tc-pool publish /path/to/session
# Or provide a report.json and choose a site name:
pipenv run replay-tc-pool publish /path/to/report.json --site my-replay-results
```

By default the site is named `USER-replay-tc-pool-results` using the local
username. Publishing again updates that site; Quick handles any overwrite
prompt. The published page contains pool names, workload names, results, and
Taskcluster links, and is accessible to staff with access to Quick. It is a
snapshot, so publish again to update it. The JSON report, credentials, task
definitions, and suggested scopes are not uploaded.

Each session's SQLite state preserves coverage, backoff, rate limits, workload
identities, source task IDs, and in-flight work across restarts. Coverage
counts this controller's tasks, not historical replays submitted by other tools.
For newly reserved submissions it also preserves the original source task
definition by task ID; reports omit those definitions. Existing submissions keep
their recorded replay definitions and source IDs, but older original definitions
cannot always be recovered. Resume a session to refresh its saved report with
per-attempt provenance.
Submissions are also recorded in the interactive picker's coverage database.
Private state files retain exact replay definitions so an uncertain submission
can be retried with the same task ID rather than creating a duplicate. A local
destination lock prevents controllers in different sessions from targeting the same pool;
run only one controller per destination, including across machines.

### replay_tc_task.py

Clone a completed real job under a fresh task ID. The destination defaults to
the source pool; `--queue` selects another compatible pool. Both task/run URLs
and worker pool URLs are accepted as well as IDs.

Preview a completed level-1 Talos job on the `tc-v115` pool (see
[Replay client scopes](#replay-client-scopes) for client permissions):

```bash
uv run replay-tc-task RuTU-6ofSBqIdd6-CQqv4g \
  --queue releng-hardware/gecko-t-linux-talos-2404-tc-v115 --dry-run
```

`--dry-run` prints a yellow `DRY RUN` banner to stderr, checks the source and reused
inputs, then prints a JSON plan with `"dry_run": true`, `"tasks_submitted": 0`,
and the full proposed task definitions. The listed task IDs have not been
submitted. Preview JSON is dimmed in a terminal; redirected output stays plain
JSON. To submit two copies with live task status:

```bash
uv run replay-tc-task RuTU-6ofSBqIdd6-CQqv4g \
  --queue releng-hardware/gecko-t-linux-talos-2404-tc-v115 --count 2 --wait
```

The source must have state `completed` and be a level-1 task. Its command, environment, mounts,
runtime limit, scopes, and dependency references are preserved. Dependencies
are checked for usable states; explicit artifact references in mounts, task
images, `MOZ_FETCHES`, and Firefox CI artifact URLs are checked for existence,
expiration, and error artifacts. This does not check external downloads,
artifacts discovered at runtime, or guarantee that inputs remain available
until execution.

Clones share a new diagnostic task group with scheduler `-` and project `none`.
Original routes, tags, and reporting metadata are removed, so these jobs do
not report into the source Treeherder push. They use lowest priority, zero
queue retries, a 24-hour deadline, and seven-day task/output artifact retention.
The operator becomes the task owner, and the source task is linked in the
description alongside the full test name and source pool, and recorded in
`extra.replay`.

Revision environment variables such as `GECKO_HEAD_REV` and
`MOZ_SOURCE_CHANGESET` remain intact so the workload uses the original source
revision. They do not attach the replay to a Treeherder push: the standard
[Treeherder ingestion handler](https://github.com/mozilla/treeherder/blob/master/treeherder/etl/taskcluster_pulse/handler.py)
requires a `tc-treeherder` route and `extra.treeherder`, both of which are absent
from the clone. Logs and artifacts can still mention the original revision.

Cross-pool replay preserves the payload and scopes without translating them;
the destination needs a compatible worker implementation, OS, tools, features,
and permissions. Submission uses `~/.tc_token` and requires the source payload's
scopes plus permission to create tasks on the destination with scheduler `-`
and project `none`. A public preview can run without a token. Selecting a task
from a particular worker does not target that same host.

To choose a workload interactively from a source pool:

```bash
uv run replay-tc-task \
  --from-pool releng-hardware/gecko-t-linux-talos-2404 \
  --queue releng-hardware/gecko-t-linux-talos-2404-tc-v115
```

Omit `--queue` to replay into the source pool. `--from-pool` and an explicit
source task are mutually exclusive; picker mode requires an interactive
terminal. `--filter speedometer` pre-filters the list, and `--count 2` submits
two copies of each selected job. `--dry-run` opens the picker and prints the
whole batch's preview without submitting. Batch previews include a `sources`
list and each clone's source in `extra.replay.sourceTaskId`.

Picker submissions wait for results by default. Use `--no-wait` to return
immediately after submission, or press Q, Escape, or Ctrl+C during monitoring to exit while
the submitted jobs continue running. Explicit task-ID invocations still require
`--wait` to enable monitoring.

Replay monitoring shows an approximate ETA based on the source task's last
completed run. It counts down from each replay's actual run start, excluding
queue time. Pending tasks show the expected runtime once running, and runs
that exceed the estimate show how far over they are. No estimate is shown when
the source lacks completed-run timestamps. Wait-mode JSON includes
`expected_runtime_seconds` when available (a task-ID-to-seconds mapping for
multiple workloads); log updates include each task's estimate.
When waiting for multiple tasks, the table and logs also show their summed
estimated task time, counting each copy and flagging missing estimates. This
excludes queue time; parallel tasks can finish in less wall-clock time.

Discovery reads recent history from every worker in the pool (currently up to
20 tasks per worker), deduplicates task IDs, and keeps completed level-1 jobs.
Repeated jobs with the same name and scopes are grouped together; selection
uses the most recently completed task in each group. The picker shows runtime,
completion time, client access, secret requirements, and the number of observed tasks per
group. Type to filter, use arrows or Page Up/Down to move, and Tab to toggle
jobs. Checkboxes and a selected count show your choices, which persist across
filters. Enter proceeds with all checked jobs, or the highlighted job when none
are checked; Escape cancels. Ctrl+R preserves selections by task ID and reports
any selected tasks no longer present in refreshed history.
Task inputs and effective client scopes are checked for the whole batch before
submission. A validation failure identifies the affected job and submits nothing.
One confirmation shows each source, destination, copies per job, and the total
task count. Confirmation defaults to no. All clones share a new task group and
are monitored together; submission failures still report and monitor tasks
already created.
The selected job name, task URL, worker, and completion time are logged before
input and permission checks so failures can be traced back to the selection.

Discovery results are cached for 10 minutes under
`$XDG_CACHE_HOME/worker-health/replay-picker` (default:
`~/.cache/worker-health/replay-picker`). Cache files are private to the user and
contain task definitions and history, with no client credentials or effective
scope snapshots. Use `--cache-minutes N` to change the lifetime or
`--cache-minutes 0` to disable caching. Use `--refresh` when starting the command,
or Ctrl+R inside the picker, to fetch fresh worker history and client scopes.
The filter is preserved on Ctrl+R. Effective client scopes and selected task
inputs are checked live before submission, including when history is cached.

When `--queue` differs from `--from-pool`, the picker adds target coverage in
the style of `tcw`'s history badges. `★ N` counts distinct successful tasks
observed for that test name on the destination. Jobs with no successes show
`running`, `queued`, `failed`, `exception`, or `unseen`; unavailable or incomplete
history can show `unknown`. The header summarizes how many source job types
have succeeded on the target, and the details show target outcomes and the
latest observed target task ID and worker. Type `unseen` to find coverage gaps,
`passed` to show successful workloads, or combine these with a test-name filter.
Same-pool picker mode omits target coverage.
Successful target workloads are green, queued or running workloads are yellow,
and failures are red. Unseen or unknown jobs use the terminal's normal color.
Missing-permission rows remain dimmed; terminals without
color support retain the textual badges and labels.

Coverage matches the full test name, recognizing the tool's `Replay: ` prefix;
it covers job types across revisions and cache-scope variants, rather than
proving an identical source revision ran. Only level-1 jobs are counted. An
`unseen` badge means no matching run has been observed locally or in recent
worker history. It does not prove the job has never run, and a pool's existing
coverage does not establish coverage of a newly deployed worker image.

Observed outcomes persist in a private SQLite database at
`$XDG_STATE_HOME/worker-health/replay-coverage.sqlite3` (default:
`~/.local/state/worker-health/replay-coverage.sqlite3`), so known successes survive
the worker-history window. Copy submissions are recorded as queued and count
as successes only after completion is observed. Pending local submissions are
rechecked on the next target scan even if absent from worker history. The
database contains task IDs, names, pools, states, workers, and timestamps; it
contains no credentials or task payloads. Target scans use the same
`--cache-minutes` lifetime and refresh controls; disabling scan caching retains
the persistent observation history. New submissions and monitored results
invalidate the target scan cache.

The picker lists recent observed workloads, not the complete pool history.
Workers whose history is unavailable are reported and skipped. TODO: integrate
Pool Classifier's task-ID history to discover older jobs beyond this window.

`--wait --output log` and `--wait --output json` use the same monitoring formats
as `create_tc_task.py`. When monitoring is disabled, JSON output lists submitted
task IDs and URLs. Diagnostics go to stderr. A run URL selects the task definition;
artifact references without an explicit run ID still resolve to the latest
dependency run.

### fitness.py

Shows each worker's success rate and various concerning conditions like, consecutive failures, lack of work.

Provides a report on a provisioner and worker-type.

Not specific to Bitbar (works on all taskcluster provisioners).

![fitness.py](images/fitness_py_example.png)

```
uv run fitness-check -h

# to report on all worker types under a provisioner
uv run fitness-check -p PROVISIONER
# for a specific worker-type in the provisioner
uv run fitness-check -p PROVISIONER WORKER-TYPE
```

### missing_workers

For static hardware pools (like moonshots, macs, and bitbar), alert if a worker hasn't worked in more than a day (they disappear from TC output in 24 hours).

If a queue doesn't have work, we can't verify they're functioning (via the currently used method - TC doesn't show static worker status unless working (I think) in https://firefox-ci-tc.services.mozilla.com/docs/reference/platform/queue/api#listWorkers).

```bash
uv run missing-workers -h
```

### safe_runner

Runs a command on a set of hosts once each has been quarantined and no jobs are running.

Features:
- integrates with Taskcluster API to quarantine, check no jobs are running, and lift quarantine
- ability to resume from a state file
- OS X speech support for updates
- pre-quarantine feature (quarantines several hosts) so there's less waiting for jobs to finish
- command output is logged to file

Potential issues:
- If ssh is giving you issues with Bolt, append '--native-ssh' to your Bolt command.

```bash
# for options
uv run safe-runner -h

# basic usage
uv run safe-runner -r sr_state_dir_xyz
# edit config and set options
vi sr_state_dir_xyz/runner_state.toml
uv run safe-runner -r sr_state_dir_xyz

# resume from existing state file and set options
uv run safe-runner -r sr_state_dir_xyz -t -R -P 11
```

### unsafe_runner

Similar to safe_runner, but doesn't deal with any quarantine stuff.

### quarantine_tool

Lists quarantined hosts, quarantines, lifts quarantine, and lists all workers in a workerType.

```bash
# show quarantined
uv run quarantine-tool proj-autophone gecko-t-bitbar-gw-unit-p2 show

# show all workers
uv run quarantine-tool proj-autophone gecko-t-bitbar-gw-unit-p2 show-all

uv run quarantine-tool proj-autophone gecko-t-bitbar-gw-unit-p2 quarantine pixel2-01
uv run quarantine-tool proj-autophone gecko-t-bitbar-gw-unit-p2 lift pixel2-01
```

### slack_alert

Sends scheduled slack message about problem hosts.

```
./slack_alert.py -h
```

### influx_logger

Logs worker health metrics to influx.

```
./influx_logger.py -h
```

Continuous replay uses an attempt target per workload, defaulting to two. A
workload whose most recent attempt failed can receive one extra retry, with
exponential backoff. Attempts include input-validation failures as well as
submitted tasks. After its limit it is marked `retry limit reached`; passing
workloads stop at the attempt target. Coverage means at least one successful
replay per eligible workload. F and E apply after the current attempt sweep is
finished, so reaching coverage does not cut a sweep short. If failures prevent
full coverage, the controller stays open but stops submitting when limits are
reached.

Press **+** to raise the attempt target, or select a failed workload and press
**T** to allow one immediate retry of that workload. Submissions must be
enabled with **S** or `--submit-on-start`; these controls do not enable them.
The target is saved in the report and restored on resume; use
`--attempts-per-type` to set it explicitly. The old `--successes-per-type`
option is a compatibility alias and now counts attempts. Existing session
attempt counts are retained, so already-over-limit failures are capped on
restart and can be retried with **T**.

#### Targeted replay batches

Use the existing pool replay command to replay fixed source task IDs. This
creates a separate session each time; it neither imports broad coverage nor
replaces selected sources with newer tasks from worker history.

```bash
pipenv run replay-tc-pool run \
  --from PROVISIONER/SOURCE_POOL --to PROVISIONER/DESTINATION_POOL \
  --task-id SOURCE_TASK_A --task-id SOURCE_TASK_B \
  --attempts-per-target 3 --dry-run --once --output log
```

Replace the example pools and IDs with real values. Alternatively, use
`--task-id-file tasks.txt` containing one task ID per line (blank lines are
ignored). Flags and file entries can be combined; duplicate IDs are counted
once. Sources must be completed level-1 tasks belonging to `--from`.
A task/run URL selects the task definition, not historical run-specific inputs.

`--attempts-per-target 3` permits **three total submissions per source task**,
including the first submission. Successful tasks still receive their remaining
attempts. Add `--stop-after-success` for a smoke check that stops each source
after its first success, within the same cap. Selected tasks with identical
names and scopes remain separate targets. Preflight failures do not consume
the cap; reserved submissions count toward it, and uncertain responses reuse
the same task ID. Capacity, scopes, rate limits, input checks, and failure
backoff work as in broad replay mode. Expired sources remain fixed and require
a new batch with valid sources.

The preview lists source IDs and names, destination, and maximum submissions
before scheduling. New sessions start paused; enable submissions using the
existing S key or `--submit-on-start` only when the intended submission batch
has been authorized. `--dry-run` never submits. A bounded batch exits after all
targets reach their cap (or smoke success) and all submitted tasks resolve.
`--once` still performs only one scheduling cycle.

Resume with the printed `resume PATH` command. Selection, attempt
cap, smoke mode, and saved source definitions survive restarts; attempts are
not reset. Coverage controls and their dashboard hotkeys do not alter targeted
batches. Pool-only session lookup continues to select broad coverage sessions;
use an explicit session path to view or resume a targeted batch.

The JSON report retains every submitted task, all observed run IDs, actual
worker group/ID, state, resolution reason, and evidence sources. Terminal runs
sample up to the first 4 MiB of `public/logs/live_backing.log`; truncation and
unavailable logs are recorded. Failure signatures are up to ten matching error
lines, with their artifact URL, and are `unknown` when no evidence is found.
Image version verification requires an explicit execution-log banner
`[taskcluster] Worker Image Version: VERSION`, whose line and artifact URL are
retained. Other log formats, generic-worker binary versions, and destination
pool suffixes do not establish the image version. Expected and verified image
versions remain `unknown` without applicable evidence; this implementation does
not infer versions from pool names. Results describe the selected batch and do
not establish coverage of the whole pool or every worker.

For new or resumed coverage or fixed-target sessions, `--record-worker-checksum` adds an
optional, best-effort diagnostic before the original workload commands. It is
saved with the session and restored on resume. When enabled on resume, it applies
to new submissions; existing task definitions are unchanged. It supports Linux tasks tagged
`worker-implementation: generic-worker` with a Linux Treeherder platform and a
Generic Worker command list of argument arrays. Other payloads are left
unchanged and identified as unsupported in the report. The diagnostic uses
`python3` and `/proc` to find a single running Generic Worker controller and
hash its executable, adding process discovery and a binary read at task start.
It also records the discovered binary path, a sanitized invocation containing
only the executable argument and `run`, and the output of a best-effort
`--version` lookup (limited to three seconds). Missing version information is
reported independently of the checksum. Missing tools, inaccessible binaries, or absent or ambiguous controllers yield
an unknown result without failing the workload.

Each observed run records `worker_checksum_sha256`, `worker_binary_path`,
`worker_binary_version`, `worker_binary_invocation`, and their log evidence
sources alongside the actual run and worker identity. The web report displays
these fields for instrumented tasks. A missing, inaccessible, truncated,
or ambiguous log can leave the checksum unknown; unavailable logs are retried
while the session continues. The checksum is operational build provenance, not
an attestation of the running process. The option does not submit tasks or turn
on submissions by itself.
