# PlateLog Windows Server hardening guide

**Configuration guidance updated 16 December 2026** · [Production readiness](PRODUCTION-READINESS.md) · [IT commands](../IT-COMMANDS.md) · [Deployment overview](DEPLOYMENT.md).

## 1. Approve and identify the release

- Record the exact source revision, deployment ZIP SHA-256, approved Python installer signature/hash, wheel inventory and matching Windows validation receipt. Historical test results apply to their named releases.
- Use **CPython 3.15.3 x64 / SQLite 3.53.4 / OpenSSL 3.5.10** and the canonical **run** entry point. The application checks the approved runtime; update the complete runtime and matching recovery media together, then repeat acceptance. Do not replace one DLL.
- Assign the application, Windows, data, camera, backup and certificate owners. Use a supported/licensed OS, define the outage/manual procedure and agree recovery-time and data-loss objectives.
- Use the same reviewed package in acceptance and production. Complete the controls below against the actual production network and identities before enabling operational alert actions.

## 2. Restrict network access and establish trust

| Flow | Required configuration | Pass condition |
| --- | --- | --- |
| Staff PCs → PlateLog | Internal DNS name matching the certificate SAN; trusted HTTPS **443**; allow only approved staff networks. | A managed PC opens the DNS URL without a warning. An agreed out-of-scope source is denied. |
| Axis cameras → PlateLog | Dedicated HTTPS **8766** or approved alternate; unique HTTP Basic credentials for each camera ID; restrict source IPs. Leave intake off until setup is ready. | Camera trusts the server and sends one approved crossing with the correct plate, photo and time. Unauthenticated intake is denied. |
| PlateLog → VAPIX device | Effective egress allowlist to each approved HTTPS destination and port; least-privileged device credentials. | Approved destination works; an agreed unapproved destination is blocked. A narrow allow rule added to a default-allow policy is insufficient. |
| PlateLog → SMTP relay | Effective egress allowlist to the approved relay and configured port. Prefer STARTTLS or implicit TLS. | Trusted TLS and required authentication work under the service identity. No TLS downgrade is accepted. |
| Management, DNS, time, SMB, monitoring, backup | Allow only the site's required internal services and approved management sources. Keep public internet access blocked. | Effective IPv4/IPv6 rules and the required internal paths are recorded. |

Set `--allowed-host` to the canonical DNS name. Use HTTPS bookmarks and block unintended staff HTTP listeners. Issue a Server Authentication certificate with the DNS name in its SAN and serve the intermediate chain. Distribute public CA trust using the site's managed policy; camera trust is separate. Assign a renewal owner and verify both clients after renewal. Use the [workstation trust steps](../IT-COMMANDS.md#2-check-from-a-staff-pc).

The [native installer](../deploy/windows-server/README.md) defaults to IT-managed certificates. Its generated fallback is a self-signed server certificate, not a CA, with a selectable 1–730 day lifetime (default 365). Approve that fallback and lifetime explicitly under site policy. Setup exports only the public certificate for distribution, restricts the private key to the runtime/administrators, validates TLS material without a network connection and changes no Windows trust store. Renewal is manual; clients need the replacement public trust before restart. Retain protected rollback material and remove obsolete trust/key copies through the approved process. See [certificate maintenance](CERTIFICATES.md).

## 3. Apply service-account and access controls

