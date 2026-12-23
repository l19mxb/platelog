# <img src="platelog/assets/platelog-mark.png" alt="" width="40" height="40"> PlateLog

**[Download Windows Setup](https://github.com/l19mxb/platelog/releases/download/wizard-v3-operations-rehearsal/PlateLog-Setup-Wizard-v3.zip)** · [SHA-256 checksum](https://github.com/l19mxb/platelog/releases/download/wizard-v3-operations-rehearsal/PlateLog-Setup-Wizard-v3.zip.sha256)

For an offline install, save the ZIP and its published checksum file together before transferring them. If **Verify PlateLog Setup** appears, paste the 64-character hash from the checksum file.

PlateLog records Axis licence-plate reads for live monitoring, historic search and reporting. The Windows Setup ZIP includes the wizard, application, Python installer, optional Windows Firewall rules and PDF install guide for Windows Server 2025 x64. Staff access uses HTTPS on TCP 443.

This rehearsal ZIP passed 41 isolated Windows Server 2025 tests with Python 3.15.3 and SQLite 3.53.4. A full fresh install, setup recovery and reboot still need rehearsal for this build. [Release notes](https://github.com/l19mxb/platelog/releases/tag/wizard-v3-operations-rehearsal) · [Previous full install and reboot validation](docs/validation/windows-server-2026-12-22-tester-audio.json)

## Windows Server deployment

1. Verify the downloaded ZIP against the published checksum or the value supplied by IT.
2. Transfer the ZIP to the server and extract all files into a folder beside it.
3. Double-click **Start-PlateLog-Setup.cmd**. If **Verify PlateLog Setup** appears, paste the hash from the downloaded checksum file and choose **OK**. In the wizard, choose **Install PlateLog**.

[Windows Setup instructions](deploy/windows-server/wizard/README.md) · [Update an existing installation](docs/OFFLINE-UPDATES.md)

<img src="docs/images/register.png" alt="PlateLog live vehicle log and activity chart" width="800">

## Documentation

- [Operator guide](docs/OPERATOR-GUIDE.md) for the vehicle log, directory, reports and commissioning.
- [Deployment overview](docs/DEPLOYMENT.md) for server requirements, connections and site acceptance.
- [Documentation index](docs/README.md) for IT commands, recovery, security, performance and release evidence.

PlateLog is available under the [MIT License](LICENSE).
