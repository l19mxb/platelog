# PlateLog offline setup wizard

[Download Windows Setup and SHA-256](https://github.com/l19mxb/platelog/releases/tag/wizard-v3-4be60f5) · [IT install guide](https://github.com/l19mxb/platelog/releases/download/wizard-v3-4be60f5/PlateLog-IT-Install-Guide.pdf)

1. Verify the download against the independently approved SHA-256. Transfer the original ZIP and its approved `.sha256` file to the Windows Server. Extract the complete bundle beside those files.
2. Double-click **Start-PlateLog-Setup.cmd**, approve the administrator prompt and select **Install PlateLog**. Enter the server address, a new data directory, the TLS certificate choice and the PlateLog Admin passphrase.
3. In the firewall-enabled wizard, optionally select **Allow staff HTTPS (443)** or **Enable camera HTTPS (8766)**. Enter the approved IPv4 addresses or subnets for each option, separated by commas. Hover over a setting or press **F1** for help.
4. Select **Install** and follow the progress bar and live PowerShell output. Choose **Open setup log** for the transcript.

If Windows marks the extracted files as downloaded, **Start-PlateLog-Setup.cmd** offers to verify the ZIP and the extracted setup files using the approved checksum. If it asks for the ZIP or checksum, select the copies supplied by IT or downloaded from the approved GitHub release. Choose **Yes** to verify the files and open the wizard. Sites that require signed PowerShell scripts need an IT-signed setup package.

The wizard checks the installer media and Python runtime, prepares the installation directories, and registers the Windows startup task. It checks local HTTPS after startup. Use the guide for workstation certificate trust and the HTTPS check from a staff PC.

Both firewall options start off for sites where IT manages firewall policy. The staff option creates an inbound TCP 443 rule for the supplied addresses. The camera option enables the camera listener and creates a separate inbound TCP 8766 rule for the supplied addresses. The address restrictions apply across all Windows Firewall profiles. If a rule is blocked by Group Policy, the wizard keeps PlateLog running and records the firewall warning in the setup log. Verify the connection from an approved workstation after setup.

To use the Tester, enable camera HTTPS and allow TCP 8766 from the commissioning PC. Then open **Admin → Axis cameras → Tester (built in)**, select **Enable commissioning Tester**, and click **Save Tester setting**. **Download Tester** appears after both settings are in place. On the commissioning PC, extract the whole Tester ZIP and run **Start-AxisSender.cmd**. Follow **TESTER-START-HERE.txt** for launch and Windows policy guidance. [Enable camera HTTPS on an existing installation](../../../IT-COMMANDS.md#connect-one-camera).

For an IT-managed certificate, use the protected certificate and key paths approved by IT. Windows Local Service needs read access to the files used at startup.

The wizard pins the application ZIP and Python installer checksums. The current application package uses commit `4be60f52c689e4aa0014d3f487b195ee29796141`, which includes the Tester interval, camera port and audible alert defaults. The offline wheels are hash-locked.

[Manual deployment and maintenance commands](../../../IT-COMMANDS.md) · [Current Windows Server test results](../../../docs/validation/windows-server-2026-12-22-tester-audio.json) · [Modular wizard maintenance tests](../../../docs/validation/windows-server-modular-v3-2026-12-22.json)


## Repair and configure

Open **Start-PlateLog-Setup.cmd** and choose **Repair and configure**. Use the console to check or retry PlateLog startup, add scoped firewall rules, or reset the PlateLog Admin passphrase. Repair needs a complete installation configuration. If setup fails before writing it, keep the setup log and follow the IT recovery procedure.

## Uninstall PlateLog

Choose **Uninstall PlateLog** from setup or double-click **Uninstall PlateLog.cmd**. Wait for active archive, backup and update jobs to finish first. The console lists the application, data and configuration paths, and the local wizard firewall rules it found.

- **Remove PlateLog and keep data and settings.** Type `REMOVE PLATELOG` to remove the application, setup media, startup task and verified local wizard firewall rules. Keep the data and configuration together for recovery.
- **Remove PlateLog and erase its data and settings.** Type `DELETE PLATELOG DATA` to also erase the displayed data and configuration folders. This includes the SQLite database, photos, archives stored in those folders and PlateLog settings. Verify a recovery backup first if you need any of those records. Run **Start-PlateLog-Setup.cmd** from this bundle to install again.

Enter cancels at either prompt. Separate backup, report and archive locations, IT-managed certificates and the installed Python runtime are retained. If an earlier offline update left recovery copies under the app folder, review and retain those copies elsewhere before a fresh install. Workstation certificate trust is managed separately.
