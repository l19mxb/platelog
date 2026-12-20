# PlateLog production readiness review

**15 December 2026 release review; functional addenda 16–18 December 2026** · Supported deployment: offline Windows Server, direct trusted HTTPS and authenticated camera intake.

This review covers application code, startup defaults, deployment/recovery scripts and package contents. It is an engineering review, not an independent SOC 2 attestation. The same release is intended for acceptance and production; site configuration and commissioning determine its operational use.

## Code and deployment changes

| Area | Release control |
| --- | --- |
| Runtime libraries | Approved **CPython 3.15.3 x64**, with **SQLite 3.53.4** and **OpenSSL 3.5.10**. Official installer hash/signature and portable runtime provenance checked; approved runtime verified before startup. |
| Administrator access | Setup requires a unique **14+ character** password. No default or one-time Admin password in the supported deployment. Existing approved recovery media retain compatibility. |
| Operator access | Fresh deployments require staff sign-in. Admin can explicitly make it optional, including when named User accounts exist; the saved choice survives restart without changing accounts or passwords. Admin authority remains separate and authenticated. |
| Team authorisation | Admin-managed Team assignments grant Site Registered even for imported No or missing records, independently of CSV replacement. Imported cardholders and previous status-at-read history remain. Blacklist priority suppresses ordinary site-status rule actions. |
| REGSTAT kiosks | Separate opt-in screen and access policy for each configured camera. Disabled by default; sign-in is optional by default when enabled. Public screens expose latest registration, Name and PSF; protected screens require a valid user/Admin session independently of main Plate log policy. |
| Activity views | Paginated latest 100 matches, relative-time search and bounded CSV export. Routine delivery nonmatches are hidden without changing stored decisions or rule execution. These local records do not establish individual Windows identity or immutable audit custody. |
| Commissioning | Admin-only Tester gate defaults **Off**. Disabling rejects new/replayed writes, holds pending Tester actions and preserves the pairing. Explicitly authorised actions already dispatched cannot be undone. |
| Camera authentication | HTTPS only on the supported listener; per-source Basic credentials. Anonymous camera modes are rejected. Camera and staff ports must differ. |
| Camera removal | Confirmation and CSRF protection; retain historic reads/photos, disable the source-specific rule and hold pending source actions. Revisions reject requests authenticated before a removal or reconfiguration. |
| VAPIX passwords | Masked Admin entry and Windows DPAPI machine-scope protection in the restricted database. Blank edits retain the credential; legacy environment references remain supported. A full protected recovery backup carries referenced secret values for rebuilds. |
| Archive visibility | Authenticated progress by phase, automatic status polling and explicit unknown totals. Storage uses decimal GB; archived files remain grouped by calendar quarter. |
| Resource limits | **8** active camera requests; **2 s** credential wait; **30 s / 13 MiB** body bounds; **64 / 16** staff/camera HTTP concurrency. Overload/expired bodies fail explicitly before persistence. |
| Listener failures | Either HTTPS listener stopping unexpectedly stops the sibling and fails the process so the supervisor can restart it. |
| Startup identity | Explicit Windows Task Scheduler helper under **Local Service**, one instance, bounded failure restarts. Actual startup validates the configured identity and rejects an administrative token. |
| Recovery compatibility | Approved installer hash is bound to the package's Python reference. A new package cannot silently register an older incompatible runtime. Fresh-target restore preserves recovery hold. |
| Deployment surface | Canonical **run** command, production package/path names, empty initial log and current deployment guides. Optional developer commands are separate from the deployment package. Historical evidence is not relabelled as current acceptance. |

Request limits bound application work; they do not replace source firewall restrictions or protect against every pre-HTTP/TLS network attack. A successful database health probe does not prove camera freshness, disk capacity, job success or alert delivery.

## Release validation

