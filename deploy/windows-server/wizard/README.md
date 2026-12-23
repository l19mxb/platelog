# PlateLog offline setup wizard

[Download Windows Setup and its SHA-256](https://github.com/l19mxb/platelog/releases/tag/wizard-v3-operations-rehearsal)

1. Download the setup ZIP and keep the SHA-256 shown on the release page or supplied by IT. Verify the ZIP, transfer it to the Windows Server and extract the complete bundle beside the original ZIP.
2. Double-click **Start-PlateLog-Setup.cmd**, approve the administrator prompt and select **Install PlateLog**. Enter the server address, a new data directory, the TLS certificate choice and the PlateLog Admin passphrase.
3. In the firewall-enabled wizard, optionally select **Allow staff HTTPS (443)** or **Enable camera HTTPS (8766)**. For each rule, select **Any** to allow every reachable source, or enter approved IPv4 addresses or subnets separated by commas. Hover over a setting or press **F1** for help.
4. Select **Install** and follow the progress bar and live PowerShell output. Choose **Open setup log** for the transcript.

If Windows marks the extracted files as downloaded, **Verify PlateLog Setup** asks for the approved SHA-256. Paste the 64-character hash from the separate checksum file and choose **OK**. The launcher checks the ZIP and the extracted setup files before opening the wizard. If prompted for the original ZIP, select the file you downloaded. Sites that require signed PowerShell scripts need an IT-signed setup package.

The wizard checks the installer media and Python runtime, prepares the installation directories, and registers the Windows startup task. It checks local HTTPS after startup. Use the guide for workstation certificate trust and the HTTPS check from a staff PC.

Both firewall options start off for sites where IT manages firewall policy. The staff option creates an inbound TCP 443 rule for the supplied addresses. The camera option enables the camera listener and creates a separate inbound TCP 8766 rule for the supplied addresses. The address restrictions apply across all Windows Firewall profiles. If a rule is blocked by Group Policy, the wizard keeps PlateLog running and records the firewall warning in the setup log. Verify the connection from an approved workstation after setup.

To use the Tester, enable camera HTTPS and allow TCP 8766 from the commissioning PC. Then open **Admin → Axis cameras → Tester (built in)**, select **Enable commissioning Tester**, and click **Save Tester setting**. **Download Tester** appears after both settings are in place. On the commissioning PC, extract the whole Tester ZIP and run **Start-AxisSender.cmd**. Follow **TESTER-START-HERE.txt** for launch and Windows policy guidance. [Enable camera HTTPS on an existing installation](../../../IT-COMMANDS.md#connect-one-camera).

For an IT-managed certificate, use the protected certificate and key paths approved by IT. Windows Local Service needs read access to the files used at startup.

The wizard pins the application ZIP and Python installer checksums. The current rehearsal package uses commit `b47ec8c75aa7d390f246c048fed0f0af451504c0` and passed 41 isolated tests on Windows Server 2025. The offline wheels are hash-locked. A clean wizard install, setup recovery and reboot still need rehearsal for this build.

[Manual deployment and maintenance commands](../../../IT-COMMANDS.md) · [Previous launcher tests](../../../docs/validation/windows-setup-single-download-2026-12-22.json) · [Windows Server install test](../../../docs/validation/windows-server-2026-12-22-tester-audio.json)


## Repair and configure

If an installation stops before completion, reopen **Start-PlateLog-Setup.cmd** from the original approved ZIP. Choose **Resume setup** when available. Setup rechecks the staged files. It asks for the setup details and Admin passphrase again if the app was staged before Python or configuration finished, or retries startup if configuration already completed.

Choose **Clean up failed setup** when the failed step cannot resume. Review the folders and type `CLEAN FAILED SETUP` to move the verified folders aside and remove the failed startup task if it belongs to that attempt. Python, external IT-managed certificates and existing backup ZIPs stay in place. Run Setup again afterwards. Keep the setup log and ask IT to review any folder that Setup cannot identify safely, or a partial Python install that still needs repair.

Setup recovery needs the journal written by this wizard. Keep the logs for failures from earlier installer versions and have IT review those files before reinstalling.

For a completed installation, choose **Repair and configure**. Use the console to check or retry PlateLog startup, add scoped firewall rules, reset the PlateLog Admin passphrase, or renew a PlateLog-generated HTTPS certificate.

Choose **5. Renew the PlateLog-generated HTTPS certificate**, confirm, and choose its lifetime. Distribute the replacement public certificate to staff workstations and cameras that trust the current certificate, then choose **2. Start or restart PlateLog**. If full backups are configured, re-register the recovery assets. For IT-managed certificates, ask IT to supply the renewal. [Certificate maintenance](../../../docs/CERTIFICATES.md).

## Restore a backup

Use a Windows Setup bundle that includes `Restore-PlateLog.ps1` beside the launcher.

In **Admin → Backups**, record the verified backup filename and save its trusted SHA-256 separately. Copy the backup ZIP to a local drive on the destination server. Open **Start-PlateLog-Setup.cmd**, choose **Restore a backup**, select the ZIP, then paste its saved checksum or use **Load checksum**. Enter a new folder on a fixed local drive with enough space for the restored data. Check the [storage requirements](../../../docs/BACKUP-RESTORE.md) before starting a large restore.

Choose **Restore** and follow the PowerShell progress. Setup verifies the backup and reinstalls the runtime from offline files in the backup. IT can register and start the recovered installation in recovery hold using the commands shown at the end. [Full recovery checklist](../../../docs/BACKUP-RESTORE.md).

## Uninstall PlateLog

Choose **Uninstall PlateLog** from setup or double-click **Uninstall PlateLog.cmd**. Wait for active archive, backup and update jobs to finish first. The console lists the application, data and configuration paths, and the local wizard firewall rules it found.

- **Remove PlateLog and keep data and settings.** Type `REMOVE PLATELOG` to remove the application, setup media, startup task and verified local wizard firewall rules. Keep the data and configuration together for recovery.
- **Remove PlateLog and erase its data and settings.** Type `DELETE PLATELOG DATA` to also erase the displayed data and configuration folders. This includes the SQLite database, photos, archives stored in those folders and PlateLog settings. Verify a recovery backup first if you need any of those records. Run **Start-PlateLog-Setup.cmd** from this bundle to install again.

Enter cancels at either prompt. Separate backup, report and archive locations, IT-managed certificates and the installed Python runtime are retained. If an earlier offline update left recovery copies under the app folder, review and retain those copies elsewhere before a fresh install. Workstation certificate trust is managed separately.
