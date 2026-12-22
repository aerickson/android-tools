# LT Android proxy comparison (bug 2039991)

## Reading the task output

The task log explains the comparison at startup, prints device/proxy settings,
and separates rounds and phases with blank lines and headings. Each page gets
its own URL, start/finish times, navigation duration, readable error, error-page
markers, and evidence path. Full WebDriver errors and stack traces remain in
results.json and geckodriver.log. The final summary separates completed loads,
failed loads, incomplete observations, and pages not attempted because setup
failed. An incomplete diagnostic does not claim a proxy-path reproduction.

Each page section also prints the exact curl comparison command with that
page's full URL. System-proxy phases use the global proxy endpoint recorded on
the device during the run; direct phases use `--noproxy '*'`. Commands quote
shell arguments and override ambient proxy bypass settings. If no explicit
global endpoint is recorded, the script says a proxy command is unavailable
rather than guessing one. Run these supplemental commands on a host/container
that can reach LT's proxy. Curl retains certificate validation and may use a
different trust store/TLS implementation from Android Firefox. Curl success
therefore does not rule out a Firefox failure. Do not add `-k`/`--insecure`.

These formatting changes affect future runs; they do not alter old task logs.

This checks actual Fenix navigation, not host curl connectivity. Each round uses
three fresh WebDriver sessions: system proxy (type 5), direct (type 0), system
proxy again. Certificate validation stays enabled (`acceptInsecureCerts=false`).
The default is three rounds, 60 seconds apart, against the DNS page and YTP page
from the bug. It checks page navigation/TLS, not playback performance or DNS
correctness. A loaded page does not prove all subresources succeeded.

Run from `worker_health` (preview only):

```sh
pipenv run python create_tc_task.py \
  --queue proj-autophone/gecko-t-lambda-test-1 --count 1 \
  --script-file ct_scripts/android_proxy_ab_check.py \
  --script-args '--ci-apk --rounds 3 --interval 60 --page-timeout 45' \
  --command-timeout 2400 --dry-run
```

After approval, replace `--dry-run` with `--wait`. This submits one task to the
pool; it does not select a particular device. Do not change host overrides,
worker pools, system proxy settings, or Puppet. Record the actual device model,
serial, Taskcluster worker, and installed versions before drawing conclusions
about A55 coverage. Three rounds sample a short window; an all-pass run cannot
exclude failures at other times or on other devices.

`--ci-apk` installs/replaces `org.mozilla.fenix` with the exact APK used by task
HJoM7rkqTe6EjJOmJ1lIpg (November 12, 2026). The APK remains installed afterward.
The script does not uninstall an existing app to work around signature/version
conflicts; installation failure stops the check. Omit `--ci-apk` to use an
already-installed Fenix, or supply `--apk-url`. It downloads the pinned job's
Linux geckodriver to a temporary directory; `--geckodriver` uses a local binary.
Artifact URLs and downloaded SHA-256 values are recorded in results.json.

ADB selects DEVICE_SERIAL/ANDROID_SERIAL, an explicit --serial, or the sole
online device. Multiple unselected devices fail closed. Each browser session is
deleted at the end of its phase, including on navigation errors. Sessions use
temporary profiles; global Android proxy settings are only read. The script
does not clear app data or logcat. A hard task termination may prevent cleanup.

Task artifacts under `public/out/proxy-ab/` contain incrementally saved
results.json, per-page HTML/screenshots, geckodriver debug logs, and filtered
device logcat lines. These are public: use only public test URLs and a test
device. Logcat contains only matching lines since the check started; it may
contain messages from other apps and may omit relevant messages.

System-global proxy settings may be empty even when Wi-Fi/vendor configuration
supplies a proxy. Requested proxy types are recorded; this does not independently
prove which proxy endpoint was used. A system failure, direct success, and second
system failure is stronger path evidence than one isolated successful run.
Certificate error codes strengthen the TLS hypothesis; a timeout alone does not
identify its cause. Screenshots/source/logs may expose a certificate error, but
this tool does not retrieve the peer certificate chain or issuer.

Exit 0 means the diagnostic completed, including observed navigation failures.
Exit 2 means setup/cleanup failed and results may be incomplete. All-pass means
only that no navigation failure was observed in this sample.

Local verification (no device or network):

```sh
pipenv run python tests/test_android_proxy_ab_check.py
```

## Rooted LT A55 profile-transfer workaround

The initial diagnostic task
[eiu-wD_jQ46vxZnmeLshhQ](https://firefox-ci-tc.services.mozilla.com/tasks/eiu-wD_jQ46vxZnmeLshhQ)
failed before navigation: geckodriver selected sdcard storage and its profile
transfer returned `fchown failed: Operation not permitted`. The driver log
confirmed that the device was rooted. All nine browser sessions failed setup;
the probe did not test either page.

For an approved retry on this rooted configuration, append
`--android-storage internal` to `--script-args`. This passes the pinned driver's
supported (deprecated) storage flag, moving temporary profiles from
`/sdcard/Android/data/org.mozilla.fenix/files/test_root/` to
`/data/local/tmp/test_root/`. The default remains `auto`; no fallback is applied
silently. `internal` requires a rooted device and is not a general workaround
for unrooted Android workers. The actual requested storage and driver command
are saved to results.json. Verify the selected path in geckodriver.log after
launch; the fix has only been validated locally until an approved retry runs.

The failure occurring during sdcard profile transfer is confirmed; the specific
filesystem/ADB cause of the ownership error remains an inference. No chmod,
chown, rooting, reboot, or persistent device configuration changes are added by
this workaround. Geckodriver itself performs its normal device setup/cleanup.
