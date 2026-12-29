# PlateLog offline Windows Server setup

Supported deployment: **Windows Server 2025 x64**, **CPython 3.15.3**, **SQLite 3.53.4** and **OpenSSL 3.5.10**. The package contains readable source and 16 hash-locked wheels. The server needs no internet connection.

Read the [deployment brief](../../docs/DEPLOYMENT.md), [production readiness checklist](../../docs/PRODUCTION-READINESS.md) and [IT commands](../../IT-COMMANDS.md). IT supplies the approved Python installer separately. Use an all-users Python installation that the runtime account can read and execute.

For a guided fresh install with optional Windows Firewall rules, use the [v3 offline setup preview](https://github.com/l19mxb/platelog/releases/tag/wizard-preview-v3) and [IT install guide](https://github.com/l19mxb/platelog/releases/download/wizard-preview-v3/PlateLog-IT-Install-Guide.pdf). The release ZIP contains the exact v3 scripts. See the [wizard documentation](wizard/README.md) for setup details.

## 1. Install

Verify the ZIP against its independently supplied SHA-256. Extract **PlateLog-Windows-Offline.zip** into a new application folder, for example `C:\Program Files\PlateLog\app`. Open **Windows PowerShell as Administrator** there:

```powershell
.\Setup.ps1 -PythonPath 'C:\Program Files\Python315\python.exe' `
    -SiteName 'platelog.example.internal' `
    -DataDirectory 'C:\ProgramData\PlateLog\data' `
    -ConfigurationDirectory 'C:\ProgramData\PlateLog\config' `
    -OfflinePackagePath 'C:\Staging\PlateLog-Windows-Offline.zip' `
    -PythonInstallerPath 'C:\Staging\python-3.15.3-amd64.exe'
```

Setup requires a new Admin passphrase of **14+ characters**. There is no default Admin password. Staff sign-in starts required; Admin creates the operator accounts after startup and can explicitly change main access under **Access & security**, preserving those accounts. Optional access opens the log, searches, photos and exports to the listener's network audience; Admin remains authenticated. Existing data and configured installations are never overwritten.

Per-camera [REGSTAT kiosks](../../docs/REGSTAT.md) start disabled and have an independent sign-in option. Configure them in **Axis cameras** and open the displayed link in IT's approved kiosk browser.

Choose an **IT-managed certificate** (preferred), supplying its PEM chain and matching key. The DNS name must be in SAN. A **PlateLog-generated certificate** is available as a fallback; its default lifetime is 365 days, selectable from 1–730 days. [Certificate setup and renewal](../../docs/CERTIFICATES.md).

Setup uses only bundled wheels. It grants the runtime read/execute on the application/configuration and Modify on the separate data folder. It does not create firewall rules, change Windows trust, register a task or start PlateLog.

## 2. Register and start

For the default **Local Service** runtime:

```powershell
.\Install-PlateLogTask.ps1
Start-ScheduledTask -TaskName 'PlateLog'
Get-ScheduledTaskInfo -TaskName 'PlateLog'
```

The explicit task helper rejects an existing PlateLog task/service, starts at boot and permits one instance. It requests three failure restarts one minute apart. Administrators can validate configuration without starting it using `Start-PlateLog.ps1 -VerifyOnly`. Actual startup must use the configured non-administrator identity.

For another service account, pass `-RuntimeAccount` during setup and use IT's approved supervisor. The built-in task helper supports Local Service only. Verify application, certificate and remote-folder permissions under the actual runtime identity.

## 3. Accept the installation

IT configures internal DNS, approved inbound firewall scopes and client certificate trust. Staff/Admin HTTPS uses **443**, bound to **0.0.0.0**. Camera HTTPS uses dedicated **8766**, disabled until enabled explicitly in the supervisor command.

From an approved staff PC:

```powershell
Invoke-RestMethod 'https://platelog.example.internal/healthz' -ErrorAction Stop
```

Expect **ready** in **production** mode. Open `/login`, sign in as **admin** with the chosen passphrase, then create operator accounts. For a self-signed fallback, distribute only the public `.cer` with the [workstation trust helper](../../examples/Trust-PlateLogCertificate.ps1) and the verified SHA-256. Never distribute the private key.

The built-in **Tester is disabled by default**. Enable it deliberately in Admin for commissioning, download the paired sender, and return it to disabled afterward. Keep alarm rules **Off** or **Log only** until the real camera and destination have passed acceptance. Tester credentials are generated per installation and are never included in this offline ZIP.

For cameras, re-register the recovery media with camera transport `https`, stop the PlateLog task, then use `Install-PlateLogTask.ps1 -UpdateExisting -EnableCamera` and start the task again. This updates only the validated stopped task for the same package/settings. Repeat applicable flags on each explicit update; unrelated or running tasks are rejected. Re-register matching recovery media after changing camera transport, aliases or other launch options. Preserve any existing backup-storage binding. [IT commands](../../IT-COMMANDS.md).

## Recovery and maintenance

For an existing installation, use [Offline Windows updates](../../docs/OFFLINE-UPDATES.md). The release ZIP defines supported direct upgrades and any required intermediate release. Use the elevated updater during a maintenance window.

Full backups require the exact installed ZIP and approved Python installer registered during setup. Use Admin's **Test folder** under the real service identity before saving an export or backup destination. A mapped drive in an interactive session does not establish service access.

`Restore-PlateLog.ps1` restores into a fresh local folder in recovery hold. It does not start listeners or enable background jobs. By default it runs the approved offline Python installer. To use an already approved runtime without changing Windows installer registration, supply `-PythonPath` for the exact version recorded by the backup package; a missing or mismatched runtime is rejected before publishing data. Older approved recovery archives remain supported. Register the restored task using its new `-SettingsPath`, start it in hold, and validate certificates, external paths and saved rules. After acceptance, stop it, run `Install-PlateLogTask.ps1 -UpdateExisting -ResumeAfterRecovery` with the same settings path, then start it. Repeat `-EnableCamera` where required. [Backup and restore](../../docs/BACKUP-RESTORE.md).

Renew certificates with `Set-PlateLogCertificate.ps1`, prepare client trust, re-register matching recovery media and restart through the approved supervisor. Renewal is manual.

Check Task Scheduler history and `Get-ScheduledTaskInfo` for startup failures. Use `Start-PlateLog.ps1 -VerifyOnly` for configuration/runtime diagnostics and Admin's support download for application errors. Prove reboot startup, real-camera ingestion and a full restore before live acceptance.

## Build the offline package

On the connected staging workstation, with the reviewed commit and approved wheel directory:

```powershell
python deploy/windows-server/build_offline.py --wheels C:\Staging\wheels --output C:\Staging\PlateLog-Windows-Offline.zip
```

The builder freezes one committed revision and writes a complete manifest, source/runtime inventory and companion checksum. Existing release files are never overwritten. Legacy deployment scripts and historical security reports remain in the source repository; they are excluded from this production package. Retain the acceptance evidence matching the delivered build.

### Audit the release dependencies

[Windows dependency audit](https://github.com/l19mxb/platelog/actions/workflows/windows-dependency-audit.yml) runs weekly and when the Windows wheel inventory or audit definition changes on the default branch. It checks all 16 exact package versions used in the offline ZIP against the OSV advisory database.

Before publishing a Windows release, push the candidate's `wizard-*` tag to run the audit for that commit. For a manual run, select the candidate branch or tag and enter the full source commit from `SOURCE-REVISION.json` as the expected commit. Publish the draft only after the audit passes and its commit and one of its logged inventory SHA-256 values match that file in the application ZIP. The workflow logs both digests to account for Git's Windows line-ending conversion. Investigate any reported advisory or scan failure before publication. GitHub runs the check online, so the Windows installer and target server can stay offline.
