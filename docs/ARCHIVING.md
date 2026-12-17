# Searchable archives

PlateLog keeps recent passages in its live database and preserves older passages in quarterly archive files. Archives remain available to Search, vehicle history and exports. Archiving does not replay sounds, relay commands or email alerts.

## What nightly, 90 days and quarterly mean

- **90 days live** is an age window, not a delay between archive jobs. Newer passages stay in live storage; older eligible passages can move to archives.
- **Nightly at 02:00** is the default job schedule, using the configured display timezone. Each run checks for passages that have aged out of the live window.
- **Quarterly** is how files are organised: device capture dates in UTC January–March, April–June, July–September or October–December. The daily job creates or appends to those quarter files; it does not wait until a quarter ends.

Search and reports read matching archives automatically. An archived passage does not need to be restored into the live database to be viewed or exported. Photo retention is a separate setting.

## Configure in Admin

Open **Admin → Archives**.

[View the Archives screen](images/archive-admin.jpg) (synthetic example).

| Setting | Default | Meaning |
| --- | --- | --- |
| Enable automatic archiving | On | Pause or resume new archive jobs. Pausing does not delete records or hide existing archives. |
| Live data window (days) | 90 days | Older eligible passages move out of live storage after their archive copy is verified. |
| Daily archive time | 02:00 | When the job runs each day, in the application's display timezone. |
| Destination folder | Data folder's `archives` subfolder | A local server folder writable by the runtime account. |
| Archive grouping | Calendar quarter | Separate UTC capture-calendar files for Q1, Q2, Q3 and Q4; searches still use the configured display timezone. |

Use **Test folder** before saving a custom destination. The test runs with the application's service permissions. Keep SQLite archive files on a local disk; use an approved backup process to copy them to separate storage.

Changing the destination affects new quarter files. Existing quarters stay at their recorded locations, including later additions to that quarter. Keep those folders available; this setting does not move existing archives.

**Archive status** updates automatically through preparation, verification and moving older passages. The bar and percentage describe the **current phase**, not the whole job or an estimated finish time. When a reliable total is unavailable, the bar is indeterminate. Counts may change as eligible reads arrive. **Archived files** is the job's file counter, not a count of vehicle photos; use the final result to confirm success.

Archives have **no automatic expiry**. Agree their retention and disposal with IT. The old passage-deletion limit does not automatically delete unarchived records after archiving has been adopted, including when archiving is paused or a job fails.

## Photos

**Admin → Data & retention → Keep photos (days)** remains independent. The default is **90 days**. Archiving does not extend a photo's lifetime. Expired photos show **Image expired**; their passage, timestamps and recorded classification remain searchable.

If photos are kept longer than the live-passage period, their retained references remain available to archived details and photo exports. The image files remain in the normal protected data folder. Include that folder in backups.

Keeping five years of photos for two million passes requires the larger storage allocation and recovery acceptance in the [five-year server specification](SERVER-SIZING.md). New backups stream bounded photo packs. The 90-day live window does not cap total metadata: the main database also maintains the searchable archive catalogue.

**Admin → Data & retention → Photo storage** reports saved photo bytes in decimal GB: **1 GB = 1,000,000,000 bytes**. It does not represent the size of databases, archives, reports or full backups, or the disk's free space.

## Search and reports

- **Live** monitors live storage without scanning archive files every five seconds.
- **Historic Search** includes relevant archives automatically for the applied date range. Select **All retained** to search live and archived history together.
- Vehicle details and **View all history** can include archived passages with the normal access, Ignore and Blacklist behaviour.
- Excel and scheduled CSV reports include matching archived passages. The existing **10,000-passage Excel limit** applies to the combined selection; photo workbook splitting remains unchanged.
- Archive access failures produce a clear error. A search or export must not report an incomplete archive selection as a successful empty or partial result.

Original capture time, first server received time, passage/packet IDs and recorded site status are preserved. Current Site status, Name and PSF still come from the current imported directory; they are not proof of who owned or drove a vehicle at the time of an old read.

Removing a configured camera does not remove its archived evidence or historical camera name. Searches and exports can still include its retained reads under the normal retention and access rules.

## Failure and recovery

An archive batch is copied, committed and verified before its live rows can be removed. An interrupted copy can be retried without duplicating passages. Failed or unavailable archive storage leaves unarchived passages in live storage. Admin shows job outcomes; **Diagnostics** includes safe archive configuration, counts and errors without archive paths or vehicle identities.

An archive is part of the retained dataset, not a complete system backup. Use **Admin → Backups** after IT registers the matching offline package, Python installer and protected configuration. It coordinates the main database, all catalogued quarter files and retained photos into one verified recovery set while intake can continue. An online SQLite backup of the main file alone does not capture external archives or pin photos.

The supported restore relocates quarter files into the fresh installation and updates the restored catalogue, without changing the original dataset. It starts in **Recovery hold** with camera intake and automated jobs paused. Do not point a test copy at live archive storage. Verify database integrity, counts, archived searches, timestamps and an export before accepting recovery. [Full backup and rebuild procedure](BACKUP-RESTORE.md).
