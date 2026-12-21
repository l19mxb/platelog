# PlateLog offline setup wizard

[Download the wizard preview and SHA-256](https://github.com/l19mxb/platelog/releases/tag/wizard-preview-v3) · [IT install guide](https://github.com/l19mxb/platelog/releases/download/wizard-preview-v3/PlateLog-IT-Install-Guide.pdf)

1. Verify the download against the independently approved SHA-256 and transfer the ZIP to the Windows Server. Extract the complete folder.
2. Double-click **Start-PlateLog-Setup.cmd** and approve the administrator prompt. Enter the server address, a new data directory, the TLS certificate choice and the PlateLog admin passphrase.
3. In the firewall-enabled wizard, optionally select **Allow staff HTTPS (443)** or **Enable camera HTTPS (8766)**. Enter the approved IPv4 addresses or subnets for each option, separated by commas. Hover over a setting or press **F1** for help.
4. Select **Install** and follow the progress bar and live PowerShell output. Choose **Open setup log** for the transcript.

The wizard checks the installer media and Python runtime, prepares the installation directories, and registers the Windows startup task. It checks local HTTPS after startup. Use the guide for workstation certificate trust and the HTTPS check from a staff PC.

Both firewall options start off for sites where IT manages firewall policy. The staff option creates an inbound TCP 443 rule for the supplied addresses. The camera option enables the camera listener and creates a separate inbound TCP 8766 rule for the supplied addresses. The address restrictions apply across all Windows Firewall profiles. If a rule is blocked by Group Policy, the wizard keeps PlateLog running and records the firewall warning in the setup log. Verify the connection from an approved workstation after setup.

To use the Tester, enable camera HTTPS and allow TCP 8766 from the commissioning PC. Then open **Admin → Axis cameras → Tester (built in)**, select **Enable commissioning Tester**, and click **Save Tester setting**. **Download Tester** appears after both settings are in place. [Enable camera HTTPS on an existing installation](../../../IT-COMMANDS.md#connect-one-camera).

For an IT-managed certificate, use the protected certificate and key paths approved by IT. Windows Local Service needs read access to the files used at startup.

The preview is a separate launcher for tested Windows installer commit `26b3b8145ddb1af6259107e401116b207b433657`. The wizard worker pins the inner ZIP and Python installer checksums. The inner ZIP provides the application and hash-locked packages. The released v2 wizard was tested on Windows Server 2025 using a repaired Python 3.15.3 installation. The v3 preview includes the optional firewall settings. The full fresh-install and workstation test are pending.

[Manual deployment and maintenance commands](../../../IT-COMMANDS.md) · [Tested Windows Server evidence](../../../docs/validation/windows-server-archive-before-backup-2026-12-18.json)
