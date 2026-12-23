# PlateLog deployment overview

Use one reviewed release for acceptance testing and production. Installation is offline and source remains readable.

## What IT needs

| Item | Requirement |
| --- | --- |
| Windows | Supported/licensed Windows Server 2025 x64 |
| Python | Approved **CPython 3.15.3 x64**; reference libraries **SQLite 3.53.4 / OpenSSL 3.5.10** |
| Package | [Windows Setup](../README.md#windows-server-deployment) and its trusted SHA-256 checksum |
| Five-year resources | Plan **8 vCPUs, 32 GB RAM, 120 GB OS + 6 TB usable local SSD data**; **24 TB usable separate backups** under the [one-photo sizing assumptions](SERVER-SIZING.md) |
| Identity | **Local Service** by default; approved non-admin service identity for alternate supervision |
| Name/certificate | Internal DNS name and trusted Server Authentication certificate; generated fallback available |

The wizard bundle includes the approved Python installer, guides and the offline application ZIP with its hash-locked wheels. For a manual installation, use the application ZIP and its matching approved Python installer. [Manual installation commands](../IT-COMMANDS.md#1-install-and-start-on-the-server)

The five-year target is **two million passes with photos**, not an established performance rating. Format 2 backups use bounded photo packs; multi-terabyte recovery windows and archive-search concurrency still require target-server acceptance. See the [IT server specification](SERVER-SIZING.md) before approving storage or this retention target. Use a dedicated data volume; local SSD data and separate backup capacity are additional to the OS disk.

## Connections

| Flow | Default | Restriction |
| --- | --- | --- |
| Staff/Admin → PlateLog | **HTTPS TCP 443** | Approved staff networks; internal DNS and certificate trust |
| Cameras → PlateLog | **HTTPS TCP 8766**, off until enabled | Approved source IPs; separate Basic credential per camera |
| PlateLog → report/backup server | Optional **SMB TCP 445** | Approved server only; authenticated storage account and service-context access test |
| PlateLog → Axis/SMTP | Optional configured port | Approved destination and effective outbound allowlist |
| Management/DNS/time/monitoring | Site-specific | Required internal services only; no public internet needed |

See the [architecture diagram](ARCHITECTURE.md) and [IT commands](../IT-COMMANDS.md).

## Deployment sequence

1. Verify the wizard bundle's SHA-256 checksum. Transfer the ZIP to the server and extract it.
2. Open **Start-PlateLog-Setup.cmd**, choose certificate management and set a unique **14+ character** Admin password. Use separate application, configuration and local data paths. Setup creates the fresh data folder.
3. Check the **PlateLog** startup task under the approved non-admin service identity and verify trusted HTTPS from a staff PC.
4. Sign in as **admin** and create **User accounts**. Staff sign-in starts required; Admin can explicitly make it optional under **Access & security**, preserving accounts and passwords. Approve the listener's network audience before allowing public viewing. Import the complete vehicle directory and review skips, duplicates and authorisation conflicts.
5. Configure a camera and its HTTPS trust/credential. Re-register matching recovery media after launch/certificate changes. Verify a controlled crossing, time, photo, direction and replay.
6. Test report destinations under the runtime identity, enable daily CSV, configure full backups and prove a restore. Verify startup and share access after reboot.
7. Commission sounds and approved VAPIX/SMTP destinations in **Log only**, then enable required operational rules. Disable commissioning intake after use.

For a gatehouse kiosk, opt the camera into [REGSTAT](REGSTAT.md). Its separate sign-in option defaults off when enabled and exposes that camera's latest registration, Name and PSF to the approved network audience. Admin remains authenticated. [Activity search and export](ADMIN-ACTIVITY.md).

## Storage defaults

**90 days live**, a **daily 02:00** archive job, quarter-grouped files and **90 days of photos** independently. Archives remain searchable and have no automatic expiry. New full-backup schedules default to **every 30 days at 03:00**, **7 successful copies**, and **disabled until configured**. Agree disposal and storage capacity for archives, reports, backups and imported identity records.

For the proposed five-year profile, keep the 90-day live window and set **Keep photos (days)** to **1,827** only after its [backup and workload acceptance requirements](SERVER-SIZING.md#acceptance-before-five-year-retention) are resolved. This does not recover previously expired photos or introduce automatic five-year archive deletion.

## Acceptance and support

Record the exact package/runtime/checksum, owners, camera firmware/app version, network/ACL evidence, trusted TLS, NTP, reboot startup, backup/restore and report results. Keep operational alerts disabled or Log only until their effects are witnessed. Define outage/manual procedures, recovery objectives and upgrade/rollback ownership.

The [production readiness review](PRODUCTION-READINESS.md) describes code controls and remaining site acceptance. [Hardening](HARDENING.md), [backup/rebuild](BACKUP-RESTORE.md) and [performance measurements](PERFORMANCE.md) provide the supporting detail. Historical test results are evidence of their named builds, not automatic approval of another environment.
