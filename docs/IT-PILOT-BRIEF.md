# PlateLog: IT pilot brief

**Historical proposal and evidence.** This document describes the earlier evaluation build. Use the [current deployment overview](DEPLOYMENT.md), [production readiness review](PRODUCTION-READINESS.md) and [IT commands](../IT-COMMANDS.md) for the supported release. Original dated results below remain unchanged.

**16 December interface update:** fresh staff sign-in remains required, with an explicit Admin option to make it optional while retaining User accounts. REGSTAT is a separate per-camera opt-in kiosk display with its own access choice. Admin remains authenticated. Use the [REGSTAT guide](REGSTAT.md) and [activity guide](ADMIN-ACTIVITY.md); these additions are not a new SOC 2 assessment or physical-device acceptance.

[System architecture diagram](ARCHITECTURE.md) · [IT commands](../IT-COMMANDS.md)

**Proposal updated 15 December 2026:** a time-limited evaluation with one Axis camera and up to ten staff browsers; superseded by the deployment overview above.

PlateLog receives camera events, displays a live vehicle log, checks an imported registration list, and exports Excel and daily CSV reports. The application is readable Python/PowerShell source; third-party wheels include compiled dependencies.

## Requested server

**Superseded allocation:** this historical table assumed 90 days of photos. For the current two-million-pass target with five years of photos, use the [server specification](SERVER-SIZING.md), including its unresolved software scaling requirements.

| Item | Starting allocation |
| --- | --- |
| Operating system | Windows Server 2025 x64; tested runtime **Python 3.15.2 / SQLite 3.53.4** |
| CPU | **4 modern vCPUs**; consider 8 for frequent concurrent full-history searches |
| Memory | **8 GB RAM**; 16 GB preferred if available |
| OS disk | **80 GB**, SSD-backed |
| Data disk | **200 GB**, SSD-backed, expandable, local volume inside the VM |
| Network | **1 Gbps LAN**; required internal services only, no public internet access |
| Expected traffic | **7,000 passages/week**, up to **ten desks**, mostly monitoring |
| Default storage policy | **90 days live**; a **daily 02:00 job** moves older passages into files grouped by **UTC calendar quarter**. Photos **90 days** independently. Archives have no automatic expiry. |

This allocation needs acceptance testing on IT's VM. The benchmark host had eight logical processors. Photo sizing assumes one image per passage; extra images increase storage. [Benchmarks and sizing assumptions](PERFORMANCE.md)

## Network and installation

| Flow | Default | Site decision |
| --- | --- | --- |
| Staff/Admin browsers to PlateLog | **HTTPS TCP 443** | Internal DNS name, trusted certificate, approved staff networks |
| Cameras to PlateLog | **HTTPS TCP 8766**, enabled explicitly | Approved camera IPs and a separate credential for each source |
| PlateLog to a report/backup share | Optional **SMB TCP 445** | Approved file server only; authenticated access under the runtime identity |
| PlateLog to Axis/SMTP destinations | Optional, disabled until configured | Approved destination, port, credential and effective egress rule |

Use an **IT-managed certificate** and internal DNS. The generated fallback needs manual client trust and renewal. IT supplies the approved Python runtime separately. Install the **offline handover ZIP**; GitHub's **Download ZIP** is source only.

The PowerShell setup wizard defaults to **Local Service**. IT configures the supervisor/startup task, permissions and firewall; setup does not register a service or task. [Server/workstation commands](../IT-COMMANDS.md) · [Certificate steps](CERTIFICATES.md)

## Operator controls

The compact page groups clock, last read and Sign out in the header. Vehicle activity shows 24-hour passage counts for Site Registered, Site Unregistered, Offboarded and Blacklisted, plus Total. The three site statuses sum to Total; Blacklisted overlaps them. Repeat visits count again. Counts use the selected Camera and current directory/enabled blacklist. The line graph collapses while heading counters stay visible. Two sound controls provide separate mute choices; blacklist sound remains Admin-only. Open **Export Excel** beside **Columns**, then **Download Excel**; photos start unticked.

Click a registration or photo to see **Vehicle history**: the latest 100 matching passages, 25 per page, with thumbnails, capture time, camera and status at read. **View all history** shows all retained exact-registration matches on the same detail page. New passages do not shift open history pages; OCR corrections and retention can change results.

