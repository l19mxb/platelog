# Server sizing: five-year retention

**Planning target:** approximately **2 million vehicle passes, five years of photos and 10 concurrent desks**. This remains a planning estimate for production storage and performance.

**Acceptance required:** the packed-photo backup format removes the earlier per-photo ZIP/JSON limits. That does not establish multi-terabyte backup duration or concurrent archive-search performance. Review the matching recovery validation record and complete the site checks below before approving this retention target.

## Proposed IT allocation

Assume **one retained JPEG per pass, averaging 1 MB**. AXIS New/Update events and multiple `ImageArray` entries can retain more JPEGs per pass. The count fixture uses one New packet and one JPEG per pass; measure the real photos/pass ratio and average JPEG size before accepting the allocation:

| Component | Planning allocation |
| --- | --- |
| OS/runtime | Licensed, supported Windows Server 2025 x64; approved CPython 3.15.3 x64 |
| CPU | **8 modern, reserved vCPUs** |
| RAM | **32 GB** |
| OS disk | **120 GB SSD**, with backup-validation TEMP on the data volume, or additional OS space for its database copy |
| Data disk | **6 TB usable local SSD**, expandable |
| Backup storage | **24 TB usable, separate protected storage**, assuming 7 retained full copies plus the next backup |
| Network | **1 Gbps staff LAN**; consider **10 Gbps for bulk backup traffic**, subject to measured storage throughput |

Capacities are usable space presented to Windows after storage protection overhead. The data and backup figures include **25% free space**. Backups must survive loss of the application server. A faster link is not a guarantee that a nightly backup will finish.