- Run one process per data directory under IT's approved supervisor and a dedicated non-admin identity. The app and venv should be read/execute; the runtime must not be able to replace its own code.
- Restrict the TLS private key to the runtime and authorised administrators. Grant Modify only on the local data/log folders and approved report output; grant read on the approved CSV source. Protect data, reports and backups with site-approved encryption and ACLs.
- Use explicit UNC paths for shares. **Local Service presents anonymous credentials remotely**; authenticated shares need an approved identity and suitable share/NTFS permissions. Test actual file access under that identity, not just an Administrator session. [Microsoft LocalService account](https://learn.microsoft.com/en-us/windows/win32/services/localservice-account)
- Set a unique **14+ character Admin password** during setup. Fresh deployments require staff sign-in. Admin can explicitly disable it under **Access & security → Plate log access**, including with User accounts present; accounts and passwords are retained. Prefer required sign-in for workplace identity data and record any approved public-view exception. Admin and diagnostic downloads always require Admin authentication. There is no default Admin password.
- Operator accounts may be shared by a post or assigned individually. Activity identifies the application account, not automatically the Windows user. Record custody, rotation and departure procedures. If policy requires SSO/MFA or individual attribution, provide and validate that boundary separately; the app does not claim it.

Column checkboxes only change the table display. They do not remove Name/PSF from browser responses, details or exports. When staff sign-in is optional, everyone able to reach the staff listener can retrieve the log, searches, details, photos and exports. Approve that network audience explicitly. Verify anonymous access is denied when required and permitted only within the approved network when optional; Operators must never gain Admin authority.

**REGSTAT kiosks** have a separate per-camera access policy and start disabled. Enabling a screen with its sign-in option off exposes that camera's latest registration, Name and PSF to anyone who can reach its URL. Requiring main Plate log sign-in does not protect an independently public REGSTAT screen. Require sign-in where the kiosk/network audience is not approved for those fields. Use an IT-managed kiosk browser, restrict the workstation and listener network scope, and verify public/protected screens independently. The default 30-second timeout and connection-failure handling return the display to neutral; colour and sounds are operator aids, not proof of a driver or authority to operate a barrier. [REGSTAT guide](REGSTAT.md).

Optional flash respects reduced-motion settings. Browser audio may require an initial **Enable sound** click. Include the chosen browser and workstation audio configuration in commissioning.

## 4. Commission lists, retention and reports

1. **Approve collection.** Record camera coverage, stored metadata/photos and the business purpose. Original photos can contain more than the plate crop. Imported Name and PSF numbers appear in the log, vehicle details, exports and alert emails; include these fields in the site's access and retention decisions. They are excluded from diagnostics and Tester downloads.
2. **Check retention.** Keep automatic cleanup enabled. Fresh archive defaults: **90 days live**, nightly **02:00**, quarterly local files; photos **90 days** independently. Archives have **no automatic expiry**. Approve a disposal policy and archive capacity; pausing or failure preserves unarchived records. Import review retains the latest **30 runs**, not 30 days. Approve separate retention for registered/source lists, mailboxes, reports, backups and support copies.
3. **Validate the CSV publisher.** Use a read-only source for PlateLog; grant publishing access only to its owner. Publish the complete file atomically. Confirm expected plate counts, authorisation fields, skips and freshness before enabling scheduled replacement. A valid but incomplete file can replace the list without a size-change approval threshold.
4. **Test replacement safely.** Verify Yes, No-only, absent and shared Yes/No cases. Confirm that No means the intended Offboarded User condition; a plate read does not verify a driver. Check Name/PSF leading zeros and shared conflicts. The imported directory has no age-based purge; approve how current/removed records and old backups will be disposed of. **Registered vehicles → Import mode** defaults to Replace. Review additions/removals and explicitly confirm. Keep a known-good file for recovery. Prove an invalid/empty file leaves the current list intact. Investigate skipped entries and the adjacent Duplicate registrations review. Both retain source details for the latest 30 import runs; duplicate rows include personal Name/PSF and Yes/No values, including the first occurrence. Restrict Admin access and protect the database/backups accordingly. Shared vehicle is informational; validate legitimate shared cars and correct stale associations at source. This review does not verify a driver. Diagnostic exports exclude these personal values.
5. **Test reports.** In **Scheduled day report**, run **Test folder** using the actual runtime context. Verify a prior-local-day CSV with headers and expected counts. Existing date files are preserved; agree how to check/backfill missing reports after downtime. Test a bounded Excel export and approved photo use.
6. **Set time and capacity.** Use the site's internal time source for Windows and cameras. Display time zone does not fix device clock drift. Size disk and backups using measured photos and peak traffic; monitor free space and capture/receipt discrepancies.

**Photo storage** uses decimal GB (**1 GB = 1,000,000,000 bytes**), not total disk usage or free space. Archive progress describes its current phase, not an overall completion estimate; an unknown total displays an indeterminate bar. Check the final job result as well as the **Archived files** count.

Retire a source through **Admin → Axis cameras → Remove** and its confirmation. This deletes intake credentials while preserving historical passes, photos and archives. The specific rule remains Off and pending source actions are held, including All cameras matches; dispatches already claimed cannot be undone. Re-adding the ID does not re-enable its retained rule. Remove obsolete camera-side destinations and firewall access through the site's change process. Tester is protected from removal and has a separate commissioning gate.

## 5. Commission notifications

Keep rules **Off** or **Log only** until their destination is approved. Witness each approved physical/email effect during site commissioning; an application response is not that evidence.

**Tester only** excludes every real camera source. Use it for a commissioning rule. **All cameras** applies to current and future configured sources. A camera-specific rule overrides it, including Off and non-matching triggers; each passage selects one rule. Review this scope before adding cameras. Changing a saved rule's Camera selection cancels pending actions and retains activity under the same logical rule. **Include Tester** is off by default and available only on All cameras. When selected, qualifying built-in Tester events can run real outputs or email in Live mode. Enable it only for an approved test window, start in Log only and remove the opt-in afterwards. Restrict paired sender credentials and test-workstation intake access accordingly.

Select one trigger: **Site Registered**, **Offboarded User**, **Site Unregistered** or **Blacklisted**. Blacklisted matches the enabled manual blacklist independently of the imported directory; a blacklisted vehicle can still have any of the three site statuses. Existing site-status triggers retain their matching, including for blacklisted vehicles. An empty directory holds those three triggers, while a Blacklisted rule can still match. **All vehicles** is a viewer filter and is not a broad alarm trigger.

### VAPIX

Record the source camera, trigger, destination, virtual input or physical output, duration, expected physical effect and least-privileged device account. Enter the destination's **Username** and masked **Password** in the rule; a blank Password on edit keeps the existing credential. Password values and internal references are not displayed by this editor. Existing IT-managed environment references remain supported for compatibility. Verify certificate trust and effective egress under the runtime identity. In an approved test window, witness a controlled output and its return to idle. **Accepted** confirms the API response, not the physical effect.

New VAPIX passwords use Windows **DPAPI machine-scope protection** in the database; the database does not store those values as plaintext. This protects the saved value, not the whole database, and does not replace its restrictive ACLs or protect against an administrator on that Windows host. A ciphertext-only database copy is not portable to another host. Use the complete [recovery backup](BACKUP-RESTORE.md), which contains referenced password values for rebuilding and must itself be protected with approved encryption and access controls. SMTP's environment-based credential configuration is unchanged.

For a direct physical output pulse, the accepted form is `https://axis.example.internal/axis-cgi/io/port.cgi?action=2%3A%2F2000%5C`: output 2 active for two seconds, then inactive. Ports are 1–64 and whole-second durations are 1–30. PlateLog reads the port direction and inactive state before sending one camera-timed pulse; an already-active output is held. It checks the reported state after the duration and does not retry an uncertain action or send an extra off command. Actual wiring/polarity still needs witnessed acceptance. [Axis I/O API](https://developer.axis.com/vapix/network-video/input-and-outputs/)

Physical-output, All cameras, Offboarded User and Blacklisted rules require a package that supports those features. Before downgrading, stop the service and restore its matching database backup. Older packages cannot safely interpret every newer rule or the three-state directory schema. The schema upgrade preserves saved camera rules and their activity, including existing Tester opt-in.

### Email (SMTP)

Use **Admin → Alarm rules → Email delivery (SMTP)**. Approve the relay, sender and every recipient. Mail includes the plate, camera, timestamps and available linked Name/PSF, including the plate in the default subject; mailbox access and retention form part of the data boundary. TLS protects transport, not all stored copies.

For password authentication, use the `PLATELOG_SMTP_PASSWORD_…` reference and TLS. **Test connection** checks connectivity/TLS/authentication without sending email. Separately verify one controlled message reaches the approved mailbox. **Accepted** means relay acceptance, not inbox delivery. Use unencrypted, unauthenticated relay mode only if specifically approved and isolated by IT.

### Operator acceptance

Test Site Registered, Offboarded User, Site Unregistered and Blacklisted matches, including enabled versus disabled blacklist entries and blacklist matches with an empty directory. Also test shared/conflicting records, wrong camera, duplicates, corrections, stale reads, unavailable destinations and Off. Each source selects one effective rule; a specific Off/non-matching rule suppresses the All cameras fallback. Confirm recipients and physical results independently. Actions are processed serially with socket timeouts; test representative peak arrivals and failure conditions. A timeout may follow successful delivery, so **Unconfirmed** is not an instruction to resend. Investigate **Held**, **Failed** and **Partial** results. Browser sound needs an operator gesture, a suitable volume and an active page; verify it at each operator desk. Keep the approved manual procedure available.

## 6. Handle diagnostic files and operating evidence

Commissioning intake is disabled by default and accepts only its installation-specific Tester credential when an Admin enables it. **Admin → Axis cameras → Download Tester** packages that credential with the PowerShell GUI and separate snapshots of up to 100 active and 100 offboarded registrations for mixed testing; Name and PSF are excluded. Treat paired downloads as private data: keep them within the test team, out of public Git and support uploads; redownload after changing the imported list. Restrict camera HTTPS ingress to approved camera addresses and test workstations. Tester credentials provide no staff, Admin or other camera access. The server keeps them in `tester-credentials.json` in the protected data directory; include it in the protected complete-data backup. It is excluded from diagnostic exports. Tester passes appear in normal counts and exports under `platelog-tester`. They can run relay/email actions only through an explicitly selected Tester only rule, or an All cameras rule with Include Tester selected, with Live enabled. Use camera filters when reviewing operational data.

The support summary reports the commissioning gate and effective Live rule permission. Check both before and after commissioning; permission is not proof of output or message delivery.

Disable commissioning intake after use or if its pairing is exposed. Disabling rejects new and replayed Tester writes and holds pending Tester actions; it cannot undo an action already dispatched. Remove its Live rule authority, block unapproved sources and follow the approved credential replacement procedure if exposed. Protect recovery material.

Use **Admin → Diagnostics** for 1, 2, 3 days or all retained history. The [command-line exporter](../IT-COMMANDS.md#download-diagnostics) works when the web app cannot start.

Detailed logs retain up to **30 days or 8 MiB**, whichever is reached first, and begin with the diagnostics release. Collection limits each activity file to 5,000 entries and bundle input to 12 MiB. Check `health.json` for missing, unreadable or limited history. Collection contacts no camera, relay, mail server or upload service.

The ZIP excludes raw payloads, plates, photos, addresses, credential values and file paths. It still includes internal operational metadata. The app does not encrypt the ZIP. Use approved encrypted media/transfer, inspect it before sharing and follow the site's external-support/AI policy. Record the fault time and observed behaviour, then apply the approved disposal period to the copied file.

Camera intake admits at most **8 active requests**, bounds the credential wait to **2 seconds**, and limits a complete request-body upload to **30 seconds / 13 MiB**. Excess admission returns **503 / Retry-After**; a slow upload returns **408** without writing the event. Staff and camera HTTP concurrency limits are **64 / 16**, with a bounded listen backlog. These are resource controls, not a complete network denial-of-service defence. Keep ingress source restrictions and verify expected peaks. The five-minute login cooldown can affect other desks sharing a connection IP.

Diagnostic logs are best effort, locally editable and rotating. ZIP checksums do not establish authenticity. Keep approved change/access/incident evidence off the application host. Monitor HTTPS readiness, expected camera reads, list freshness, scheduled jobs, disk space, certificate expiry and alarm outcomes separately. A healthy web page alone does not demonstrate capture or delivery.

Admin, account and delivery activity offer relative-time search and CSV export. The page shows the latest 100 matching events, 25 per page; exports are bounded to 10,000 available entries. Routine rule nonmatches are hidden from Recent delivery activity without deleting recorded decisions. The activity view is not a complete external or immutable audit trail; preserve incident evidence through the site's normal process. [Activity log scope and limits](ADMIN-ACTIVITY.md).

## 7. Prove recovery and sign off

- Configure **Admin → Backups** with a tested protected destination after IT registers the matching offline installation assets. The full recovery set includes the main database, every catalogued archive, retained photos, paired Tester credential, TLS private key, referenced notification secrets and matching installation files. ZIPs are not encrypted by PlateLog: use approved encryption, access controls and disposal. Keep a trusted SHA-256 checksum separately. An online SQLite backup alone does not pin photos against cleanup. [Backup and rebuild procedure](BACKUP-RESTORE.md).
- Restore to an isolated location with intake, scheduled shares and Live actions disabled. Check database integrity/foreign keys, record and photo counts/hashes, sign-in and retained settings. Measure recovery time and recovered data age.
- Retain the previous approved package and matching backup for rollback. Preserve current evidence before reverting and reconcile passages and report dates since the backup.
- Prove startup after a reboot using the actual supervisor and identity. Record Network/PKI, data-owner, camera-owner and operations approvals. Assign incident escalation, ongoing ownership and data disposal procedures.

Live acceptance is complete only when the change ticket contains the exact release identity, effective network/ACL evidence, real-camera and notification results, restore/reboot evidence and the owners' signed decisions on open findings.
