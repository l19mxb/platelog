# <img src="platelog/assets/platelog-mark.png" alt="" width="40" height="40"> PlateLog

**[Download Windows Setup](https://github.com/l19mxb/platelog/releases/download/wizard-preview-v3/PlateLog-Setup-Wizard-v3.zip)**

PlateLog records Axis licence-plate reads for live monitoring, historic search and reporting. The v3 setup preview is for fresh offline installs on Windows Server 2025 x64. It includes the wizard, application, approved Python installer and optional Windows Firewall rules. Staff access uses HTTPS on port 443 by default. Full fresh-install acceptance is pending.

## Windows Server deployment

1. Verify the downloaded ZIP against the approved [SHA-256 checksum](https://github.com/l19mxb/platelog/releases/download/wizard-preview-v3/PlateLog-Setup-Wizard-v3.zip.sha256).
2. Transfer the ZIP to the server and extract the whole bundle.
3. Double-click **Start-PlateLog-Setup.cmd** and follow the wizard.

[IT install guide (PDF)](https://github.com/l19mxb/platelog/releases/download/wizard-preview-v3/PlateLog-IT-Install-Guide.pdf) · [Update an existing installation](docs/OFFLINE-UPDATES.md)

<img src="docs/images/register.png" alt="PlateLog live vehicle log and activity chart" width="800">

## Documentation

- [Operator guide](docs/OPERATOR-GUIDE.md) for the vehicle log, directory, reports and commissioning.
- [Deployment overview](docs/DEPLOYMENT.md) for server requirements, connections and site acceptance.
- [Documentation index](docs/README.md) for IT commands, recovery, security, performance and release evidence.

PlateLog is available under the [MIT License](LICENSE).
