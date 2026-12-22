# LT proxy TLS chain debug (bug 2039991)

Reads the selected Android device's current global HTTP proxy using ADB, then
runs host OpenSSL against the DNS and YTP test hostnames. No APK installation,
browser launch, device settings changes, or fleet configuration changes.

For each site, capture the chain through the proxy and directly. Each path has
two connections: non-aborting chain collection and strict certificate checking
with `-verify_return_error`. The collection transcript may contain verification
failures even if its process exits 0; only the strict result is summarized as
verified, and only when there is a certificate, exit 0, no timeout, and an
explicit `Verify return code: 0 (ok)`. Trust/connection failures are observations,
not failures of the diagnostic task itself.

Full transcripts, each presented PEM certificate, subject/issuer, validity dates,
SHA-256 fingerprints and incremental results.json are saved under
`public/out/proxy-tls`. Output also prints the exact commands and a final
proxy/direct comparison. The openssl version and trust-related environment
paths are recorded. Default CA locations are those of host OpenSSL; no CA
bundle is installed or modified. Missing explicit global proxy settings stop
the diagnostic rather than guessing a proxy or executing a direct-only check.

Preview from worker_health:

```sh
pipenv run python create_tc_task.py \
  --queue proj-autophone/gecko-t-lambda-test-1 --count 1 \
  --script-file ct_scripts/android_proxy_tls_debug.py \
  --command-timeout 600 --dry-run
```

Submit only with approval; replace `--dry-run` with `--wait --output log`.
The eight connections have a 30-second timeout each. `--script-args '--timeout 60'`
can increase it, but the overall task limit must still allow for setup and
certificate extraction. Pool submission does not select a particular device.

Interpret results as host OpenSSL behavior, not proof of Android Firefox's
certificate decision. A different chain/leaf may reflect interception or
ordinary CDN/rotation differences. A missing root in the sent chain is normal;
servers normally supply leaf/intermediates. Collection and strict verification
use separate connections, so check their fingerprints before treating them as
the same certificate sample. The script does not enable certificate exceptions,
alter trust stores, authenticate to a proxy, or fetch browser subresources.

Local tests: `pipenv run python tests/test_android_proxy_tls_debug.py`.
