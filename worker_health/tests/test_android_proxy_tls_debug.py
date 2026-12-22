import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "probe",
    Path(__file__).resolve().parents[1] / "ct_scripts" / "android_proxy_tls_debug.py",
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class TLSProbeTests(unittest.TestCase):
    def test_verification_requires_certificate_success_and_successful_process(self):
        result = {
            "timed_out": False,
            "returncode": 0,
            "output": "-----BEGIN CERTIFICATE-----\nVerify return code: 0 (ok)",
        }
        self.assertEqual(probe.verdict(result), "VERIFIED by host OpenSSL")
        for changed in [
            dict(result, returncode=1),
            dict(result, timed_out=True),
            dict(result, output="Verify return code: 0 (ok)"),
            dict(result, output="Verify return code: 20 (unable to get local issuer certificate)"),
        ]:
            self.assertNotEqual(probe.verdict(changed), "VERIFIED by host OpenSSL")

    def test_no_verification_bypass_in_either_capture_or_strict_command(self):
        capture = probe.tls_command("openssl", "example.org", "10.1.2.3:1234", False)
        strict = probe.tls_command("openssl", "example.org", "10.1.2.3:1234", True)
        self.assertIn("-showcerts", capture)
        self.assertIn("-verify_hostname", capture)
        self.assertNotIn("-verify_return_error", capture)
        self.assertEqual(strict, capture + ["-verify_return_error"])
        self.assertNotIn("-proxy", probe.tls_command("openssl", "example.org", None, True))

    def test_proxy_selection_and_invalid_or_absent_settings(self):
        self.assertEqual(probe.proxy_endpoint({"http_proxy": "10.1.2.3:1234"}), "10.1.2.3:1234")
        self.assertEqual(
            probe.proxy_endpoint(
                {"http_proxy": "null", "global_http_proxy_host": "10.1.2.3", "global_http_proxy_port": "1234"},
            ),
            "10.1.2.3:1234",
        )
        for settings in [
            {},
            {"http_proxy": ":0"},
            {"http_proxy": "http://10.1.2.3:1234"},
            {"http_proxy": "10.1.2.3:99999"},
        ]:
            with self.assertRaises(RuntimeError):
                probe.proxy_endpoint(settings)

    def test_device_selection_never_chooses_an_arbitrary_device(self):
        devices = "List of devices attached\na\tdevice\nb\tdevice\nc\toffline\n"
        self.assertEqual(probe.select_serial(devices, "b"), "b")
        for serial in (None, "c", "missing"):
            with self.assertRaises(RuntimeError):
                probe.select_serial(devices, serial)


if __name__ == "__main__":
    unittest.main()
