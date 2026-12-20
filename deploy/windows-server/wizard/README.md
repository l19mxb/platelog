# PlateLog offline setup wizard

[Download the wizard preview and SHA-256](https://github.com/l19mxb/platelog/releases/tag/wizard-preview-v2) · [IT install guide](https://github.com/l19mxb/platelog/releases/download/wizard-preview-v2/PlateLog-IT-Install-Guide.pdf)

1. Verify the download against the independently approved SHA-256 and transfer the ZIP to the Windows Server. Extract the complete folder.
2. Double-click **Start-PlateLog-Setup.cmd** and approve the administrator prompt. Enter the server address, a new data directory, the TLS certificate choice and the PlateLog admin passphrase.
3. Hover over a setting or press **F1** for help. Select **Install** and follow the progress bar and live PowerShell output. Choose **Open setup log** for the transcript.

The wizard checks the installer media and Python runtime, prepares the installation directories, and registers the Windows startup task. It checks local HTTPS after startup. Use the guide for workstation certificate trust and the HTTPS check from a staff PC.

For an IT-managed certificate, use the protected certificate and key paths approved by IT. Windows Local Service needs read access to the files used at startup.

The preview is a separate launcher for tested Windows installer commit `26b3b8145ddb1af6259107e401116b207b433657`. The wizard worker pins the inner ZIP and Python installer checksums. The inner ZIP provides the application and hash-locked packages. UI, media verification and the local HTTPS probe have been tested. A complete wizard install on a fresh Windows Server VM is the next acceptance step.

[Manual deployment and maintenance commands](../../../IT-COMMANDS.md) · [Tested Windows Server evidence](../../../docs/validation/windows-server-archive-before-backup-2026-12-18.json)
