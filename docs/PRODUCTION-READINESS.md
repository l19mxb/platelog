# PlateLog production readiness review

**15 December 2026** · Supported deployment: offline Windows Server, direct trusted HTTPS and authenticated camera intake.

This review covers application code, startup defaults, deployment/recovery scripts and package contents. It is an engineering review, not an independent SOC 2 attestation. The same release is intended for acceptance and production; site configuration and commissioning determine its operational use.

## Code and deployment changes

| Area | Release control |
| --- | --- |
| Runtime libraries | Approved **CPython 3.15.3 x64**, with **SQLite 3.53.4** and **OpenSSL 3.5.10**. Official installer hash/signature and portable runtime provenance checked; approved runtime verified before startup. |
| Administrator access | Setup requires a unique **14+ character** password. No default or one-time Admin password in the supported deployment. Existing approved recovery media retain compatibility. |
| Operator access | Staff sign-in is required. Separate Operator accounts and Admin authority; production-marked data cannot silently return to weaker legacy entry-point defaults. |
| Commissioning | Admin-only Tester gate defaults **Off**. Disabling rejects new/replayed writes, holds pending Tester actions and preserves the pairing. Explicitly authorised actions already dispatched cannot be undone. |
| Camera authentication | HTTPS only on the supported listener; per-source Basic credentials. Anonymous camera modes are rejected. Camera and staff ports must differ. |
| Resource limits | **8** active camera requests; **2 s** credential wait; **30 s / 13 MiB** body bounds; **64 / 16** staff/camera HTTP concurrency. Overload/expired bodies fail explicitly before persistence. |
| Listener failures | Either HTTPS listener stopping unexpectedly stops the sibling and fails the process so the supervisor can restart it. |
| Startup identity | Explicit Windows Task Scheduler helper under **Local Service**, one instance, bounded failure restarts. Actual startup validates the configured identity and rejects an administrative token. |
| Recovery compatibility | Approved installer hash is bound to the package's Python reference. A new package cannot silently register an older incompatible runtime. Fresh-target restore preserves recovery hold. |
| Deployment surface | Canonical **run** command, production package/path names, empty initial log and current deployment guides. Optional developer commands are separate from the deployment package. Historical evidence is not relabelled as current acceptance. |

Request limits bound application work; they do not replace source firewall restrictions or protect against every pre-HTTP/TLS network attack. A successful database health probe does not prove camera freshness, disk capacity, job success or alert delivery.

## Release validation

The exact software candidate completed **590 tests / 0 failures / 0 errors / 0 skips** on offline Windows Server 2025 with **CPython 3.15.3 x64, SQLite 3.53.4 and OpenSSL 3.5.10**. Canonical fresh setup and Local Service startup passed. Separate continuation checks verified trusted HTTPS, six synthetic photo passages, both Excel variants, scheduled archiving, a full backup and searchable fresh-target recovery in recovery hold. These used isolated ports **24443/28766** on the existing OS.

The [dated validation record](validation/windows-server-production-2026-12-15.json) preserves the original test-observer and worksheet-checker holds and explains their independent review/correction. The suite, setup, imports and camera events were not replayed to replace that evidence. Final documentation packaging retains the tested application, setup, tests, examples and dependencies byte for byte; it has no separate native rerun.

The 15 December dependency review matched all **16** pinned wheel hashes to version-specific PyPI metadata. The checked PyPI fields and exact-version OSV batch listed no advisories at review time. These feed results do not establish absence of vulnerabilities.

Official runtime references: [Python 3.15.3](https://www.python.org/downloads/release/python-3153/), [Windows x64 runtime SBOM](https://www.python.org/ftp/python/3.15.3/python-3.15.3-amd64.exe.spdx.json), [OpenSSL 3.5 maintenance notes](https://openssl-library.org/news/openssl-3.5-notes/).

## Site acceptance before operational use

1. **Platform and ownership:** supported/licensed Windows, patch/change owners, approved runtime/package/checksums, incident escalation and recovery objectives.
2. **Network and TLS:** actual source/destination firewall scopes, internal DNS, managed client/camera trust, certificate renewal and internal time synchronisation. No public internet connection is required by PlateLog.
3. **Identity and data:** approved users/posts and password custody; access to Name/PSF/photos/exports; retention and disposal. Shared post accounts identify the post, not automatically the human operator or Windows session. SSO/MFA are not provided by the local account model.
4. **Storage and recovery:** service-context report/share tests, free-space monitoring, scheduled-job evidence, an independently retained backup checksum, encryption and a restore drill. Recovery ZIPs contain sensitive records, secrets and private keys; PlateLog does not encrypt them.
5. **Devices and alerts:** witness a real Axis crossing and replay, verify time/photo/direction, and separately witness any physical relay/email effect. Keep actions Off or Log only until commissioned. Disable commissioning intake afterwards.
6. **Operations:** prove startup after reboot, agreed concurrent workload, list freshness, camera-read monitoring and outage/manual procedures. Retain the matching previous package and backup for rollback.

These are deployment acceptance controls, not automatic results of installing the application. Use the [hardening guide](HARDENING.md) and [IT commands](../IT-COMMANDS.md) to record them. Earlier security and validation reports remain dated evidence in the source repository.