The 18 December `26b3b81` / `d5b57f9e` offline package passed **871 native Windows tests** on Windows 11. The exact ZIP also passed fresh setup and launcher verification on an isolated Windows Server 2025 guest. After a real reboot at simulated scheduler times, backup waited for the archive and published one verified recovery ZIP. The Server test covered staged runtime setup and the scheduler workflow. [Windows 11 validation](validation/windows-native-archive-before-backup-2026-12-18.json) · [Windows Server validation](validation/windows-server-archive-before-backup-2026-12-18.json) · [18 December SOC 2 readiness assessment](SOC2-READINESS-2026-12-18.md)

The earlier `0c7e2b1` / `bfb603b9` offline package passed **864 native Windows tests**, zero failures/errors/skips/unraisables, on the existing Windows 11 host. The [matching release record](validation/windows-native-status-polling-2026-12-18.json) includes the unchanged ten-session HTTPS workload over the two-million-pass metadata fixture: **37,857 requests**, zero unexpected errors/timeouts and zero skipped refreshes. All observed row/status p95 timings were below five seconds. The status query compares two indexed arrival candidates in one snapshot, without a migration or cache. These are native-host and isolated HTTP observations, not target-site Windows Server, LAN/browser or background-job overlap acceptance.

The earlier `bf51fec` / `4607dacd` offline package passed **859 native Windows tests**, zero failures/errors/skips, in about 8.1 minutes on an existing Windows 11 host. Its 100,000 and two-million-pass/photo recovery checks passed backup, shipped native restore, independent comparisons and recovered-function checks. The [native backup record](validation/windows-native-backup-scale-2026-12-17.json) retains that version's methods, exceptions and scope. The status-query update did not repeat full-count recovery. Representative photo-volume throughput and target-site Windows Server acceptance remain required.

The [17 December Team registration validation](validation/windows-server-production-team-registration-2026-12-17.json) retains historical Windows Server evidence for software commit **6fcce172cc418787de4cf44202a8a8465099ea06**, exact ZIP SHA-256 `248b7d08d3d3fd6cf37191b2ce8bb73dbcc4e7641fdf9112582e50d213c05909`, **798 tests / 0 failures / 0 errors / 0 skips**. Its existing-server update preserved all 31 existing tables at the held boundary and passed normal startup, trusted UI, fresh Team-registered reads and HTTPS postflight. Team authorisation and report overrides are functional changes; this addendum is not a new SOC 2 assessment, advisory-feed review, physical-device acceptance or full-current-data restore. The documentation-only follow-up does not rebuild or retest the unchanged software ZIP; the published documentation commit can differ from the tested software commit. Target-site acceptance remains required.

The 16 December configuration addendum documents optional main-page access, camera-specific REGSTAT screens and activity/discovery controls. It is not a new SOC 2 assessment, dependency-advisory review or physical-device acceptance. The dated native results below apply to their named package; use a validation receipt matching the exact package containing the newer interfaces.

The exact administration-release candidate completed **638 tests / 0 failures / 0 errors / 0 skips** on the existing offline Windows Server 2025 OS with **CPython 3.15.3 x64, SQLite 3.53.4 and OpenSSL 3.5.10**. The packaged suite covers the camera-removal, credential-custody and archive-progress changes within its fixture scopes.

A separate fresh-target acceptance check verified canonical setup and Local Service startup, saving a VAPIX password through Admin, keeping it on a blank edit, original service-context credential resolution for a full recovery backup, and the restored rule and matching protected referenced secret component. Camera intake and commissioning Tester remained **Off**; the focused check created **zero camera passages/photos** and requested no VAPIX or SMTP action. It used the existing OS and an isolated staff HTTPS port, not a fresh OS installation or a default-port 443 test. Restored-service credential resolution or delivery was not directly exercised.

The [15 December validation record](validation/windows-server-production-admin-2026-12-15.json) identifies that exact candidate and evidence. The [earlier 590-test record](validation/windows-server-production-2026-12-15.json) retains its own photo, export, archive and recovery scopes and its disclosed observer/checker continuations. Those workflow checks were not repeated by the focused 638-test acceptance. Neither historical receipt is acceptance of later code.

