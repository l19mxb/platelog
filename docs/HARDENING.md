# PlateLog Windows pilot hardening guide

**3 December 2026** · Use with the [readiness assessment](SOC2-READINESS.md) and [IT quick start](../IT-COMMANDS.md).

**Updated for the three-state directory and security review:** [Current findings and owners](SOC2-READINESS.md#findings-and-owners) · [Pilot brief](IT-PILOT-BRIEF.md) · [Capacity limits](PERFORMANCE.md).

## 1. Approve the release

- Record the source, ZIP SHA-256, valid Python signature/runtime hash, wheel inventory and matching Windows Server receipt in the change ticket. The 3 December assessment reviews `bc08d01`, with **186 packaged tests and 53 additional synthetic security assertions**. Use the [current receipt](validation/windows-server-security-review-2026-12-03.json); a documentation-only rebuild must preserve the tested program/setup/dependency bytes.
- Install the readable-source package using the approved **offline Python** procedure. The tested reference is **Python 3.15.2 x64 / SQLite 3.53.4**. Use the native `pilot` entry point; the legacy HTTP preview installer is outside this deployment scope.
- Assign the service owner, backup owner, Windows platform owner, camera owner and data owner. Approve a supported/licensed OS for the whole trial. Agree the trial period, outage procedure, recovery time and acceptable data loss.
- Record a current vulnerability decision. **OpenSSL 3.5.10 is released; the tested runtime still uses 3.5.9.** Assign a patch owner and approve a supported complete Python runtime or a dated exception; repeat exact-package/runtime acceptance after replacement. Do not swap one DLL. The 3 December PyPI query does not cover every native library, Windows or firmware.

## 2. Restrict network access and establish trust

| Flow | Required configuration | Pass condition |
| --- | --- | --- |
| Staff PCs → PlateLog | Internal DNS name matching the certificate SAN; trusted HTTPS **443**; allow only approved staff networks. | A managed PC opens the DNS URL without a warning. An agreed out-of-scope source is denied. |
| Axis cameras → PlateLog | Dedicated HTTPS **8766** or approved alternate; unique HTTP Basic credentials for each camera ID; restrict source IPs. Leave intake off until setup is ready. | Camera trusts the server and sends one approved crossing with the correct plate, photo and time. Unauthenticated intake is denied. |
| PlateLog → VAPIX device | Effective egress allowlist to each approved HTTPS destination and port; least-privileged device credentials. | Approved destination works; an agreed unapproved destination is blocked. A narrow allow rule added to a default-allow policy is insufficient. |
| PlateLog → SMTP relay | Effective egress allowlist to the approved relay and configured port. Prefer STARTTLS or implicit TLS. | Trusted TLS and required authentication work under the service identity. No TLS downgrade is accepted. |
| Management, DNS, time, SMB, monitoring, backup | Allow only the site's required internal services and approved management sources. Keep public internet access blocked. | Effective IPv4/IPv6 rules and the required internal paths are recorded. |

Set `--allowed-host` to the canonical DNS name. Use HTTPS bookmarks and block unintended staff HTTP listeners. Issue a Server Authentication certificate with the DNS name in its SAN and serve the intermediate chain. Distribute public CA trust using the site's managed policy; camera trust is separate. Assign a renewal owner and verify both clients after renewal. Use the [workstation trust steps](../IT-COMMANDS.md#2-check-from-a-staff-pc).

The [native installer](../deploy/pilot/README.md) defaults to IT-managed certificates. Its generated fallback is a self-signed server certificate, not a CA, with a selectable 1–730 day lifetime (default 365). Approve that fallback and lifetime explicitly under site policy. Setup exports only the public certificate for distribution, restricts the private key to the runtime/administrators, validates TLS material without a network connection and changes no Windows trust store. Renewal is manual; clients need the replacement public trust before restart. Retain protected rollback material and remove obsolete trust/key copies through the approved process. See [certificate maintenance](CERTIFICATES.md).

## 3. Apply service-account and access controls

- Run one process per data directory under IT's approved supervisor and a dedicated non-admin identity. The app and venv should be read/execute; the runtime must not be able to replace its own code.
- Restrict the TLS private key to the runtime and authorised administrators. Grant Modify only on the local data/log folders and approved report output; grant read on the approved CSV source. Protect data, reports and backups with site-approved encryption and ACLs.
- Use explicit UNC paths for shares. **Local Service presents anonymous credentials remotely**; authenticated shares need an approved identity and suitable share/NTFS permissions. Test actual file access under that identity, not just an Administrator session. [Microsoft LocalService account](https://learn.microsoft.com/en-us/windows/win32/services/localservice-account)
- Set a unique Admin passphrase before pilot launch. In **Admin → Access & security**, configure separate staff credentials and keep staff sign-in required. Verify anonymous access is denied and staff cannot use Admin or diagnostic downloads.
- The app uses shared credentials. Record the access roster, custody, rotation and departure procedure. If policy requires named identities, MFA or individual export attribution, implement and verify that requirement before live use.

Column checkboxes only change the table display. They do not remove Name/PSF from browser responses, details or exports. Require staff sign-in before sharing the workplace link, and approve every viewer of imported identity fields. Keep lab-specific optional sign-in separate from workplace acceptance.

## 4. Commission lists, retention and reports

1. **Approve collection.** Record camera coverage, stored metadata/photos and the business purpose. Original photos can contain more than the plate crop. Imported Name and PSF numbers appear in the log, vehicle details, exports and alert emails; include these fields in the site's access and retention decisions. They are excluded from diagnostics and Tester downloads.
2. **Check retention.** Keep automatic cleanup enabled. Fresh archive defaults: **90 days live**, nightly **02:00**, quarterly local files; photos **90 days** independently. Archives have **no automatic expiry**. Approve a disposal policy and archive capacity; pausing or failure preserves unarchived records. Import review retains the latest **30 runs**, not 30 days. Approve separate retention for registered/source lists, mailboxes, reports, backups and support copies.
3. **Validate the CSV publisher.** Use a read-only source for PlateLog; grant publishing access only to its owner. Publish the complete file atomically. Confirm expected plate counts, authorisation fields, skips and freshness before enabling scheduled replacement. A valid but incomplete file can replace the list without a size-change approval threshold.
4. **Test replacement safely.** Verify Yes, No-only, absent and shared Yes/No cases. Confirm that No means the intended Offboarded User condition; a plate read does not verify a driver. Check Name/PSF leading zeros and shared conflicts. The imported directory has no age-based purge; approve how current/removed records and old backups will be disposed of. **Registered vehicles → Import mode** defaults to Replace. Review additions/removals and explicitly confirm. Keep a known-good file for recovery. Prove an invalid/empty file leaves the current list intact. Investigate skipped entries and the adjacent Duplicate registrations review. Both retain source details for the latest 30 import runs; duplicate rows include personal Name/PSF and Yes/No values, including the first occurrence. Restrict Admin access and protect the database/backups accordingly. Shared vehicle is informational; validate legitimate shared cars and correct stale associations at source. This review does not verify a driver. Diagnostic exports exclude these personal values.
5. **Test reports.** In **Daily reports**, run **Test folder** using the actual runtime context. Verify a prior-local-day CSV with headers and expected counts. Existing date files are preserved; agree how to check/backfill missing reports after downtime. Test a bounded Excel export and approved photo use.
6. **Set time and capacity.** Use the site's internal time source for Windows and cameras. Display time zone does not fix device clock drift. Size disk and backups using measured photos and peak traffic; monitor free space and capture/receipt discrepancies.

## 5. Commission notifications

Keep rules **Off** or **Log only** until their destination is approved. No real relay or workplace email delivery was exercised by the lab review.

**Tester only** excludes every real camera source. Use it for a test-only rule. **All cameras** applies to current and future configured sources. A camera-specific rule overrides it, including Off and non-matching triggers; each passage selects one rule. Review this scope before adding cameras. Changing a saved rule's Camera selection cancels pending actions and retains activity under the same logical rule. **Include Tester** is off by default and available only on All cameras. When selected, qualifying built-in Tester events can run real outputs or email in Live mode. Enable it only for an approved test window, start in Log only and remove the opt-in afterwards. Restrict paired sender credentials and test-workstation intake access accordingly.

Select one trigger: **Site Registered**, **Offboarded User**, **Site Unregistered** or **Blacklisted**. Blacklisted matches the enabled manual blacklist independently of the imported directory; a blacklisted vehicle can still have any of the three site statuses. Existing site-status triggers retain their matching, including for blacklisted vehicles. An empty directory holds those three triggers, while a Blacklisted rule can still match. **All vehicles** is a viewer filter and is not a broad alarm trigger.

### VAPIX

Record the source camera, trigger, destination, virtual input or physical output, duration, expected physical effect and credential mapping. Supply each password through the approved supervisor/vault environment using its `PLATELOG_AXIS_RELAY_PASSWORD_…` reference. Verify certificate trust and effective egress under the runtime identity. In an approved test window, witness a controlled output and its return to idle. **Accepted** confirms the API response, not the physical effect.

For a direct physical output pulse, the accepted form is `https://axis.example.internal/axis-cgi/io/port.cgi?action=2%3A%2F2000%5C`: output 2 active for two seconds, then inactive. Ports are 1–64 and whole-second durations are 1–30. PlateLog reads the port direction and inactive state before sending one camera-timed pulse; an already-active output is held. It checks the reported state after the duration and does not retry an uncertain action or send an extra off command. Actual wiring/polarity still needs witnessed acceptance. [Axis I/O API](https://developer.axis.com/vapix/network-video/input-and-outputs/)

Physical-output, All cameras, Offboarded User and Blacklisted rules require a package that supports those features. Before downgrading, stop the service and restore its matching database backup. Older packages cannot safely interpret every newer rule or the three-state directory schema. The schema upgrade preserves saved camera rules and their activity, including existing Tester opt-in.

### Email (SMTP)

Use **Admin → Alarm rules → Email delivery (SMTP)**. Approve the relay, sender and every recipient. Mail includes the plate, camera, timestamps and available linked Name/PSF, including the plate in the default subject; mailbox access and retention form part of the data boundary. TLS protects transport, not all stored copies.

For password authentication, use the `PLATELOG_SMTP_PASSWORD_…` reference and TLS. **Test connection** checks connectivity/TLS/authentication without sending email. Separately verify one controlled message reaches the approved mailbox. **Accepted** means relay acceptance, not inbox delivery. Use unencrypted, unauthenticated relay mode only if specifically approved and isolated by IT.

### Operator acceptance

Test Site Registered, Offboarded User, Site Unregistered and Blacklisted matches, including enabled versus disabled blacklist entries and blacklist matches with an empty directory. Also test shared/conflicting records, wrong camera, duplicates, corrections, stale reads, unavailable destinations and Off. Each source selects one effective rule; a specific Off/non-matching rule suppresses the All cameras fallback. Confirm recipients and physical results independently. Actions are processed serially with socket timeouts; test representative peak arrivals and failure conditions. A timeout may follow successful delivery, so **Unconfirmed** is not an instruction to resend. Investigate **Held**, **Failed** and **Partial** results. Browser sound needs an operator gesture, a suitable volume and an active page; verify it at each operator desk. Keep the approved manual procedure available.

## 6. Handle diagnostic files and operating evidence

The permanent Tester camera accepts only its installation-specific credential. **Admin → Axis cameras → Download Tester** packages that credential with the PowerShell GUI and separate snapshots of up to 100 active and 100 offboarded registrations for mixed testing; Name and PSF are excluded. Treat paired downloads as private data: keep them within the test team, out of public Git and support uploads; redownload after changing the imported list. Restrict camera HTTPS ingress to approved camera addresses and test workstations. Tester credentials provide no staff, Admin or other camera access. The server keeps them in `tester-credentials.json` in the protected data directory; include it in the protected complete-data backup. It is excluded from diagnostic exports. Tester passes appear in normal counts and exports under `platelog-tester`. They can run relay/email actions only through an explicitly selected Tester only rule, or an All cameras rule with Include Tester selected, with Live enabled. Use camera filters when reviewing operational data.

The corrected support summary reports whether the effective Live rule includes Tester. Check its redacted rule scope/mode/opt-in too; this is permission, not proof of output or message delivery.

The Tester has no GUI revoke/rotate control. If a paired credential is exposed, remove its Live authority and block unapproved intake sources, then follow an IT-approved credential replacement procedure and redistribute the private sender. Keep recovery material protected.

Use **Admin → Diagnostics** for 1, 2, 3 days or all retained history. The [command-line exporter](../IT-COMMANDS.md#download-diagnostics) works when the web app cannot start.

Detailed logs retain up to **30 days or 8 MiB**, whichever is reached first, and begin with the diagnostics release. Collection limits each activity file to 5,000 entries and bundle input to 12 MiB. Check `health.json` for missing, unreadable or limited history. Collection contacts no camera, relay, mail server or upload service.

The ZIP excludes raw payloads, plates, photos, addresses, credential values and file paths. It still includes internal operational metadata. The app does not encrypt the ZIP. Use approved encrypted media/transfer, inspect it before sharing and follow the site's external-support/AI policy. Record the fault time and observed behaviour, then apply the approved disposal period to the copied file.

Camera authentication has no per-source rate limit/bounded waiting queue, and the launcher has no global concurrency cap. Enforce approved ingress/admission controls and test abusive or slow sources in isolation. The shared five-minute login limit can also affect legitimate desks after failed attempts.

Diagnostic logs are best effort, locally editable and rotating. ZIP checksums do not establish authenticity. Keep approved change/access/incident evidence off the application host. Monitor HTTPS readiness, expected camera reads, list freshness, scheduled jobs, disk space, certificate expiry and alarm outcomes separately. A healthy web page alone does not demonstrate capture or delivery.

## 7. Prove recovery and sign off

- Configure **Admin → Backups** with a tested protected destination after IT registers the matching offline installation assets. The full recovery set includes the main database, every catalogued archive, retained photos, paired Tester credential, TLS private key, referenced notification secrets and matching installation files. ZIPs are not encrypted by PlateLog: use approved encryption, access controls and disposal. Keep a trusted SHA-256 checksum separately. An online SQLite backup alone does not pin photos against cleanup. [Backup and rebuild procedure](BACKUP-RESTORE.md).
- Restore to an isolated location with intake, scheduled shares and Live actions disabled. Check database integrity/foreign keys, record and photo counts/hashes, sign-in and retained settings. Measure recovery time and recovered data age.
- Retain the previous approved package and matching backup for rollback. Preserve current evidence before reverting and reconcile passages and report dates since the backup.
- Prove startup after a reboot using the actual supervisor and identity. Record Network/PKI, data-owner, camera-owner and operations approvals. Assign incident escalation and an end-of-trial disposal/ownership decision.

Live acceptance is complete only when the change ticket contains the exact release identity, effective network/ACL evidence, real-camera and notification results, restore/reboot evidence and the owners' signed decisions on open findings.
