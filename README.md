# <img src="platelog/assets/platelog-mark.png" alt="" width="40" height="40"> PlateLog

**[Download Windows Setup](https://github.com/l19mxb/platelog/releases/download/wizard-v3-firewall-renewal/PlateLog-Setup-Wizard-v3.zip)**

For an offline install, save the [published ZIP checksum (SHA-256)](https://github.com/l19mxb/platelog/releases/tag/wizard-v3-firewall-renewal) in a text file on the USB alongside the ZIP. Paste that checksum if **Verify PlateLog Setup** appears.

PlateLog records Axis licence-plate reads for live monitoring, historic search and reporting. The Windows Setup ZIP includes the wizard, application, Python installer, optional Windows Firewall rules and PDF install guide for Windows Server 2025 x64. Staff access uses HTTPS on TCP 443. The offline application passed a fresh install and reboot with Python 3.15.3 and SQLite 3.53.4. [Windows Server validation](docs/validation/windows-server-2026-12-22-tester-audio.json) · [Previous launcher validation](docs/validation/windows-setup-single-download-2026-12-22.json)

## Windows Server deployment

1. Verify the downloaded ZIP against the SHA-256 shown on the [Windows Setup release page](https://github.com/l19mxb/platelog/releases/tag/wizard-v3-firewall-renewal) or supplied by IT.
2. Transfer the ZIP to the server and extract all files into a folder beside it.
3. Double-click **Start-PlateLog-Setup.cmd**. If **Verify PlateLog Setup** appears, use **View the published SHA-256** to find the checksum, then paste it and choose **OK**. In the wizard, choose **Install PlateLog**.

[Windows Setup instructions](deploy/windows-server/wizard/README.md) · [Update an existing installation](docs/OFFLINE-UPDATES.md)

<img src="docs/images/register.png" alt="PlateLog live vehicle log and activity chart" width="800">

## Documentation

- [Operator guide](docs/OPERATOR-GUIDE.md) for the vehicle log, directory, reports and commissioning.
- [Deployment overview](docs/DEPLOYMENT.md) for server requirements, connections and site acceptance.
- [Documentation index](docs/README.md) for IT commands, recovery, security, performance and release evidence.

PlateLog is available under the [MIT License](LICENSE).
