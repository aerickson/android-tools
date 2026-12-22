import contextlib
import importlib.util
import io
import shlex
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location(
    "probe",
    Path(__file__).resolve().parents[1] / "ct_scripts" / "android_proxy_ab_check.py",
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class FakeDriver:
    def __init__(self, insecure=False):
        self.calls = []
        self.insecure = insecure

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == "/session":
            return {"sessionId": "test", "capabilities": {"acceptInsecureCerts": self.insecure}}
        if method == "POST" and path.endswith("/url"):
            raise probe.WebDriverError("SEC_ERROR_UNKNOWN_ISSUER")
        if path.endswith("/source"):
            return "<html>about:certerror SEC_ERROR_UNKNOWN_ISSUER</html>"
        if path.endswith("/screenshot"):
            return "aW1hZ2U="
        return "about:certerror"


class ProbeTests(unittest.TestCase):
    def test_selects_only_requested_online_device(self):
        devices = "List of devices attached\na\tdevice\nb\tdevice\nc\toffline\n"
        self.assertEqual(probe.select_serial(devices, "b"), "b")
        with self.assertRaises(RuntimeError):
            probe.select_serial(devices)
        with self.assertRaises(RuntimeError):
            probe.select_serial(devices, "c")

    def test_navigation_failure_keeps_pair_and_cleans_sessions(self):
        driver = FakeDriver()
        report = {"phases": []}
        args = SimpleNamespace(
            package="org.mozilla.fenix",
            serial="a",
            activity="activity",
            page_timeout=1,
            rounds=1,
            url=["https://example.org"],
        )
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            for label, proxy_type in probe.PHASES:
                probe.probe_phase(driver, args, [], output, 1, label, proxy_type, report)
            self.assertEqual(len(list(output.glob("*.png"))), 3)
            self.assertTrue((output / "results.json").is_file())
        requests = [
            body["capabilities"]["alwaysMatch"]
            for method, path, body in driver.calls
            if method == "POST" and path == "/session"
        ]
        self.assertEqual([r["moz:firefoxOptions"]["prefs"]["network.proxy.type"] for r in requests], [5, 0, 5])
        self.assertTrue(all(r["acceptInsecureCerts"] is False for r in requests))
        self.assertEqual(sum(method == "DELETE" for method, _, _ in driver.calls), 3)
        for phase in report["phases"]:
            self.assertEqual(phase["pages"][0]["navigation"], "error")
            self.assertIn("SEC_ERROR_UNKNOWN_ISSUER", phase["pages"][0]["error_markers"])

    def test_rejects_insecure_driver_before_navigation(self):
        driver = FakeDriver(insecure=True)
        report = {"phases": []}
        args = SimpleNamespace(package="org.mozilla.fenix", serial="a", activity="activity", rounds=1)
        with tempfile.TemporaryDirectory() as directory:
            probe.probe_phase(driver, args, [], Path(directory), 1, "direct", 0, report)
        self.assertIn("acceptInsecureCerts=false", report["phases"][0]["setup_error"])
        self.assertFalse(any(path.endswith("/url") for _, path, _ in driver.calls))
        self.assertEqual(driver.calls[-1][0], "DELETE")

    def test_curl_commands_preserve_url_and_disable_ambient_proxy(self):
        report = {"global_proxy_settings": {"http_proxy": "10.146.2.55:25044"}}
        url = "https://example.org/?one=1&two='quoted'"
        proxied = shlex.split(probe.curl_command(url, 5, report))
        direct = shlex.split(probe.curl_command(url, 0, report))
        self.assertEqual(proxied[-1], url)
        self.assertEqual(proxied[proxied.index("--proxy") + 1], "http://10.146.2.55:25044")
        self.assertEqual(proxied[proxied.index("--noproxy") + 1], "")
        self.assertEqual(direct[direct.index("--noproxy") + 1], "*")
        self.assertNotIn("--proxy", direct)
        self.assertNotIn("-k", proxied)
        self.assertIsNone(probe.curl_command(url, 5, {}))

    def test_summary_does_not_treat_setup_failure_as_proxy_failure(self):
        report = {
            "rounds": 1,
            "test_urls": ["https://example.org"],
            "phases": [
                {"requested_proxy_type": mode, "pages": [], "setup_error": "adb failed"} for _, mode in probe.PHASES
            ],
        }
        with contextlib.redirect_stdout(io.StringIO()) as capture:
            probe.print_summary(report, Path("out"))
        self.assertIn("Results are mixed or incomplete", capture.getvalue())
        self.assertNotIn("This supports a proxy-path problem", capture.getvalue())
        self.assertIn("Browser setup errors: 3", capture.getvalue())

    def test_summary_reports_paired_failure_and_direct_success(self):
        report = {
            "rounds": 1,
            "test_urls": ["https://example.org"],
            "phases": [
                {
                    "requested_proxy_type": mode,
                    "pages": [
                        {
                            "navigation": "completed" if mode == 0 else "error",
                            "error_markers": [] if mode == 0 else ["Secure Connection Failed"],
                        },
                    ],
                }
                for _, mode in probe.PHASES
            ],
        }
        with contextlib.redirect_stdout(io.StringIO()) as capture:
            probe.print_summary(report, Path("out"))
        self.assertIn("All direct loads completed; all system-proxy loads failed", capture.getvalue())


if __name__ == "__main__":
    unittest.main()
