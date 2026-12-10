# Full recovery backups

Use **Admin → Backups** for a recoverable PlateLog installation. Quarterly archives preserve old passages; CSV/Excel reports and diagnostic ZIPs are not recovery backups.

## Configure the schedule

1. Register the approved offline installation ZIP and Python installer during setup. The installed source and registered release must match. Existing installations need the recovery registration step before full backups are available.
2. Give the runtime account access to an existing destination folder on separate protected storage. A server-local folder works, but does not protect against loss of that server. For a UNC share, use an approved service identity with both share and NTFS permissions; Local Service normally cannot authenticate to a remote share.
3. Open **Admin → Backups**, enter the destination and select **Test folder**. This uses the application's actual runtime permissions.
4. Choose the nightly time and how many successful full backups to retain, then enable and save. Defaults are **03:00**, **7 successful backups**, and **schedule disabled until configured**. Times use the site's display timezone.
5. Select **Back up now** and confirm a successful verified result. This uses the saved destination. Check the latest successful backup regularly and monitor free space separately.

Every backup is a full copy. Allow space for the retained copies plus the next backup and temporary snapshot files. Retained photos usually dominate size; changing photo retention does not remove photos from older backups. Set backup retention and disposal according to site policy.

Files are written inside an installation-specific subfolder of the selected destination. Changing the destination does not move or delete earlier backups; the retained-copy limit applies to the current destination. Keep the old location and its separately retained checksums in the recovery record until IT disposes of those copies.

## Contents

One verified recovery ZIP contains:

- A consistent main SQLite database, including the directory, import review, settings, credential verifiers, rules, audit records and archive catalogue.
- Every required quarterly archive and every retained referenced vehicle JPEG.
- The installation's paired Tester credential, launch configuration, HTTPS certificate/private key and referenced runtime notification secrets.
- The matching readable application/offline dependency package and approved Python installer.
- A manifest of component identities, sizes and SHA-256 checksums.

Camera intake can continue during backup. Photo-file deletion is deferred while the snapshot's evidence is copied; archive moves coordinate with the database snapshot. A missing required archive or retained photo fails the job. Incomplete files are not published as successful backups. Retention removes only this installation's completed backup sets after a new verified backup succeeds.

Backups contain personal data and secrets. They are **not encrypted by PlateLog**. Use protected storage, restricted permissions and IT-approved encryption at rest and in transit. Keep a trusted copy of the backup checksum separately: a checksum detects changed bytes, but does not authenticate an attacker-controlled replacement.

## Rebuild after server failure

1. Prepare a fresh supported Windows Server VM and the trusted handover files. Keep it isolated during recovery.
2. Copy the selected backup to local recovery staging and verify it against its independently retained SHA-256 checksum. Run the restore command from the approved handover package into a **new, empty installation root**. Existing installations are never overwritten.
3. Restore recreates the Python environment offline, verifies the dataset and relocates quarter files into the new data folder. It restores the original IDs, capture/receipt times and recorded classification. It reconstructs protected configuration and runtime permissions; it does not clone machine identity, DNS, firewall rules or a startup task.
4. Start in **Recovery hold**. Staff can inspect the restored log, while camera intake, scheduled jobs and notification workers remain stopped. Check sign-in, counts, photos, an old-date Search, vehicle history and Excel output.
5. IT updates DNS, certificate trust/renewal if necessary, share permissions, source/report/backup paths and its approved startup supervisor. Verify NTP and firewall rules. Resume normal operation explicitly only after the restore checks pass.

The recovery point is the last successful backup: later reads are not recoverable from that set. Photos already expired before backup are not recreated. External CSV publishers, previously generated reports, Windows, domain/service-account credentials and an issuing CA's signing key are not included. The imported directory itself is preserved in SQLite. Arrange those external dependencies separately with IT.

## Acceptance record

Record the release and backup hashes, backup time, restore duration, Windows/Python/SQLite versions, database integrity results, hot/archive/photo counts, certificate identity and the search/export checks. Repeat a restore drill after significant storage, certificate, runtime or schema changes. A successful backup job alone is not proof that a server can be rebuilt.
