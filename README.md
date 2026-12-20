# <img src="platelog/assets/platelog-mark.png" alt="" width="40" height="40"> PlateLog

PlateLog receives Axis licence-plate events and provides a live vehicle log, photos, registration checks, historic searches, Excel exports, scheduled CSV reports, alerts and full recovery backups. It runs on an internal Windows Server without public internet access.

## Windows Server deployment

**Fresh Windows Server install trial:** download the [offline setup wizard](https://github.com/l19mxb/platelog/releases/tag/wizard-preview-v2) and the [IT install guide](https://github.com/l19mxb/platelog/releases/download/wizard-preview-v2/PlateLog-IT-Install-Guide.pdf). Verify the SHA-256 from the approved handover, extract all files on the server, then double-click **Start-PlateLog-Setup.cmd**. The preview includes the tested offline package and the official Python installer.

**Start here:** [Deployment overview](docs/DEPLOYMENT.md) · [IT installation commands](IT-COMMANDS.md) · [System architecture](docs/ARCHITECTURE.md) · [Hardening guide](docs/HARDENING.md) · [SOC 2 readiness assessment](docs/SOC2-READINESS-2026-12-18.md).

Use the same release in your acceptance environment and operational environment. Change the site configuration and commission the actual cameras before enabling operational alerts. A fresh installation starts with an empty vehicle log.

| Item | Supported deployment |
| --- | --- |
| Server | Windows Server 2025 x64, supported and licensed |
| Runtime | **CPython 3.15.3 x64**, **SQLite 3.53.4**, **OpenSSL 3.5.10** |
| Staff/Admin access | **HTTPS TCP 443** by default; a specific internal DNS name and trusted certificate |
| Camera intake | Separate **HTTPS TCP 8766**, explicitly enabled; a credential per camera |
| Service identity | **Local Service** by default; application/configuration read-only, data writable |
| Startup | Built-in Windows Task Scheduler helper, or an approved supervisor using the same runtime identity |
| Five-year planning allocation | **8 vCPUs, 32 GB RAM, 120 GB OS + 6 TB usable local SSD data**; separate backup storage, subject to the [sizing assumptions and software limits](docs/SERVER-SIZING.md) |

**Two million passes with five years of photos:** plan **24 TB usable separate backup storage** for seven full copies plus the next, assuming one 1 MB JPEG per pass. This is a capacity estimate, not a measured two-million-pass performance rating. Packed-photo backups remove the earlier per-JPEG inventory limits; multi-terabyte recovery windows and concurrent full-history searches still need site acceptance. [IT server specification](docs/SERVER-SIZING.md) · [Backup and recovery](docs/BACKUP-RESTORE.md) · [Existing performance measurements](docs/PERFORMANCE.md).

IT supplies the approved Python runtime and its official installer separately. The **PlateLog-Windows-Offline.zip** includes readable application/setup source, local hash-locked dependencies, manifests and instructions. GitHub's **Download ZIP** contains source; it is not the offline deployment package. Setup requires a unique administrator password of at least **14 characters**; there is no default administrator password in the supported deployment.

The application checks its approved runtime before starting. Upgrades to Python or native libraries require a complete reviewed runtime, matching recovery media and repeat acceptance; do not replace an individual DLL.

### Install and operate

1. Transfer the offline ZIP, its independently verified checksum and approved Python installer through the approved process.
2. Follow [IT commands](IT-COMMANDS.md): verify the package, run setup, select certificate management and configure startup under the runtime identity.
3. Verify trusted HTTPS from a staff workstation, sign in as **admin**, and create **User accounts** for operator posts or individuals. Staff sign-in starts required; Admin can change that policy under **Access & security**.
4. Configure and commission a camera, import the vehicle directory, test reports and a full backup/restore, then enable the required alert rules.

Use **IT-managed certificates** where available. The generated fallback defaults to **365 days**, supports **1–730 days**, and requires managed client trust and manual renewal. [Certificates and workstation trust](docs/CERTIFICATES.md).

## Live and Historic Search

[Ten-user benchmark after the status update](docs/PERFORMANCE.md#status-polling-benchmark-after-update-18-december-2026): 37,857 requests, zero unexpected errors/timeouts and zero skipped refreshes. With ten rotating searchers, status polling p95 was **0.33 s** and full-plate search p95 **1.91 s**. The same 90-day Live partition was measured within two million retained passes; these shared-host loopback results do not replace target-server acceptance. The original baseline is retained in the performance report.

The current clock/last-read lookup compares the newest indexed hot and archived packet candidates in one database snapshot. No migration is required. Use the matching release validation supplied with the offline ZIP for its measured results; target-server acceptance remains required.

**Live** refreshes page one every five seconds. **Monitor cameras** selects the cameras for that browser's rows, counters, graph and sounds; all sources continue recording. **All cameras** includes newly configured sources. **Clear filters** also clears the monitoring selection. [Camera monitoring](docs/CAMERA-MONITORING.md).

**Historic Search** supports relative periods or custom dates without interrupting Live. Search retained live and archived records by vehicle registration, camera, site registration and time. Click a registration or photo for the latest **100 passes**, **25 per page**, and **View all history** for the remaining retained matches.

Manual searches show **Searching vehicle records…** until they finish. **Admin → System** provides a time-zone dropdown and the **Site Unregistered history (days)** setting; searching Admin settings for **history** finds it. This history window controls the previous-visit count, independently of record retention.

Use **Columns** to hide or show Name, PSF, History, Camera, Direction, View, Make, Model and Colour. Capture date on the main table is **DD/MM/YYYY**. Direction is **In/Out/Unknown**; View is independently **Front/Rear/Unknown**. The server clock and **Last read received** help identify stale intake. Synchronise cameras and Windows to the approved NTP source; changing the display timezone does not correct clock drift.

Manage sources in **Admin → Axis cameras**. **Remove** asks for confirmation and removes that source's intake credentials; historical passes and photos remain searchable. Its camera-specific rule stays **Off** and pending actions are held. The built-in Tester cannot be removed.

![PlateLog live vehicle log and activity chart](docs/images/register.png)

## Sign-in and REGSTAT kiosks

**Admin → Access & security → Plate log access** can require or disable staff sign-in, including when User accounts already exist. Accounts and passwords are retained. With sign-in off, anyone who can reach the staff listener can use Live, Historic Search, vehicle details, photos and exports. Admin always requires its own authentication. IT should approve the access policy and network scope.

For a gatehouse display, enable **REGSTAT** for a camera in **Admin → Axis cameras**, then open its `/REGSTAT/<camera-id>` link in an IT-managed kiosk browser. REGSTAT starts disabled for each camera. Its separate sign-in option defaults off when enabled; it does not change main Plate log access.

The dark screen shows Name and PSF above a large registration and a colour panel that fills the available screen: green for **Site Registered**, red for **Site Unregistered**, **Blacklisted** or **Offboarded User**, with a written status. It fits wide or square monitors. Flashing is optional; sound uses the same configured tones as PlateLog. After the default **30-second** display period, the screen goes blank black. Connection and sign-in faults remain visible. A browser may need an initial **Enable sound** click. [REGSTAT setup and access](docs/REGSTAT.md).

## Site registration directory

Open **Admin → Registered vehicles**:

- **Current directory:** search Vehicle Registration, Name or PSF; filter Site Registered or Offboarded User. Results show 25 vehicles per page, all linked people and any Yes/No conflict.
- **Add vehicle:** preview and add one new vehicle. Existing registrations are rejected to protect shared-vehicle records.
- **Import list:** upload CSV/XLSX or paste CSV with headers, preview changes, then confirm.
- **Scheduled refresh:** replace the directory daily from a CSV file.

Headers: `Cardholder Name,PSF #,Vehicle,Cardholder Authorised`. For vehicles without a Team assignment, **Yes** means **Site Registered**, **No** means **Offboarded User**, and an absent plate means **Site Unregistered**. Name and PSF come from this directory. Keep PSF as text. Commas separate multiple plates; spaces within plates are removed.

**Replace entire list** is the default. A successful Replace removes absent vehicles, including manual additions; a failed refresh preserves the current directory. In **Add** mode, cardholder imports update a matching plate's entire linked-person list: include every person who should remain linked.

**Skipped entries** and **Duplicate registrations** retain source-row details for the latest 30 imports. Multiple linked people show **Shared vehicle** in PlateLog; details retain every linked record. A mixed Yes/No plate remains Site Registered with a conflict warning. A plate read does not identify the driver.

## Team vehicles

Open **Admin → Team vehicles**. Add a **Team Name** and registrations, separated by commas or new lines. Edit the team to rename it or change its registrations. A registration can belong to only one team; remove it from its previous team before assigning it elsewhere. Removing a team keeps all imported cardholders, source authorisation values and passage history.

Teams are managed manually. CSV imports, including **Replace entire list**, do not change team assignments. PlateLog Live, Historic Search, REGSTAT, Excel exports and scheduled CSV reports show **Team vehicle: Operations** instead of individual names or Shared vehicle, with a blank PSF. Vehicle details retain the imported cardholders and PSFs.

**Team vehicles are Site Registered, even when the CSV says Authorised = No or has no record for that registration.** Blacklisting still takes priority for sounds, kiosk status and alarm rules. A blacklisted vehicle matches only a Blacklisted rule trigger, not an ordinary site-status action. Removing an assignment returns current status to the imported authorisation records, or Site Unregistered when no record exists. Existing status-at-read history is preserved; new reads use the current policy. The plate does not identify which team member is driving. Team assignments are included in full backups.

## Blacklisted vehicles

Admins maintain a registration, reason/operator instructions and Enabled flag. Clicking a flagged vehicle shows its reason. Blacklist status is independent of site registration. Its whoop-whoop alert is configured in Admin and is unaffected by the main-page mute controls. Browser audio permission and workstation sound still apply.

**Ignored registrations** suppress exact matching reads in the viewer and ordinary alerts while retaining the evidence. Blacklist takes priority. Excel includes matching ignored reads and their reason; nightly CSV has its own inclusion setting.

## Exports and daily reports

**Export Excel** uses the selected search scope and includes archived matches. Photos are optional. Exports are limited to **10,000 passes**; photo exports split into workbooks at **5,000 photos or 32 MiB of prepared thumbnails**, downloaded together in one ZIP. Progress and cancellation are available. Further thumbnail/download limits prevent an oversized result; narrow the search if a safeguard is reached.

Reports include **Device capture time**, **Server received time**, **Direction** and **View**. Hidden browser columns remain in reports. Capture time is the earliest device capture; server time is the stored receipt of the first inserted packet. Both are exported to seconds with UTC offsets.

**Admin → Scheduled day report** schedules a headered CSV for the previous local day. Test the destination under the actual service identity before saving it, particularly for UNC shares. CSV headers, date-based filenames and the previous-day scope are unchanged. [Daily CSV and network-folder setup](IT-COMMANDS.md#schedule-daily-csv-reports).

## Archives and backups

- **90 days live**: passages older than this configurable window move into searchable archives.
- **02:00 daily**: the default archive job time in the site timezone.
- **Quarterly files**: archive grouping by UTC capture-calendar quarter; this is not the job frequency.
- **90 days of photos**: an independent configurable retention period. Expired photos are not recreated by an archive.

Archives have no automatic expiry. Searches, history and exports include matching archive records automatically. Keep SQLite files on local storage. [Archiving](docs/ARCHIVING.md).

Admin shows **Photo storage** in decimal GB. Archive status updates automatically with the current phase's progress and **Archived files** count; a percentage appears only when that phase has a reliable total.

**Admin → Backups** schedules full recovery sets to a protected destination. Defaults are **03:00**, **7 successful copies**, and **disabled until configured**. Register the exact deployment ZIP and approved Python installer first. Recovery sets contain data, photos, archives, configuration, credentials and private keys; protect them with site-approved encryption and permissions. CSV reports are not recovery backups. [Backup and restore](docs/BACKUP-RESTORE.md).

## Alert rules and commissioning

Rules select a camera scope and **Site Registered**, **Offboarded User**, **Site Unregistered** or **Blacklisted**, then send an approved **VAPIX** command or **SMTP** email. Start in **Log only**. Commission the actual destination before switching a rule to **Live**. An API/SMTP acknowledgement does not prove a physical relay action or inbox delivery. Unconfirmed actions are not automatically retried.

For VAPIX, enter the destination device's **Username** and masked **Password** in the rule. Leave Password blank when editing to keep it. Windows protects new saved passwords with DPAPI; a complete protected [recovery backup](docs/BACKUP-RESTORE.md) is needed when rebuilding on another host. SMTP keeps its separate credential settings.

**Recent delivery activity** shows matches, delivery attempts and faults; routine nonmatches are hidden without changing stored decisions or rule execution. Admin, user-account and delivery activity show the latest **100 matching events**, **25 per page**, with relative-time search and CSV export. [Activity logs](docs/ADMIN-ACTIVITY.md).

### Commissioning Tester

The Admin-only **Tester** is **disabled by default**. Enable it for commissioning under **Admin → Axis cameras**, then download its paired PowerShell GUI. Its HTTPS endpoint and dedicated credential are configured automatically. Choose vehicle details and a JPEG, or mix generated data with imported registrations. Each passage sends **New → Update**, with one optional photo; auto-send cycles In/Out and Front/Rear every five seconds without overlapping requests.

Tester events enter normal logs, reports and retention. Alert rules exclude them unless explicitly selected. Use **Log only** and disable commissioning intake afterwards. Protect paired downloads because they contain an intake credential and registration samples. [Sender instructions](examples/AXIS-SENDER.txt).

## Support and release evidence

Download **Admin → Diagnostics** for 24 hours, 2 days, 3 days or all retained diagnostic history. It excludes raw payloads, plates, photos, credentials and file paths. Nothing uploads automatically. If the app cannot start, use the [offline diagnostics command](IT-COMMANDS.md#download-diagnostics).

**Current software:** `bf51fec` passed **859 tests** on Windows 11 x64. [Exact ZIP checksum, runtime and validation](docs/validation/windows-native-backup-scale-2026-12-17.json).

**Recovery validation passed with 2,000,000 passes and photos:** backup, native restore, independent record/photo/archive comparisons and recovered history/Excel checks. The 195 byte JPEGs test counts and integrity; representative 2 TB throughput, full historic-search performance and target-site Windows Server acceptance remain required.

**Historical Windows Server evidence:** `6fcce17` / `248b7d08` passed **798 tests** on Server 2025. [Original record and scope](docs/validation/windows-server-production-team-registration-2026-12-17.json). The [earlier REGSTAT record](docs/validation/windows-server-regstat-dark-2026-12-16.json) retains its own package and scope.

The handover preserves the tested `4607dacd` ZIP. A later documentation commit updates its validation/HANDOVER sidecars without rebuilding that ZIP.

Use the [production readiness review](docs/PRODUCTION-READINESS.md), [hardening guide](docs/HARDENING.md) and [performance measurements](docs/PERFORMANCE.md) for the deployment record. Measurements and earlier validation retain their stated versions and scopes. Site acceptance covers the actual server, camera, network, identity, restore, startup and alert destinations. The readiness review is not an independent SOC 2 attestation.

## License

PlateLog is available under the [MIT License](LICENSE). Third-party dependencies retain their own licences.