**Admin → Ignored registrations** hides exact normalised matches across all cameras and suppresses ordinary alerts; blacklist entries take priority. Evidence remains under normal retention, Last read received still advances, and CSV imports do not change the list. Manual Excel always includes matching ignored reads; the daily CSV option is independently off by default; exported rows carry the ignored flag and reason. Reports include **Direction** and **View**, and distinguish earliest **Device capture time** from the first inserted packet's **Server received time**, to seconds with UTC offsets. Synchronise cameras and server to the approved NTP source.

**Scheduled day report:** schedule a CSV of the previous local day under **Admin → Scheduled day report**. For a network folder, IT configures access under the actual runtime identity; select **Test folder** before saving. CSV headers and filenames retain their existing contract. [Report/share setup](../IT-COMMANDS.md#schedule-daily-csv-reports).

**Searchable archives:** Admin controls the daily run time, live-data age and local archive folder. The 90-day live window is independent of the daily schedule and quarterly file grouping. Older-date searches, vehicle history and exports include matching archive records automatically. Agree archive disposal with IT. [Configuration and recovery](ARCHIVING.md).

**Full recovery backups:** Admin schedules complete verified recovery sets to a custom protected folder, with a folder test, retained-copy count and job status. IT registers the matching offline installation media first. The offline restore into a fresh target starts with intake and automated actions held for verification. Backups contain personal data/private keys/passwords and need protected storage and approved encryption. [Backup and rebuild checklist](BACKUP-RESTORE.md).

## Evidence available

| Check | Result and boundary |
| --- | --- |
| 14 December software build | **546 packaged Windows tests passed**, revision `d603168c`, Python **3.15.2** / SQLite **3.53.4**, including View in reports and the paired New → Update Tester. [Receipt](validation/windows-server-view-reports-2026-12-14.json). This is dated evidence for that build, not validation of the current release. |
| Earlier fresh offline restore | Revision `9c9109ee`: **403 packaged tests**, actual fresh-VM restore, held HTTPS/export/native-restart checks. [Original scope and receipt](validation/windows-server-full-backups-2026-12-11.json). The current release has not had another fresh-VM rebuild. |
| Internal security review | **53 synthetic assertions passed** on 3 December; open site/runtime gates remain. [Receipt](validation/windows-server-security-review-2026-12-03.json) |
| Ten monitoring desks | **0.37 s** median live-row response. |
| Eight monitoring, two searching | **0.38 s** live rows; **3.17 s** full-plate searches. |
| Ten searching together | **9.31 s** median; **9.86 s** at the 95th percentile. |
| Camera intake during load | **51 packets / 17 passages / 17 photos** stored; no HTTP errors. |
| Real Axis API | A timed **virtual-input** activation/return to idle was observed. Physical relay wiring remains unverified. |

The historical 1 December `d26d2c1` load test predates Name/PSF. Test the current build on IT's VM. It used **360,000 passages / 1.08 million packets** for **94 seconds** on a laptop. It excludes browser/photo downloads, LAN/TLS, rapid typing and maintenance jobs. It is a short synthetic sample. [Method and limits](PERFORMANCE.md)

**Measured 10,000-passage export on revision `9c1b343`:** **1.55 s** without photos; **68.95 s** with 10,000 photos in a ZIP of two workbooks. One trusted HTTPS run, including server generation, TLS, LAN and download write; validation and native Excel opening excluded. [Method and limits](validation/windows-server-export-2026-12-07.json).

## Agree before live use

1. **Owners:** assign primary/backup contacts, support escalation, trial end date and operational responsibilities, including backups and certificate renewal.
2. **Access/data:** require staff sign-in; approve shared-account limitations, retention, export destinations and support-file handling.
3. **Platform:** approve the release/runtime and current dependency/OpenSSL patch decision; verify firewall rules, TLS, service permissions and time synchronisation.
4. **Acceptance:** prove a real camera crossing, reboot startup, backup/restore, daily reports and monitoring. Agree recovery time/data-loss targets. Commission email/relay actions separately; keep them **Off** or **Log only** meanwhile.

The **3 December** [SOC 2 readiness review](SOC2-READINESS.md) has four High-priority site gates and open Medium items, including the OpenSSL patch decision. One Medium diagnostics reporting defect was fixed. It is not certification or an independent audit. Use the [hardening guide](HARDENING.md) to record decisions.

**Demo:** **Admin → Axis cameras → Tester → Download Tester**. Tick both registration options to cycle Site Registered, Offboarded User and Site Unregistered with photos. Auto-send also mixes In/Out and Front/Rear. Name and PSF come from the server import. Keep its credential/registration snapshot private. Use **Log only**; explicitly included Tester events can operate real destinations in **Live** mode.
