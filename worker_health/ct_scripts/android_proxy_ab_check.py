#!/usr/bin/env python3
"""Compare Fenix system/direct/system proxy paths; stdlib only, Python 3.9+."""

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = "https://firefox-ci-tc.services.mozilla.com/api/queue/v1/task"
DEFAULT_DRIVER = f"{ROOT}/EZVHUtEMQ5aUbAHjoEmGCg/artifacts/public/build/geckodriver.tar.gz"
DEFAULT_APK = f"{ROOT}/KdQvF3YDRkuDPEyCzyM05Q/artifacts/public/build/target.arm64-v8a.apk"
URLS = [
    "https://mozilla-necko.github.io/tests/dns/trr_multi_domain.html",
    (
        "https://prod.youtube-test.prod.webservices.mozgcp.net/main.html?"
        "test_type=playbackperf-sfr-av1-test&raptor=true&exclude=1,2&muted=true&command=run"
    ),
]
PHASES = [("system-before", 5), ("direct", 0), ("system-after", 5)]
PROBE_ERRORS = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)


def utc():
    return datetime.now(timezone.utc).isoformat()


def section(title, *lines):
    print("\n" + "=" * 76, flush=True)
    print(f"{title}\nUTC: {utc()}\n" + "=" * 76, flush=True)
    for line in lines:
        print(line, flush=True)
    print(flush=True)


def brief_error(error):
    try:
        details = json.loads(error)
    except (ValueError, TypeError):
        return str(error)
    if isinstance(details, dict):
        return f"{details.get('error', 'error')}: {details.get('message', '')}"
    return str(error)


def curl_command(url, proxy_type, report):
    command = ["curl", "-v", "--connect-timeout", "15", "--max-time", "60"]
    if proxy_type == 0:
        command += ["--noproxy", "*"]
    else:
        settings = report.get("global_proxy_settings", {})
        proxy = settings.get("http_proxy", "")
        if proxy in ("", "null", ":0"):
            host = settings.get("global_http_proxy_host", "")
            port = settings.get("global_http_proxy_port", "")
            if host in ("", "null") or port in ("", "null", "0"):
                return None
            proxy = f"{host}:{port}"
        if "://" not in proxy:
            proxy = "http://" + proxy
        command += ["--noproxy", "", "--proxy", proxy]
    return shlex.join(command + [url])


def print_summary(report, output):
    section("FINAL SUMMARY — PAGE NAVIGATION COMPARISON")
    counts = {"System proxy": [0, 0, 0], "Direct": [0, 0, 0]}
    rounds = report.get("rounds")
    urls = report.get("test_urls")
    expected = {"System proxy": rounds * len(urls) * 2, "Direct": rounds * len(urls)} if rounds and urls else {}
    setup_errors = cleanup_errors = capture_errors = 0
    for phase in report["phases"]:
        name = "Direct" if phase["requested_proxy_type"] == 0 else "System proxy"
        setup_errors += bool(phase.get("setup_error"))
        cleanup_errors += bool(phase.get("cleanup_error"))
        for page in phase["pages"]:
            if page.get("navigation") == "completed" and not page.get("error_markers"):
                counts[name][0] += 1
            elif page.get("navigation") == "error" or page.get("error_markers"):
                counts[name][1] += 1
            else:
                counts[name][2] += 1
            capture_errors += any(key.endswith("_capture_error") for key in page)
    print("                 Completed   Failed   Incomplete   Not attempted", flush=True)
    missing = {}
    for name, (completed, failed, incomplete) in counts.items():
        missing[name] = max(0, expected[name] - completed - failed - incomplete) if name in expected else None
        remaining = str(missing[name]) if missing[name] is not None else "unknown"
        print(f"  {name:<14} {completed:>5} {failed:>9} {incomplete:>11} {remaining:>15}", flush=True)
    print(f"\nBrowser setup errors: {setup_errors}; cleanup errors: {cleanup_errors}.", flush=True)
    if report.get("fatal_error"):
        print(f"Diagnostic infrastructure error: {brief_error(report['fatal_error'])}", flush=True)
    complete = bool(expected) and not (
        setup_errors
        or cleanup_errors
        or report.get("fatal_error")
        or capture_errors
        or any(missing.values())
        or any(value[2] for value in counts.values())
    )
    if complete and counts["System proxy"][1] == expected["System proxy"] and counts["Direct"][0] == expected["Direct"]:
        print("\nAll direct loads completed; all system-proxy loads failed.", flush=True)
        print("This supports a proxy-path problem on this device during this sample.", flush=True)
    elif complete and all(value[1] == 0 for value in counts.values()):
        print("\nNo navigation failures were observed in this sample.", flush=True)
        print("This does not rule out failures on other devices or at other times.", flush=True)
    else:
        print("\nResults are mixed or incomplete. Review each phase before attributing a cause.", flush=True)
    print(
        "Completed means navigation returned without detected error-page text; it is not a full playback test.",
        flush=True,
    )
    print("This check does not establish the certificate issuer or the root cause of a TLS failure.", flush=True)
    if capture_errors:
        print(f"Page evidence could not be fully captured for {capture_errors} navigation(s).", flush=True)
    print(f"\nArtifacts: {output}\n  results.json — timings, settings, versions and full errors", flush=True)
    print("  round-*.html / .png — captured pages and screenshots", flush=True)
    print("  geckodriver.log / device-network-errors.log — detailed diagnostics", flush=True)
    print("\nExit 0 means the diagnostic ran; observed page failures do not make the task fail.", flush=True)
    print("Exit 2 means diagnostic setup or cleanup failed.\n", flush=True)


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def run(command, timeout=30, check=True):
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=check)