Keep SQLite databases on local volumes. Browser clients connect through HTTPS; they must not open SQLite files on a share. [SQLite WAL requirements](https://www.sqlite.org/wal.html). These workload allocations exceed Windows minimum requirements, but still require a site test deployment. [Microsoft hardware requirements](https://learn.microsoft.com/en-us/windows-server/get-started/hardware-requirements).

## Retention profile

Fresh-install photo retention remains **90 days**. After the acceptance gates below are resolved, the intended five-year profile uses **Keep photos: 1,827 days** in Admin, allowing for leap years. Keep **90 days live**, with nightly archiving into quarterly files. Archived passages have **no automatic expiry** and remain searchable; this is not an automatic five-year deletion policy. Expired photos cannot be recovered by increasing the setting later.

Full backups default to **7 successful copies**, disabled until configured. A site explicitly retaining 6 copies needs less backup capacity; do not confuse a site's saved setting with the fresh-install default. Photo expiry does not remove photos from older backups.

## Storage calculation

Decimal units: **1 KB = 1,000 bytes; 1 MB = 1,000,000 bytes; 1 TB = 1,000,000,000,000 bytes**. No photo-compression saving is assumed.

Let **P** be retained photo TB. Provisional allowances, not measured forecasts:

- **M = 0.100 TB:** databases, archive files, catalogues and recovery assets.
- **S = 0.100 TB:** local database/archive snapshot staging.
- **T = 0.100 TB:** an additional main-database copy for verification under service-account TEMP.
- **W = 0.050 TB:** journals, logs, exports and update workspace.
- **B = P + M:** approximate size of one full recovery ZIP.

Reserve one additional **B** locally for recovery ZIP handling. This is recovery headroom, not the scheduled backup's current staging method. A restore drill on the same server while keeping its live dataset needs another restored dataset's space; use a separate recovery server or allocate that additional capacity.

**Data capacity = (P + M + B + S + T + W) / 0.75.** This assumes verification TEMP uses the data volume.

**Separate backup capacity = 8 × B / 0.75** for 7 retained copies plus the next; use **7 × B / 0.75** for 6 retained copies. Divide by 0.75 to leave 25% of allocated capacity free.

Approximate requirements for two million passes:

| JPEGs/pass | Average JPEG | Photos P | Local data | Separate backups, 7 retained |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 200 KB | 0.400 TB | 1.667 TB | 5.333 TB |
| 1 | 500 KB | 1.000 TB | 3.267 TB | 11.733 TB |
| 1 | 1 MB | 2.000 TB | 5.933 TB | 22.400 TB |
| 1 | 2 MB | 4.000 TB | 11.267 TB | 43.733 TB |
| 2 | 200 KB | 0.800 TB | 2.733 TB | 9.600 TB |
| 2 | 500 KB | 2.000 TB | 5.933 TB | 22.400 TB |
| 2 | 1 MB | 4.000 TB | 11.267 TB | 43.733 TB |
| 2 | 2 MB | 8.000 TB | 21.933 TB | 86.400 TB |

Measure actual saved JPEG sizes, photos and packets per pass during camera commissioning. Increase allowances if observed growth exceeds the estimate.

## Acceptance before five-year retention

The [dated native backup record](validation/windows-native-backup-scale-2026-12-17.json) identifies current `bf51fec` / `4607dacd` and its 859 tests. The 100,000 and two-million-pass/photo recovery checks passed backup, shipped native restore, independent comparisons and recovered-function checks. These count/integrity checks use 195 byte JPEGs on Windows 11, so representative photo-volume transfer and Windows Server acceptance remain required.

**Historic-search acceptance remains open:** on this two-million-pass fixture, an exact-registration query returning only ten rows took **62.4 seconds**; the ten-row page query took **17.5 seconds** with **40 total matches**. These were sequential Store/API calls, not HTTP or concurrent staff sessions. Agree acceptable latency and test the target server under the intended ten-desk load before approving five-year operation.

New recovery ZIPs use **format 2**: bounded photo packs and a streamed database index replace the per-JPEG ZIP members and in-memory JSON inventory. Packs hold at most **4,096 photos / 256 MiB**; the outer inventory remains bounded to **100,000 members / 16 MiB JSON**. The legacy format 1 reader keeps its original **1,000,000-member / 256 MiB** limits for existing backups. Neither limit is a photo-count ceiling for the new packed format.

New backups still read every retained photo, verify the completed set and hash the complete ZIP. Cleanup no longer rereads every retained full copy nightly; it uses protected local receipts and hashes an older recognised copy before removal. Unknown older copies are preserved and require extra capacity. See [verification and retained copies](BACKUP-RESTORE.md#verification-and-retained-copies). Scheduled staging copies databases, archives and assets; photos stream directly into the destination ZIP. Verification also extracts the main database into TEMP. A count-scale test using small JPEGs does not qualify multi-terabyte transfer times or the nightly backup window.

The archive implementation (`platelog/archives.py`) serialises archive-inclusive reads with a process-wide lock and a **one-second acquisition timeout**. Concurrent long historic searches can therefore fail rather than queue successfully. The main database keeps searchable metadata for all retained quarters, even after passages leave the live window.

The [updated 18 December Live HTTP benchmark](PERFORMANCE.md#status-polling-benchmark-after-update-18-december-2026) used ten authenticated sessions over 98,576 live passes within two million retained records. After bounding the status lookup to two indexed candidates, all observed row/status p95 timings were below five seconds, with zero skipped refreshes. Ten rotating searchers measured **0.33 s status p95 / 1.91 s full-plate p95**. The slower original baseline remains published. Shared Windows 11 loopback measurements do not qualify target-server, background-job or concurrent full-history operation. Before production acceptance, test the intended full dataset with:

1. Ten desks searching full history while camera ingestion and live monitoring continue.
2. Scheduled imports, archiving, reports and backups overlapping normal traffic.
3. Full-size backup creation, retention cleanup and restore on a fresh server within agreed windows.
4. Monitoring for disk growth, free space, RAM, latency, rejected requests, failed jobs and clock drift.

Record measured results and revise the allocation before promising five-year capacity.
