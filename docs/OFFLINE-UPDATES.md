# Offline Windows updates

Use **Admin → Updates** to see the installed release, check a candidate and review the outcome of the last update. Windows Administrator access is required to apply the update. Use an approved maintenance window because the web interface and camera intake pause during the cutover.

## Prepare an update

1. Obtain the approved `PlateLog-Windows-Offline.zip` and its SHA-256 through the IT release process. Transfer the ZIP to the isolated server through your approved channel.
2. In **Admin → Updates**, select the ZIP and enter its independently supplied SHA-256. PlateLog checks the complete archive and shows the installed and incoming versions. When an intermediate release is required, obtain that release first. A ZIP without a supported upgrade declaration is install media only.
3. Confirm a recent, verified **full recovery backup** on protected storage. Keep the previous package and runtime media. Allow space on the local server for a temporary copy of the application and cold copies of the data and configuration. Photos can make this copy large. Estimate the outage with your actual data volume.
4. Fill in the independently approved SHA-256 in the command displayed in Admin. Run it from Windows PowerShell as Administrator. For a staged update on the default installation the command uses `Update-PlateLog.ps1 -UseStaged -ExpectedSha256`. The local console shows progress while Admin is offline.

On an existing release without **Admin → Updates**, first verify the full candidate ZIP against the approved SHA-256, then extract it to a protected local folder. Run its `Update-PlateLog.ps1` with `-PackageZip` pointing to the original verified ZIP and provide `-ExpectedSha256`. Use `-SettingsPath` for a non-default installation. This path is for the supported Windows production task running under Local Service. Custom supervisors and runtime changes need an approved migration procedure.

## Verify and recover

The updater rechecks compatibility and the approved media independently of Admin. It retains the old package and cold data/configuration copies. The retained data keeps its original filesystem permissions for rollback. The updater validates the candidate with staff access restricted to loopback and camera intake and background jobs paused. After verification it resumes the normal startup task and records the result for Admin.

If the candidate fails before normal operation resumes, the updater attempts to restore the prior application and data. If normal startup has already been attempted, or rollback cannot be completed, it preserves the available data and reports that IT must review the state. Look in the installation’s protected `update-recovery` configuration folder for the transaction journal and the local transcript path. Use the matching prior release and database backup for a manual rollback and reconcile any passages received after that backup. [Full recovery procedure](BACKUP-RESTORE.md).

After an approved update, verify HTTPS from a staff PC, sign in, find a known older passage and photo, and send one controlled camera read. Confirm the next scheduled backup and report after resuming normal operation. Retire old rollback copies through the site’s storage and retention process after acceptance.

## Release compatibility

Use an exact source commit from an approved Windows package for each `--upgrade-from` argument when building the target ZIP. Use `--upgrade-via SOURCE:INTERMEDIATE` to require an intermediate release. The intermediate release must itself be listed as supported by the target. This updater keeps the approved Python, SQLite and OpenSSL versions. A release label such as `1.2.0` helps staff identify the package, while the compatibility check uses its exact release ID.

Test both direct jumps and blocked paths on restored data before declaring compatibility. Include the oldest supported release in the test plan. Validate startup and recovery on the same Windows Server and Python family used for the site.