def select_serial(devices, requested=None):
    online = [line.split()[0] for line in devices.splitlines() if line.endswith("\tdevice")]
    if requested:
        if requested not in online:
            raise RuntimeError(f"Requested device {requested!r} is not online")
        return requested
    if len(online) != 1:
        raise RuntimeError(f"Expected one online device; got {online}. Specify --serial.")
    return online[0]


def download(url, destination):
    print(f"{utc()} Downloading {url}", flush=True)
    with urllib.request.urlopen(url, timeout=120) as response, destination.open("wb") as output:
        shutil.copyfileobj(response, output)
    return hashlib.sha256(destination.read_bytes()).hexdigest()


class WebDriverError(RuntimeError):
    pass


class Driver:
    def __init__(self, endpoint, timeout):
        self.endpoint = endpoint
        self.timeout = timeout
        # Local WebDriver requests must never inherit an HTTP(S)_PROXY variable.
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method, path, body=None):
        request = urllib.request.Request(
            self.endpoint + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        try:
            with self.http.open(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as error:
            payload = json.loads(error.read())
        value = payload.get("value", {})
        if isinstance(value, dict) and value.get("error"):
            raise WebDriverError(json.dumps(value))
        return value


def capabilities(package, serial, proxy_type, activity):
    options = {
        "androidPackage": package,
        "androidDeviceSerial": serial,
        "prefs": {"network.proxy.type": proxy_type},
    }
    if activity:
        options["androidActivity"] = activity
    return {
        "capabilities": {
            "alwaysMatch": {
                "browserName": "firefox",
                "acceptInsecureCerts": False,
                "pageLoadStrategy": "normal",
                "moz:firefoxOptions": options,
            },
        },
    }


def inspect_page(driver, session, result, prefix, adb):
    for name, suffix in [("url", "/url"), ("title", "/title"), ("source", "/source")]:
        try:
            value = driver.call("GET", session + suffix)
            if name == "source":
                prefix.with_suffix(".html").write_text(value)
                result["error_markers"] = sorted(
                    set(
                        re.findall(
                            r"(?:SEC_ERROR_|SSL_ERROR_|MOZILLA_PKIX_ERROR_|ERR_CERT_)[A-Z_]+"
                            r"|about:(?:certerror|neterror)|Secure Connection Failed|Potential Security Risk",
                            value,
                        ),
                    ),
                )
            else:
                result[name] = value
        except PROBE_ERRORS as error:
            result[f"{name}_capture_error"] = str(error)
    try:
        image = driver.call("GET", session + "/screenshot")
        prefix.with_suffix(".png").write_bytes(base64.b64decode(image))
    except PROBE_ERRORS as error:
        result["screenshot_capture_error"] = str(error)
        try:
            image = subprocess.run(
                adb + ["exec-out", "screencap", "-p"],
                capture_output=True,
                timeout=20,
                check=True,
            ).stdout
            prefix.with_suffix(".png").write_bytes(image)
        except PROBE_ERRORS as fallback_error:
            result["adb_screenshot_error"] = str(fallback_error)


def probe_phase(driver, args, adb, output, round_number, label, proxy_type, report):
    phase = {"round": round_number, "phase": label, "requested_proxy_type": proxy_type, "started": utc(), "pages": []}
    report["phases"].append(phase)
    write_json(output / "results.json", report)
    mode = "DIRECT CONNECTION" if proxy_type == 0 else "SYSTEM PROXY"
    explanation = (
        "Bypasses the device proxy to compare the same URLs using a direct connection."
        if proxy_type == 0
        else "Uses Android's proxy settings. Compared with direct access on the same device."
    )
    section(
        f"ROUND {round_number} OF {args.rounds} — {mode} ({label})",
        explanation,
        f"Requested network.proxy.type={proxy_type}; certificate validation remains enabled.",
        "Starting a fresh Fenix session; a setup failure means no page was tested in this phase.",
    )
    session = None
    try:
        created = driver.call("POST", "/session", capabilities(args.package, args.serial, proxy_type, args.activity))
        session = "/session/" + created["sessionId"]
        phase["capabilities"] = created["capabilities"]
        # A permissive driver would invalidate a certificate-trust comparison.
        if phase["capabilities"].get("acceptInsecureCerts") is not False:
            raise RuntimeError("Driver did not confirm acceptInsecureCerts=false")
        driver.call("POST", session + "/timeouts", {"pageLoad": args.page_timeout * 1000})
        for index, url in enumerate(args.url or URLS, 1):
            result = {"requested_url": url, "started": utc()}
            phase["pages"].append(result)
            start = time.monotonic()
            print(f"\n  PAGE {index} OF {len(args.url or URLS)}\n  URL: {url}", flush=True)
            print(
                f"  Started: {result['started']}\n  Waiting up to {args.page_timeout} seconds for navigation...",
                flush=True,
            )
            command = curl_command(url, proxy_type, report)
            if command:
                print(
                    f"\n  Curl comparison command (run where the LT proxy is reachable):\n    {command}\n",
                    flush=True,
                )
            else:
                print(
                    "\n  Curl proxy command unavailable: no explicit global proxy endpoint was recorded.\n",
                    flush=True,
                )
            try:
                driver.call("POST", session + "/url", {"url": url})
                result["navigation"] = "completed"
            except PROBE_ERRORS as error:
                result["navigation"] = "error"
                result["error"] = str(error)
            result["navigation_seconds"] = round(time.monotonic() - start, 3)
            prefix = output / f"round-{round_number}-{label}-page-{index}"
            inspect_page(driver, session, result, prefix, adb)
            result["finished"] = utc()
            status = "COMPLETED" if result["navigation"] == "completed" else "FAILED"
            if result.get("error_markers"):
                status = "FAILED — browser error-page text detected"
            print(f"  {status} — navigation took {result['navigation_seconds']:.1f} seconds", flush=True)
            if result.get("error"):
                print(f"  Navigation error: {brief_error(result['error'])}", flush=True)
            print(
                "  Browser page errors: " + (", ".join(result.get("error_markers", [])) or "none detected"),
                flush=True,
            )
            for key, value in result.items():
                if key.endswith("_capture_error"):
                    print(f"  Evidence capture warning ({key}): {brief_error(value)}", flush=True)
            print(f"  Page evidence prefix: {prefix}\n  Finished: {result['finished']}\n", flush=True)
            write_json(output / "results.json", report)
    except PROBE_ERRORS as error:
        phase["setup_error"] = str(error)
        print(f"\n  PHASE ABORTED — setup/execution error: {brief_error(str(error))}", flush=True)
        print("  Unattempted pages provide no evidence about proxy or TLS behavior.\n", flush=True)
    finally:
        if session:
            try:
                driver.call("DELETE", session)
            except PROBE_ERRORS as error:
                phase["cleanup_error"] = str(error)
                print(f"\n  CLEANUP ERROR: {brief_error(str(error))}\n", flush=True)
        phase["finished"] = utc()
        write_json(output / "results.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", default=os.environ.get("DEVICE_SERIAL") or os.environ.get("ANDROID_SERIAL"))
    parser.add_argument("--package", default="org.mozilla.fenix")
    parser.add_argument("--activity", default="org.mozilla.fenix.IntentReceiverActivity")
    parser.add_argument("--geckodriver", help="Existing host binary; otherwise download the pinned CI driver")
    parser.add_argument("--geckodriver-url", default=DEFAULT_DRIVER)
    parser.add_argument(
        "--android-storage",
        choices=("auto", "app", "internal", "sdcard"),
        default="auto",
        help="Geckodriver profile storage; internal avoids sdcard ownership failures on rooted LT devices",
    )
    parser.add_argument("--apk-url", help="Optionally install/replace Fenix with this APK before checking")
    parser.add_argument("--ci-apk", action="store_true", help="Install the exact APK from comment 10's job")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--interval", type=float, default=60, help="Seconds between complete paired rounds")
    parser.add_argument("--page-timeout", type=int, default=45)
    parser.add_argument("--url", action="append", help="Override URLs (repeatable)")
    parser.add_argument("--output-dir", type=Path, default=Path("out/proxy-ab"))
    args = parser.parse_args()
    if args.rounds < 1 or args.interval < 0 or args.page_timeout < 1:
        parser.error("rounds/page-timeout must be positive; interval must be nonnegative")
    if args.ci_apk and args.apk_url:
        parser.error("Choose --ci-apk or --apk-url")
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=False)
    report = {
        "started": utc(),
        "task_id": os.environ.get("TASK_ID"),
        "requested_android_storage": args.android_storage,
        "rounds": args.rounds,
        "test_urls": args.url or URLS,
        "phases": [],
        "scope": "Page navigation/TLS check; not DNS correctness or playback performance",
    }
    write_json(output / "results.json", report)
    adb_start = None
    adb = None
    section(
        "LT ANDROID PROXY CHECK — WHAT THIS JOB DOES",
        f"Runs {args.rounds} rounds: system proxy -> direct -> system proxy, using fresh Fenix sessions.",
        "Compares page navigation on the Android device. Certificate validation stays enabled.",
        "Browser profile storage controls test setup, not network routing or report storage.",
        f"Profile storage requested: {args.android_storage}; results directory: {output}",
        "Curl commands are supplementary host-side checks; curl and Android Firefox may trust different CAs.",
        "Curl commands retain certificate validation. Do not add -k / --insecure.",
    )
    try:
        devices = run(["adb", "devices"]).stdout
        args.serial = select_serial(devices, args.serial)
        adb = ["adb", "-s", args.serial]
        report["serial"] = args.serial
        report["package"] = args.package
        report["device"] = {
            key: run(adb + ["shell", "getprop", key]).stdout.strip()
            for key in ["ro.product.model", "ro.build.version.release", "ro.build.fingerprint"]
        }
        # Read selected settings only; do not dump Wi-Fi credentials or change system proxy state.
        report["global_proxy_settings"] = {
            key: run(adb + ["shell", "settings", "get", "global", key]).stdout.strip()
            for key in ["http_proxy", "global_http_proxy_host", "global_http_proxy_port", "global_proxy_pac_url"]
        }
        report["proxy_settings_limit"] = "Global settings may omit per-Wi-Fi or vendor proxy configuration."
        section(
            "DEVICE AND RECORDED PROXY CONFIGURATION",
            f"Device: {args.serial}; model: {report['device']['ro.product.model']}; "
            f"Android: {report['device']['ro.build.version.release']}",
            "Global proxy settings: " + json.dumps(report["global_proxy_settings"]),
            "These settings identify a configured proxy; they do not prove which endpoint a request used.",
            report["proxy_settings_limit"],
        )
        adb_start = run(adb + ["shell", "date", "+%m-%d %H:%M:%S.000"]).stdout.strip()
        with tempfile.TemporaryDirectory(prefix="proxy-ab-") as scratch:
            scratch = Path(scratch)
            apk_url = DEFAULT_APK if args.ci_apk else args.apk_url
            if apk_url:
                report["apk"] = {"url": apk_url, "sha256": download(apk_url, scratch / "fenix.apk")}
                installed = run(adb + ["install", "-r", str(scratch / "fenix.apk")], timeout=180)
                report["apk"]["install_output"] = installed.stdout
                if "Success" not in installed.stdout:
                    raise RuntimeError("APK install did not report Success")
            if not run(adb + ["shell", "pm", "path", args.package]).stdout.strip().startswith("package:"):
                raise RuntimeError("Fenix not installed; supply --ci-apk or --apk-url")
            package_info = run(adb + ["shell", "dumpsys", "package", args.package]).stdout
            report["package_version"] = [
                line.strip() for line in package_info.splitlines() if "versionName=" in line or "versionCode=" in line
            ]
            driver_path = args.geckodriver
            if not driver_path:
                archive = scratch / "geckodriver.tar.gz"
                report["driver"] = {"url": args.geckodriver_url, "sha256": download(args.geckodriver_url, archive)}
                # Extract only the regular executable, without trusting archive paths or links.
                with tarfile.open(archive) as bundle:
                    member = next(item for item in bundle if Path(item.name).name == "geckodriver" and item.isfile())
                    driver_path = str(scratch / "geckodriver")
                    with bundle.extractfile(member) as source, open(driver_path, "wb") as target:
                        shutil.copyfileobj(source, target)
                Path(driver_path).chmod(0o755)
            report["driver_version"] = run([driver_path, "--version"]).stdout
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            with (output / "geckodriver.log").open("w") as log:
                driver_command = [driver_path, "--host", "127.0.0.1", "--port", str(port), "--log", "debug"]
                if args.android_storage != "auto":
                    # The pinned driver still supports this deprecated flag. LT's
                    # rooted A55 fails transferring profiles to its sdcard mount.
                    driver_command += ["--android-storage", args.android_storage]
                report["driver_command"] = driver_command
                write_json(output / "results.json", report)
                process = subprocess.Popen(
                    driver_command,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                driver = Driver(f"http://127.0.0.1:{port}", args.page_timeout + 30)
                try:
                    for _ in range(100):
                        if process.poll() is not None:
                            raise RuntimeError("geckodriver exited; see geckodriver.log")
                        try:
                            if driver.call("GET", "/status").get("ready"):
                                break
                        except (OSError, urllib.error.URLError):
                            pass
                        time.sleep(0.1)
                    else:
                        raise RuntimeError("geckodriver did not become ready")
                    for number in range(1, args.rounds + 1):
                        for label, proxy_type in PHASES:
                            probe_phase(driver, args, adb, output, number, label, proxy_type, report)
                        if number < args.rounds:
                            print(
                                f"\nRound {number} finished. Waiting {args.interval:g} seconds before the next round.\n",
                                flush=True,
                            )
                            time.sleep(args.interval)
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
    except PROBE_ERRORS as error:
        report["fatal_error"] = str(error)
        print(f"{utc()} Fatal: {error}", flush=True)
    finally:
        if adb and adb_start:
            try:
                logs = run(adb + ["logcat", "-d", "-v", "threadtime", "-T", adb_start], timeout=30).stdout
                selected = [
                    line
                    for line in logs.splitlines()
                    if re.search(
                        r"SEC_ERROR|SSL_ERROR|PKIX|CERT_|certificat|proxy|certerror|neterror",
                        line,
                        re.IGNORECASE,
                    )
                ]
                (output / "device-network-errors.log").write_text("\n".join(selected) + "\n")
            except PROBE_ERRORS as error:
                report["logcat_error"] = str(error)
        report["finished"] = utc()
        write_json(output / "results.json", report)
    setup_failed = report.get("fatal_error") or any(
        phase.get("setup_error") or phase.get("cleanup_error") for phase in report["phases"]
    )
    # Navigation failures are observations, not broken diagnostic infrastructure.
    print_summary(report, output)
    return 2 if setup_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