This restore used a fresh target on the same Windows installation. It does not establish a new-host/OS recovery or transfer of Windows DPAPI machine keys. Unit fixtures cover the recovery-secret fallback; IT still needs its own rebuild drill with the complete protected recovery ZIP. The 15 December documentation-only package was checked for protected-member identity to its native-tested candidate and had no separate native rerun.

The 15 December dependency review matched all **16** pinned wheel hashes to version-specific PyPI metadata. The checked PyPI fields and exact-version OSV batch listed no advisories at review time. These feed results do not establish absence of vulnerabilities and were not refreshed for the interface addendum.

Official runtime references: [Python 3.15.3](https://www.python.org/downloads/release/python-3153/), [Windows x64 runtime SBOM](https://www.python.org/ftp/python/3.15.3/python-3.15.3-amd64.exe.spdx.json), [OpenSSL 3.5 maintenance notes](https://openssl-library.org/news/openssl-3.5-notes/).

**Live performance baseline, 18 December 2026, before the status-query update:** the [ten-session HTTPS benchmark](PERFORMANCE.md#main-live-http-load-18-december-2026) passed functional, intake, replay, export and integrity checks over the 90-day live partition within two million retained records. The five-second assessment target was not met for clock/last-read status polling and full-plate search with ten searchers. The current query bounds the latest-read lookup to two indexed candidates without a migration. Use the matching release validation for its measured results; Windows 11 loopback results do not establish target-server or full-history capacity.

## Site acceptance before operational use

1. **Platform and ownership:** supported/licensed Windows, patch/change owners, approved runtime/package/checksums, incident escalation and recovery objectives.
2. **Network and TLS:** actual source/destination firewall scopes, internal DNS, managed client/camera trust, certificate renewal and internal time synchronisation. No public internet connection is required by PlateLog.
3. **Identity and data:** approve main Plate log access and each REGSTAT screen separately, including any public-view exception and its network audience. Confirm required sign-in denies anonymous requests, optional sign-in preserves Admin protection, and user accounts/credentials survive toggling. Approve access to Name/PSF/photos/exports, retention and disposal. Shared post accounts identify the post, not automatically the human operator or Windows session. SSO/MFA are not provided by the local account model.
4. **Storage and recovery:** service-context report/share tests, free-space monitoring, scheduled-job evidence, an independently retained backup checksum, encryption and a restore drill. Recovery ZIPs contain sensitive records, secrets and private keys; PlateLog does not encrypt them.
5. **Devices and alerts:** witness a real Axis crossing and replay, verify time/photo/direction, and separately witness any physical relay/email effect. Keep actions Off or Log only until commissioned. Disable commissioning intake afterwards.
6. **Operations:** prove startup after reboot, agreed concurrent workload, list freshness, camera-read monitoring and outage/manual procedures. Retain the matching previous package and backup for rollback.

**Five-year retention assessment, 17 December 2026:** the target is two million passes with retained photos. Format 2 recovery replaces per-photo ZIP members/JSON inventories with bounded packs and a streamed frozen-database index. Protected local verification receipts replace repeated nightly scans of every retained copy; restore still verifies the complete set. These changes do not establish multi-terabyte recovery duration or concurrent archive-search performance. Hardware sizing alone cannot approve this target. Use a matching recovery-validation receipt and the [server specification](SERVER-SIZING.md) to assess dataset counts, actual photo bytes, throughput and remaining site checks.

These are deployment acceptance controls, not automatic results of installing the application. Use the [hardening guide](HARDENING.md) and [IT commands](../IT-COMMANDS.md) to record them. Earlier security and validation reports remain dated evidence in the source repository.

[REGSTAT configuration](REGSTAT.md) · [Activity log scope](ADMIN-ACTIVITY.md).
