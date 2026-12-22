#!/usr/bin/env python3
"""Read an Android device's proxy and compare host OpenSSL TLS chains; stdlib only."""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import ssl
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

HOSTS = ["mozilla-necko.github.io", "prod.youtube-test.prod.webservices.mozgcp.net"]
PEM_PATTERN = r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----"


def utc():
    return datetime.now(timezone.utc).isoformat()


def section(title, *lines):
    print("\n" + "=" * 76 + "\n" + title + "\n" + "=" * 76, flush=True)
    for line in lines:
        print(line, flush=True)
    print(flush=True)


def persist(output, report):
    temporary = output / "results.tmp"
    temporary.write_text(json.dumps(report, indent=2) + "\n")
    temporary.replace(output / "results.json")


def execute(command, timeout, input_text=""):
    start = time.monotonic()
    started = utc()
    try:
        result = subprocess.run(
            command,
            input=input_text,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
        text = result.stdout
        returncode = result.returncode
        timed_out = False
    except subprocess.TimeoutExpired as error:
        text = error.stdout or ""
        if isinstance(text, bytes):
            text = text.decode(errors="replace")
        returncode = None
        timed_out = True
    return {
        "command": command,
        "started": started,
        "returncode": returncode,
        "timed_out": timed_out,
        "seconds": round(time.monotonic() - start, 3),
        "output": text,
    }


def read_adb(adb, *arguments):
    result = execute(adb + list(arguments), 15)
    if result["timed_out"] or result["returncode"] != 0:
        raise RuntimeError(f"ADB inspection failed: {shlex.join(arguments)}: {result['output']}")
    return result["output"].strip()


def select_serial(text, requested):
    online = [line.split()[0] for line in text.splitlines() if line.endswith("\tdevice")]
    if requested and requested in online:
        return requested
    if not requested and len(online) == 1:
        return online[0]
    raise RuntimeError(f"Cannot select online device {requested!r}; available: {online}")


def proxy_endpoint(settings):
    endpoint = settings.get("http_proxy", "")
    if endpoint in ("", "null", ":0"):
        host = settings.get("global_http_proxy_host", "")
        port = settings.get("global_http_proxy_port", "")
        if host in ("", "null") or port in ("", "null", "0"):
            raise RuntimeError("No explicit global proxy endpoint found; Wi-Fi/PAC configuration may differ")
        endpoint = f"{host}:{port}"
    # s_client expects an HTTP CONNECT endpoint expressed as host:port, not a URL.
    host, separator, port = endpoint.rpartition(":")
    if not separator or not host or "://" in host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise RuntimeError(f"Unsupported proxy endpoint: {endpoint!r}")
    return endpoint


def tls_command(openssl, host, proxy, strict):
    command = [openssl, "s_client"]
    if proxy:
        command += ["-proxy", proxy]
    command += ["-connect", host + ":443", "-servername", host, "-verify_hostname", host, "-showcerts", "-no_ign_eof"]
    if strict:
        command.append("-verify_return_error")
    return command


def verdict(result):
    if result["timed_out"]:
        return "TIMEOUT — no verification conclusion"
    if (
        result["returncode"] == 0
        and "-----BEGIN CERTIFICATE-----" in result["output"]
        and re.search(r"Verify return code: 0 \(ok\)", result["output"])
    ):
        return "VERIFIED by host OpenSSL"
    return "NOT VERIFIED — inspect transcript (TLS trust, connection, or protocol failure)"


def extract_chain(openssl, transcript, prefix):
    certificates = []
    for number, pem in enumerate(re.findall(PEM_PATTERN, transcript, re.DOTALL), 1):
        path = Path(f"{prefix}-cert-{number}.pem")
        path.write_text(pem + "\n")
        der = ssl.PEM_cert_to_DER_cert(pem)
        details = execute(
            [openssl, "x509", "-noout", "-subject", "-issuer", "-dates", "-fingerprint", "-sha256"],
            10,
            pem,
        )
        Path(f"{prefix}-cert-{number}.txt").write_text(details["output"])
        certificates.append(
            {
                "file": str(path),
                "sha256": hashlib.sha256(der).hexdigest(),
                "details": details["output"],
                "details_returncode": details["returncode"],
            },
        )
    return certificates


def probe(openssl, host, proxy, timeout, output):
    mode = "proxy" if proxy else "direct"
    section(
        f"SITE: {host} — {mode.upper()}",
        f"HTTP CONNECT proxy: {proxy}" if proxy else "Connect directly; s_client does not use HTTP(S)_PROXY env vars.",
    )
    observation = {"host": host, "mode": mode, "proxy": proxy}
    for name, strict in [("chain", False), ("strict", True)]:
        command = tls_command(openssl, host, proxy, strict)
        print(
            "\n"
            + (
                "CAPTURE PRESENTED CHAIN (collect errors; may continue after validation failures)"
                if not strict
                else "STRICT VERIFICATION (abort on certificate validation failure)"
            ),
            flush=True,
        )
        print("  " + shlex.join(command) + " </dev/null", flush=True)
        result = execute(command, timeout)
        prefix = output / f"{host}-{mode}-{name}"
        Path(f"{prefix}.log").write_text(result["output"])
        result["transcript"] = str(prefix) + ".log"
        result["certificates"] = extract_chain(openssl, result["output"], prefix)
        result["verification_lines"] = [
            line.strip()
            for line in result["output"].splitlines()
            if re.search(
                r"verify error|Verification error|Verify return code|"
                r"verify return:|CONNECT|errno=|error:",
                line,
                re.IGNORECASE,
            )
        ]
        print(f"\n  Duration: {result['seconds']}s; process exit: {result['returncode']}", flush=True)
        print(f"  Certificates presented: {len(result['certificates'])}", flush=True)
        for index, certificate in enumerate(result["certificates"], 1):
            print(f"\n  Certificate {index}:\n{certificate['details'].rstrip()}", flush=True)
        print("\n  Validation/connection diagnostics:", flush=True)
        for line in result["verification_lines"]:
            print("    " + line, flush=True)
        if not result["verification_lines"]:
            print("    No verification result found; inspect the full transcript.", flush=True)
        print(f"  Full transcript: {result['transcript']}", flush=True)
        if strict:
            result["verdict"] = verdict(result)
            print("  " + result["verdict"], flush=True)
        # Raw output is in the transcript artifact, not duplicated in JSON.
        result.pop("output")
        observation[name] = result
    return observation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", default=os.environ.get("DEVICE_SERIAL") or os.environ.get("ANDROID_SERIAL"))
    parser.add_argument("--timeout", type=int, default=30, help="Seconds per OpenSSL connection")
    parser.add_argument("--output-dir", type=Path, default=Path("out/proxy-tls"))
    args = parser.parse_args()
    if not 1 <= args.timeout <= 60:
        parser.error("--timeout must be between 1 and 60")
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=False)
    report = {"started": utc(), "task_id": os.environ.get("TASK_ID"), "observations": []}
    persist(output, report)
    section(
        "LT PROXY CERTIFICATE-CHAIN DIAGNOSTIC",
        "Reads Android's proxy settings; runs OpenSSL on the task host/container.",
        "Checks both test sites through that endpoint and directly. No device settings or APKs are changed.",
        "Host OpenSSL trust differs from Android Firefox: this is supporting evidence, not a browser reproduction.",
        "Each path uses two separate connections: collect the chain, then enforce certificate validation.",
    )
    try:
        openssl = shutil.which("openssl")
        if not openssl:
            raise RuntimeError("openssl is not installed on the task host")
        version = execute([openssl, "version", "-a"], 10)
        report["openssl_version"] = version["output"]
        report["trust_environment"] = {
            key: os.environ.get(key) for key in ("SSL_CERT_FILE", "SSL_CERT_DIR", "OPENSSL_CONF")
        }
        help_result = execute([openssl, "s_client", "-help"], 10)
        for flag in ("-proxy", "-verify_hostname", "-verify_return_error", "-no_ign_eof"):
            if flag not in help_result["output"]:
                raise RuntimeError(f"Host OpenSSL does not advertise required option {flag}")
        devices = read_adb(["adb"], "devices")
        serial = select_serial(devices, args.serial)
        adb = ["adb", "-s", serial]
        report["serial"] = serial
        report["device"] = {
            key: read_adb(adb, "shell", "getprop", key) for key in ("ro.product.model", "ro.build.version.release")
        }
        settings = {
            key: read_adb(adb, "shell", "settings", "get", "global", key)
            for key in ("http_proxy", "global_http_proxy_host", "global_http_proxy_port", "global_proxy_pac_url")
        }
        report["global_proxy_settings"] = settings
        proxy = proxy_endpoint(settings)
        report["proxy"] = proxy
        section(
            "RECORDED CONFIGURATION",
            f"Device: {serial}; {report['device']}",
            f"Current device proxy: {proxy}",
            version["output"].strip(),
            "Trust-related host environment: " + json.dumps(report["trust_environment"]),
        )
        persist(output, report)
        for host in HOSTS:
            for endpoint in (proxy, None):
                report["observations"].append(probe(openssl, host, endpoint, args.timeout, output))
                persist(output, report)
        section("FINAL COMPARISON — HOST OPENSSL RESULTS")
        for host in HOSTS:
            modes = {row["mode"]: row for row in report["observations"] if row["host"] == host}
            print(f"\n{host}", flush=True)
            for mode in ("proxy", "direct"):
                print(f"  {mode.upper():<8} {modes[mode]['strict']['verdict']}", flush=True)
            chains = {
                mode: [cert["sha256"] for cert in modes[mode]["chain"]["certificates"]] for mode in ("proxy", "direct")
            }
            if all(chains.values()):
                print(
                    "  Presented leaf certificate: "
                    + ("SAME" if chains["proxy"][0] == chains["direct"][0] else "DIFFERENT"),
                    flush=True,
                )
                print(
                    "  Presented chain fingerprints/order: "
                    + ("SAME" if chains["proxy"] == chains["direct"] else "DIFFERENT"),
                    flush=True,
                )
            else:
                print("  Cannot compare chains: at least one path returned no parseable certificates.", flush=True)
        print("\nDifferent certificates alone do not prove interception (CDN/rotation can also differ).", flush=True)
        print("A missing root in the presented chain is normal; servers generally send leaf/intermediates.", flush=True)
        print("Review issuer names, validation errors and the direct control together.", flush=True)
        print(
            "Chain capture and strict verification use separate connections; compare their fingerprints too.",
            flush=True,
        )
    except (OSError, RuntimeError, ValueError) as error:
        report["fatal_error"] = str(error)
        print(f"\nDIAGNOSTIC SETUP/EXECUTION ERROR: {error}", flush=True)
    finally:
        report["finished"] = utc()
        persist(output, report)
        section(
            "ARTIFACTS",
            str(output / "results.json"),
            "*.log — full s_client transcripts; *-cert-N.pem / .txt — presented certificates and details.",
            "Exit 0 means data collection completed, including observed TLS/connection failures.",
            "Exit 2 means diagnostic setup/execution failed. No conclusion about Firefox trust follows from task status.",
        )
    return 2 if report.get("fatal_error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
