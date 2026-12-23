# Full recovery backups

Use **Admin → Backups** for a recoverable PlateLog installation. Quarterly archives preserve old passages; CSV/Excel reports and diagnostic ZIPs are not recovery backups.

## Recorded recovery checks

The [dated native validation](validation/windows-native-backup-scale-2026-12-17.json) identifies the exact package and comparison method. Recovery checks passed with two million passes and photos, including shipped native restore and independent record/photo/archive comparisons. Its 195 byte JPEGs and existing Windows 11 hosts do not establish a new Windows Server installation or representative multi-terabyte backup timing.

## Configure the schedule

1. Register the matching offline installation ZIP and approved Python installer during setup. Keep both files at durable, protected paths readable by the runtime account. Existing installations need the [recovery registration command](../IT-COMMANDS.md#schedule-full-recovery-backups). Re-register and restart after changing the release, certificate or launch options.
2. Give the runtime account access to an existing destination folder on separate protected storage. A server-local folder does not protect against loss of that server. A UNC share needs authenticated SMB access, share/NTFS permissions and support for private Windows file permissions. For standalone servers using Local Service, follow the storage registration below.
3. Open **Admin → Backups**, enter the destination and select **Test folder**. This uses the application's actual runtime permissions.
4. Choose the backup interval, run time and how many successful full backups to retain, then enable and save. New schedules default to **every 30 days at 03:00**, **7 successful copies**, and **disabled until configured**. The interval can be set from **1 to 365 days**. Existing daily schedules stay daily until edited.
5. Confirm a successful verified result. After a successful scheduled backup, the next run is due after the chosen number of calendar days in the site's timezone. Select **Back up now** to test the saved destination on demand. Manual backups leave the scheduled interval in place. Check the latest successful backup regularly and monitor free space separately.

Nightly archiving defaults to **02:00**. When it is enabled, the scheduled full backup starts at or after its own time, once that day's scheduled archive has succeeded. This also applies when both jobs are due after a restart. A failed archive keeps the backup waiting until the archive retries successfully. The last verified recovery copy remains visible in Admin. **Back up now** remains available while waiting and uses the normal snapshot and integrity checks.

Every backup is a full copy. Allow space for the retained copies plus the next backup and temporary snapshot files. Retained photos usually dominate size; changing photo retention does not remove photos from older backups. Set backup retention and disposal according to site policy.

When the destination reports free space, PlateLog checks it against the size of the snapshot before opening a new ZIP. For a dynamically expanding virtual disk, also check the Hyper-V host's physical storage. Free space shown inside the VM can exceed what the host can allocate.

**Large photo collections:** new backups use **format 2**, which streams photos into bounded packs and uses the frozen SQLite database as their index. It avoids one ZIP member and repeated JSON entries for every JPEG. Each pack is limited to **4,096 photos or 256 MiB**, whichever comes first. Every photo is still checked against its database identity, size and SHA-256. Existing **format 1** backups remain readable. Use the matching new restore script for format 2; an older script will reject it. See the [five-year server specification](SERVER-SIZING.md) for capacity assumptions and required acceptance.

The backup ZIP is written directly to the chosen destination. Local staging copies the main database, quarterly files and recovery assets. Photos are read from their retained locations. Verification also needs temporary space for another main-database copy under the runtime account's TEMP location. Keep that space available separately from the retained backup copies.

The status meter reports progress for the current phase. After writing finishes, PlateLog reads the ZIP to verify the members, then reads it again to calculate its whole-file SHA-256. Large backups on SMB spend time in each of those passes, and retention can require an additional read of the older copy being removed. Check the current phase and the last recorded progress before deciding that a job has stopped advancing.

An interrupted backup appears in **Admin → Backups** and the Live warning panel. **Back up now** retries as a fresh snapshot. PlateLog reconciles temporary files it can verify belong to the interrupted job. Keep previous verified backups and ask IT to review any files the status identifies for inspection.

Files are written inside an installation-specific subfolder of the selected destination. Changing the destination does not move or delete earlier backups; the retained-copy limit applies to the current destination. Keep the old location and its separately retained checksums in the recovery record until IT disposes of those copies.

## Verification and retained copies

Every new backup is fully read and verified before success is reported, and its complete ZIP checksum is recorded. Restore independently checks that trusted checksum and every required component/photo before accepting the recovered data.

Cleanup uses protected verification receipts in the data folder's `.backup-receipts` directory. Unchanged file identity allows a previously verified copy to count towards retention without rereading all retained copies after each backup. This is a record of prior verification, not a fresh media-integrity check. Before removing an older recognised copy, PlateLog reads its complete ZIP and requires its SHA-256 to match the local receipt. Changed, unknown or unrelated files are preserved.

**After an upgrade or server rebuild:** older ZIPs without a local receipt are not counted or automatically deleted. Receipts are local runtime state and are not copied into recovery backups. Allow extra destination capacity for those earlier copies; IT must retain, archive or dispose of them through its approved process. Do not delete them merely because a new schedule is enabled. Arrange periodic storage-integrity checks separately from automatic retention.

## Contents

One verified recovery ZIP contains:

- A consistent main SQLite database, including the directory, import review, settings, credential verifiers, rules, audit records and archive catalogue.
- Every required quarterly archive and every retained referenced vehicle JPEG.
- The installation's paired Tester credential, launch configuration, HTTPS certificate/private key, registered public trust bundle when supplied, and referenced runtime notification secrets.
- The matching readable application/offline dependency package and approved Python installer.
- A manifest of component identities, sizes and SHA-256 checksums.

Camera intake can continue during backup. Photo-file deletion is deferred while the snapshot's evidence is copied; archive moves coordinate with the database snapshot. A missing required archive or retained photo fails the job. Incomplete files are not published as successful backups. Retention removes only this installation's completed backup sets after a new verified backup succeeds.

Only referenced notification secrets are copied: saved VAPIX passwords and legacy environment-based VAPIX/SMTP credentials. A password never configured for an inactive rule remains absent and is labelled accordingly; a missing password required by a Live rule fails the backup. A successful folder test checks private permissions as well as writing, reading and removing a test file.

New VAPIX passwords are DPAPI machine-protected ciphertext in SQLite. Copying that database alone to another Windows host does not transfer access to those passwords. The **full recovery ZIP** includes the referenced decrypted password values in its protected recovery-secret component; the restored launcher supplies them when the original machine's ciphertext cannot be decrypted. Protect the entire recovery ZIP, not just the database. SMTP's service-environment configuration is unchanged.

Backups contain personal data and secrets. They are **not encrypted by PlateLog**. Use protected storage, restricted permissions and IT-approved encryption at rest and in transit. Keep a trusted copy of the backup checksum separately: a checksum detects changed bytes, but does not authenticate an attacker-controlled replacement.

## Standalone Windows backup share

Local Service normally cannot authenticate to another computer. IT can provide a persistent authenticated SMB global mapping restricted to the runtime account, SYSTEM and Administrators. Use a dedicated **non-administrator storage account**, SMB signing/encryption, a private firewall scope and an encrypted storage volume. Do not use a storage-server Administrator account or grant access to Everyone.

Register the exact UNC root and the storage account's full SID with the [recovery registration command](../IT-COMMANDS.md#schedule-full-recovery-backups). This is a protected server configuration, not an Admin web setting. PlateLog then checks private permissions against that remote account only within the registered root. Local staging and restored files keep the runtime account's normal private permissions. A different UNC destination needs IT to register its matching root and identity.

Windows manages the SMB credential; it is not stored in the PlateLog registration or recovery ZIP. Record how to recreate the account/mapping in IT's protected credential system. Restore clears the original remote permission binding and leaves its metadata in `recovery-notes.json`. Recreate the mapping and re-register the approved storage root/SID before resuming scheduled jobs on a rebuilt server.

## Rebuild after server failure

1. Prepare a fresh supported Windows Server VM and the trusted handover files. Keep it isolated during recovery.
2. In **Admin → Backups → Restore a backup**, download the latest verified checksum and store it separately from the matching ZIP. To restore an older copy, use the checksum retained for that copy.
3. Get the backup onto the destination server. If PlateLog Admin is available there over HTTPS, choose **Upload and verify** to stage the ZIP in its private local restore inbox. Save the path displayed after verification. The inbox holds one ZIP at a time and requires enough space for it plus 2 GB. If the destination is a bare server or the browser upload is unsuitable, copy the original ZIP to local staging through IT's approved process.
4. On the destination server, open the approved Windows Setup bundle and choose **Restore a backup**. Select the ZIP, supply the recorded SHA-256 and choose a **new target path that does not exist**. The [restore command](../IT-COMMANDS.md#restore-on-a-fresh-server) supports the same recovery workflow from PowerShell.
5. Restore recreates the Python environment offline, verifies the dataset and relocates quarter files into the new data folder. It restores the original IDs, capture/receipt times and recorded classification. It reconstructs protected configuration and runtime permissions; it does not clone machine identity, DNS, firewall rules or a startup task.
6. For isolated browser checks, point the test client's hostname/DNS to the restored server and establish certificate trust. Leave production DNS unchanged. Start in **Recovery hold**: staff can inspect the log, while camera intake, scheduled jobs and notification workers remain stopped. Check sign-in, counts, photos, an old-date Search, vehicle history and Excel output. Use **Clear interrupted upload** when the inbox identifies an incomplete browser transfer, or select the local ZIP directly in Windows Setup. Once Windows Setup finishes, **Remove staged upload** in the Admin inbox releases the space used by that server's upload.
7. IT validates certificate renewal if needed, service-account/share permissions, source/report/backup paths, NTP, firewall rules and its startup supervisor. After acceptance, update production DNS and add **-ResumeAfterRecovery** to the approved start command, including future supervised starts.

Restore defaults to **Local Service** and rebuilds its file permissions. Use the restore command's **-RuntimeAccount** only for an approved account already provisioned on the new server. Windows/domain credentials are not restored. Recovery hold preserves saved rules and schedules; it does not reset them.

The recovery point is the last successful backup: later reads are not recoverable from that set. Photos already expired before backup are not recreated. External CSV publishers, previously generated reports, Windows, domain/service-account credentials and an issuing CA's signing key are not included. The imported directory itself is preserved in SQLite. Arrange those external dependencies separately with IT.

## Acceptance record

Record the release and backup hashes, backup time, restore duration, Windows/Python/SQLite versions, database integrity results, hot/archive/photo counts, certificate identity and the search/export checks. Repeat a restore drill after significant storage, certificate, runtime or schema changes. A successful backup job alone is not proof that a server can be rebuilt.
