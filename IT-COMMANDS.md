# PlateLog IT deployment commands

For a fresh installation, start with [Windows setup](README.md#windows-server-deployment). The wizard uses the included installer files and shows progress, tooltips and a live PowerShell log. The commands below cover manual installation and administration.

**Target:** Windows Server 2025 x64 with CPython **3.15.3**, SQLite **3.53.4** and OpenSSL **3.5.10**. The wizard bundle contains the exact tested `26b3b81` package. See [Windows 11 validation](docs/validation/windows-native-archive-before-backup-2026-12-18.json) and [Windows Server 2025 validation](docs/validation/windows-server-archive-before-backup-2026-12-18.json).

**Release evidence:** the [earlier Server 2025 record](docs/validation/windows-server-production-team-registration-2026-12-17.json) applies to `6fcce17`. Use the matching [readiness record](docs/PRODUCTION-READINESS.md) for site acceptance.

**Deployment:** [Deployment overview](docs/DEPLOYMENT.md) · [System architecture](docs/ARCHITECTURE.md). **Five-year planning allocation:** 8 vCPUs, 32 GB RAM, 120 GB OS, 6 TB usable expandable local SSD data and 24 TB usable separate backup storage. Assumes two million passes, one 1 MB JPEG each and seven retained full backups. **Multi-terabyte recovery and full-history load acceptance are required before approving this target.** [Server specification and limits](docs/SERVER-SIZING.md) · [Measured performance](docs/PERFORMANCE.md).

**Before operational use:** complete the [hardening and site acceptance checks](docs/HARDENING.md). The supported runtime is Python **3.15.3**, SQLite **3.53.4** and OpenSSL **3.5.10**.

## Before you start

- **Files** — Put the approved **offline handover ZIP** and its trusted `.sha256` file in the same server folder. GitHub's **Download ZIP** is source only. IT supplies the approved Python runtime separately.
- **DNS and TLS** — Choose the internal DNS name. Setup offers **IT-managed certificate (preferred)** or **PlateLog-generated certificate (fallback)** with a selectable lifetime; see [certificate options](docs/CERTIFICATES.md).
- **Access** — Allow **TCP 443** from staff networks. Give the runtime account read/execute on the app, venv and base Python installation, read on TLS files, and write on the data folder. Prefer an all-users Python installation; the venv still depends on that runtime.
- **Storage**: use the dedicated data volume for the log and photos. Examples below use `D:\PlateLog\data`; substitute the actual volume and existing paths for maintenance commands. Reserve recovery working space and service-account TEMP capacity as described in the [server specification](docs/SERVER-SIZING.md).

## 1. Install and start on the server

For a fresh install, edit the paths and paste the block into **Administrator PowerShell**. Setup asks for certificate management and a unique **14+ character Admin password**. There is no default administrator password. Keep application, data and configuration folders separate. **The data folder must not already exist, even if empty**; setup creates it.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $Zip = 'C:\Staging\PlateLog-Windows-Offline.zip'
    $Python = 'C:\Path\To\Approved\Python315\python.exe'
    $PythonInstaller = 'C:\Staging\python-3.15.3-amd64.exe'
    $Package = 'C:\Program Files\PlateLog\server'
    $Data = 'D:\PlateLog\data'
    $SiteName = 'platelog.example.internal'
    $Configuration = 'C:\ProgramData\PlateLog\config'

    $ExpectedHash = ((Get-Content -LiteralPath "$Zip.sha256" -Raw).Trim() -split '\s+')[0]
    if ((Get-FileHash -LiteralPath $Zip -Algorithm SHA256).Hash -ne $ExpectedHash) {
        throw 'ZIP checksum mismatch.'
    }
    if (Test-Path -LiteralPath $Data) {
        throw 'Fresh setup needs a data folder that does not exist. Use your upgrade procedure for an existing installation.'
    }

    Expand-Archive -LiteralPath $Zip -DestinationPath $Package
    & (Join-Path $Package 'Setup.ps1') -PythonPath $Python -SiteName $SiteName `
        -DataDirectory $Data -ConfigurationDirectory $Configuration `
        -OfflinePackagePath $Zip -PythonInstallerPath $PythonInstaller
    & (Join-Path $Package 'Install-PlateLogTask.ps1') -SettingsPath (Join-Path $Configuration 'installation.json')
    Start-ScheduledTask -TaskName 'PlateLog'
}
```

The explicit task-install step registers **PlateLog** under **Local Service**, starts at Windows startup and permits one instance. Setup itself does not register a task or change firewall/trust. For a custom runtime identity, use IT's approved supervisor with `Start-PlateLog.ps1 -SettingsPath <active settings>`. The launcher checks the runtime identity and refuses an administrative token.

Use `Get-ScheduledTask -TaskName PlateLog`, `Get-ScheduledTaskInfo -TaskName PlateLog`, `Start-ScheduledTask -TaskName PlateLog` and `Stop-ScheduledTask -TaskName PlateLog` for status/start/stop. Check health after startup and after reboot; a running task alone is not acceptance.

**Certificate options:** IT-managed is selected by default and uses the expiry set by IT. The generated fallback defaults to **365 days**, selectable from **1–730 days**. Setup displays the exact expiry and public certificate SHA-256. Distribute only its public `.cer` to PCs/cameras; renewal of a self-signed certificate requires distributing the replacement. No automatic renewal is configured.

## 2. Check from a staff PC

Use existing CA trust. If needed, deploy the public root through Group Policy (GPO) and run `gpupdate /target:computer` on the test PC. [Microsoft certificate deployment](https://learn.microsoft.com/en-us/windows-server/identity/ad-cs/distribute-certificates-group-policy)

Use the DNS name from Step 1 in the health check.

```powershell
Invoke-RestMethod -Uri 'https://platelog.example.internal/healthz' -TimeoutSec 10 -ErrorAction Stop
```

Expect **ready** in **production** mode. Open `/login`, enter username **admin** and the configured Admin password. `/admin/login` remains an alternate administrator sign-in page. Create each operator login under **User accounts**, for example **Main Gate** and **Reception**. Use separate passwords of at least 14 characters. Staff sign-in starts required. Test an Operator login in a private browser window. Creating the first user account retires legacy **Staff** access. Keep the separate administrator password available. Password reset, Disable and Sign out all sessions end only that account's sessions.

Use **Search settings** in Admin to find a section by name or setting, such as password, SMTP or backup. Choose a result to open it; searching does not change settings.

**Access policy:** under **Access & security → Plate log access**, Admin can enable or disable staff sign-in even when User accounts exist. This preserves the accounts and passwords. With sign-in off, everyone who can reach the staff listener can access the log, Historic Search, details, photos and exports. Admin remains authenticated. Record the approved network scope and test both states in a private browser.

**Display settings:** **System → Time zone** uses a dropdown; it controls displayed times and daily schedules, not NTP or the device clock. Search settings for **history** to find **Site Unregistered history (days)**, which controls the previous-visit count rather than retention.

### Configure a REGSTAT kiosk

1. In **Axis cameras**, edit the camera, enable **REGSTAT**, then save.
2. Choose its independent **Require sign-in for this screen** option. It defaults off; anyone who can reach that URL can then see the latest registration, Name and PSF. Main Plate log sign-in is a separate policy.
3. Use the displayed `/REGSTAT/<camera-id>` link as the start URL in IT's approved kiosk/full-screen browser configuration. No extra listener or camera credential is needed.
4. Set optional red flashing and vehicle sounds, and the display period (default **30 seconds**). Test green, red and blank idle states. A fresh browser may require **Enable sound** once.

[Kiosk setup and behaviour](docs/REGSTAT.md). REGSTAT starts disabled per camera. It goes blank black when a read expires; connection faults remain visible.

**Standalone PC.** Run the [trust helper](examples/Trust-PlateLogCertificate.ps1) as the staff user from the handoff folder. Use IT's approved public DER `.cer` and its verified SHA-256.

```powershell
.\examples\Trust-PlateLogCertificate.ps1 -CertificatePath '.\platelog-ca.cer' `
    -ExpectedSha256 '<approved certificate SHA-256>'
```

## Hand over an operator desk

Open **Live → Monitor cameras** and select this desk's cameras. Confirm the **Monitoring:** label. The browser remembers its selection; **All cameras** automatically includes future cameras. This filters live rows, counters, graph and browser sounds while recording and server-side rules continue for all configured cameras. [Operator guide](docs/CAMERA-MONITORING.md).

## Connect one camera

1. Allow **TCP 8766** from the approved camera IP. The initial setup can include `-EnableCamera`; otherwise enable it in the startup definition. For the built-in task, run the following during the approved restart window:

```powershell
Stop-ScheduledTask -TaskName 'PlateLog'
& 'C:\Program Files\PlateLog\server\Install-PlateLogTask.ps1' `
    -SettingsPath 'C:\ProgramData\PlateLog\config\installation.json' -UpdateExisting -EnableCamera
```

2. [Re-register recovery media](#schedule-full-recovery-backups) with camera transport **https** and the active options/bindings, then run `Start-ScheduledTask -TaskName 'PlateLog'`. Repeat applicable `-EnableCamera` / `-ResumeAfterRecovery` switches whenever updating the task; omitted switches are removed. For another supervisor, use `Start-PlateLog.ps1 -EnableCamera` under the configured runtime identity.
3. Give the camera its own Basic credential in **Admin → Axis cameras**. Set its HTTPS POST URL to `https://<name>:8766/api/axis/<id>/events`.
4. Verify camera trust. Send one controlled pass and check the plate, time and photo.

Keep the same `-SettingsPath` when non-default. This enables camera HTTPS on the saved camera port. For direct Python startup, the equivalent options are `--camera-transport https --camera-port 8766`.

After enabling camera HTTPS or changing launch options, [re-register recovery media](#schedule-full-recovery-backups) with the matching options and restart through the supervisor. Full backups remain unavailable while the active launch differs from its recovery registration.

## Remove a camera

Open **Admin → Axis cameras → Remove**, review the source and confirm. This removes its intake credentials and blocks stale in-flight requests; it does not delete historical passes, photos or archives. History/search can still show its camera name.

Its camera-specific rule is retained **Off**, and pending actions for that source are held, including pending All cameras matches. Re-adding the same camera does not re-enable that retained rule. An action already dispatched cannot be undone. The built-in **Tester** cannot be removed; use its commissioning enable switch instead.

## Renew or change the HTTPS certificate

In Administrator PowerShell from the installed package folder:

```powershell
.\Set-PlateLogCertificate.ps1
```

Choose IT-managed or PlateLog-generated and review the expiry. For a generated replacement, prepare its new public trust on clients. After any TLS asset changes, including managed PEM replacement at the same path, [re-register recovery media](#schedule-full-recovery-backups) with the active files/options, preserving aliases and storage bindings, then restart through the supervisor. Otherwise full backups remain unavailable. See [certificate maintenance](docs/CERTIFICATES.md#renewal).

## Optional VAPIX commands

1. Permit outbound HTTPS only to the approved Axis destination and verify its certificate trust under the runtime identity.
2. In **Admin → Alarm rules**, choose the source, trigger and VAPIX action, then paste the approved timed command URL.
3. Enter the destination device's **Username** and masked **Password**. These may differ from the source camera's POST credentials. Leave Password blank when editing to keep the saved value; it is never displayed back.
4. Save in **Log only**, check a controlled match, then witness the approved physical effect before enabling **Live**.

New passwords are stored as Windows DPAPI machine-protected ciphertext, not plaintext, in the protected database. Keep database permissions restricted. Existing IT-managed environment credentials remain supported without exposing a variable-reference field in this rule editor. A database-only copy cannot transfer those encrypted passwords to a different Windows host; use a [full recovery ZIP](docs/BACKUP-RESTORE.md), which includes the referenced recovery secrets. SMTP authentication remains separate.

## Optional email alerts (SMTP)

1. Allow outbound TCP only to the approved SMTP relay and port.
2. In **Admin → Alarm rules → Email delivery (SMTP)**, enter the relay, port, TLS mode and sender address. Prefer **STARTTLS** or **TLS (implicit)**. Use **None** only for an approved internal IP-authorised relay without a password.
3. If authentication is required, supply `PLATELOG_SMTP_PASSWORD_RELAY` through IT's approved service environment and enter that variable name plus the username in Admin. Restart through the normal supervisor after changing the supplied password value.
4. Select **Test connection**, then **Save SMTP settings**. The test sends no email. Add recipients to a rule, start with **Log only**, and verify a controlled **Live** event before handover.

**Rule triggers:** choose **Site Registered**, **Offboarded User**, **Site Unregistered** or **Blacklisted** for either VAPIX or email. Team assignments qualify for Site Registered. Enabled blacklist entries take priority across all site statuses and work without a CSV: they match only a Blacklisted trigger, suppressing ordinary Registered, Offboarded and Unregistered rule actions. Each passage uses one effective rule. **All vehicles** is a viewer filter, not an alarm trigger.

## Change or reset the Admin password

Operators cannot disable accounts or reset passwords themselves. Five failed Operator attempts cause a five-minute connection-IP cooldown; Admin's separate cooldown also lasts five minutes. Admin can reset or re-enable any user account. There is no fallback administrator password.

Use **Admin → Access & security → Change administrator password**. For a forgotten Admin password, IT can run the interactive local reset below against the active data folder. Existing Admin sessions end.

```powershell
& {
    $Package = 'C:\Program Files\PlateLog\server'
    $Data = 'D:\PlateLog\data'
    if (!(Test-Path -LiteralPath (Join-Path $Data 'platelog.sqlite3') -PathType Leaf)) {
        throw 'Set $Data to the active PlateLog data directory.'
    }
    Set-Location -LiteralPath (Join-Path $Package 'app') -ErrorAction Stop
    & (Join-Path $Package '.venv\Scripts\python.exe') -E -s -B -m platelog admin-password --data-dir $Data
}
```

## Search and export

**Live** monitors incoming reads and refreshes page one every five seconds. Open **Historic Search** to review a fixed time window, starting at **Last 10 minutes**. Set **Timed search**, then press **Search**; time-field edits do not apply until that button is pressed. Search does not poll for new rows. Pagination, other filters and Excel retain the applied window; underlying OCR/import/retention data can still change. **Return to Live** resumes monitoring. Custom fields initially suggest midnight in the site timezone; choose the dates/end time you need. The full To minute is included, not the whole day.

Use **Columns → Direction** and **Columns → View** on Live or Historic Search to show or hide those values; the browser remembers the choices. Direction follows the camera's configured **In/Out** movement and stays **Unknown** on a first **New** read until an **Update** or **Lost** packet supplies it. **Front/Rear** view is independent and uses the latest known camera information; absent or unsupported values are **Unknown**. Column visibility changes presentation only, leaving search scope, exports, monitoring sounds and rules unchanged.

Full timestamps displayed in the browser use **13 December 2026 14:00** in the configured display timezone. Table Date and Time columns remain separate. Payloads, APIs and reports retain machine-readable timestamps, including ISO 8601 and UTC offsets where supplied; the display format does not alter event time.

Open **Export Excel** beside **Columns**, then **Download Excel**. It always includes matching ignored reads, labelled **Ignored** and **Ignore reason**. Photos start unticked and take longer. The entire export is limited to **10,000 passages**, including ignored reads. Photo workbooks split at **5,000 photos or 32 MiB of thumbnails** and download together in one ZIP. Progress and **Cancel export** remain available. [Export safeguards](docs/OPERATOR-GUIDE.md#exports-and-daily-reports).

Excel and nightly CSV reports append **View** as the last column: **Front**, **Rear** or **Unknown**. Existing column positions stay the same. Hiding a column on screen does not remove it from reports. Existing CSV files are preserved; newly generated reports use the added header.

**Vehicle history:** click a registration or photo for the latest **100** exact-registration matches, **25 per page**. Each row shows a thumbnail, **Vehicle Registration**, capture time, camera and status at read. **View all history** opens all retained matches on the same detail page. Current effective OCR determines grouping; ignored reads stay hidden unless blacklisted. New arrivals do not shift open pages; corrections or retention can change them.

**Vehicle activity:** the heading shows 24-hour passage counts for Total, Site Registered, Site Unregistered, Offboarded and Blacklisted. Repeat visits count again. The three site statuses add up to Total; Blacklisted overlaps them. Counts use the selected Camera and current directory/enabled blacklist, independently of table search filters. The line graph is collapsible; heading counters keep updating.

**Sounds** are enabled by default. Live has separate Site Registered and Site Unregistered Mute/Unmute controls. Offboarded uses the latter. Add a vehicle or import a list in Admin to arm those two sounds. Blacklist sound works independently and remains Admin-only. Audio starts automatically when permitted or after the first real click or key press, preserving saved mutes. Use **Resume sound** if prompted.

## Allow sound on managed workstations

PlateLog uses **Web Audio** for its chimes. IT can deploy **AutoplayAllowlist** through the managed browser's policy templates, limited to the approved PlateLog HTTPS origin, for example `https://platelog.example.internal` (include an alternate port if used). [Chrome policy](https://chromeenterprise.google/policies/#AutoplayAllowlist) · [Edge policy](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-policies/AutoplayAllowlist).

1. In Chrome's Google Chrome templates, set **AutoplayAllowlist**. In Edge's Microsoft Edge templates, set **Allow media autoplay on specific sites (AutoplayAllowlist)**. Add only the site's approved origin; keep unrelated/global autoplay settings unchanged.
2. Check the value and status in `chrome://policy` or `edge://policy`, then close and reopen the PlateLog tab. [Chrome verification](https://support.google.com/chrome/a/answer/10407780) · [Edge verification](https://learn.microsoft.com/en-us/deployedge/configure-microsoft-edge).
3. Enable the required categories in **Admin → Audible alerts**, open **Live** and test real chimes on each approved browser build, including a fresh tab without prior interaction. Confirm **Sound on** and workstation volume. Keep the tab visible.

A site's Sound permission is not proof that Web Audio autoplay is allowed. Chrome documents Web Audio's autoplay restrictions; Microsoft's allowlist documentation describes media autoplay, so verify PlateLog's actual chimes on the deployed Edge build. PlateLog starts automatically when permitted, otherwise retries on the first real click/key press and retains **Resume sound** as a fallback. Saved mutes stay muted. [Web Audio behaviour](https://developer.chrome.com/blog/autoplay/#web-audio).

## Manage ignored registrations

Open **Admin → Ignored registrations** to add an exact registration and reason, edit it, disable/enable it or remove it. The list applies to all cameras and is independent of CSV imports. Enabled matches stay out of the viewer, counters and history and suppress ordinary sound/VAPIX/email actions. **Blacklist takes priority.** Evidence follows normal retention and **Last read received** still updates.

**Excel always includes matching ignored reads**; the daily CSV schedule retains its separate **Include ignored reads** option, off by default. Reports identify **Ignored** and **Ignore reason** and include **Device capture time** and **Server received time**, to seconds with UTC offsets. These can describe different packets: earliest device capture versus the first inserted packet’s stored receipt. Synchronise cameras and server to the approved NTP source.

## Schedule daily CSV reports

1. Run PlateLog under its approved supervisor/runtime account. For a UNC destination, allow outbound **TCP 445** only to the approved file server and give its authenticated storage account share/NTFS **Modify** access. Default **Local Service** needs IT-configured authenticated SMB access. A drive mapped in an Administrator's session does not prove service access; keep credentials in Windows or IT's vault.
2. Open **Admin → Scheduled day report**, enter an existing folder such as `\\fileserver\reports\PlateLog`, then select **Test folder**. After it passes, choose the run time, for example **00:05**, and **Include ignored reads** as required. Tick **Enable daily CSV export**, then **Save CSV schedule**. Keep the working local destination until the test passes.
3. Confirm the next `platelog-YYYY-MM-DD.csv` has headers and the previous local day's rows. Recheck after a supervisor restart/reboot. CSV reports are not full recovery backups.

**Activity exports:** open **System**, **User accounts** or **Alarm rules**, choose **Activity search** and a relative period, then **Export activity CSV**. The page shows the latest 100 matching events, 25 per page; exports include up to 10,000 available events. Delivery activity omits routine nonmatches. [Activity log scope](docs/ADMIN-ACTIVITY.md).

## Configure archives and photo retention

1. Open **Admin → Archives**. **90 days live** is the age of data kept in the live database. The archive job runs **each day at 02:00** by default, in the site timezone, moving older eligible passages. **Quarterly** describes the archive files' UTC capture-calendar grouping, not the run frequency.
2. Keep the default local archive folder or enter an approved local data-volume path. Give the runtime identity Modify access and select **Test folder**. UNC shares are not supported for SQLite archive files.
3. Set **Admin → Data & retention → Keep photos (days)** separately; default **90**. Pausing archiving preserves unarchived records. Archives have no automatic expiry.
4. Test an older-date search in **Historic Search**, vehicle history and Excel/CSV output. Matching archives are included automatically; no manual restore is needed for an ordinary search. Back up the main database, all recorded quarter-file locations and photos together. A destination change affects new quarters; it does not move existing files. [Archive recovery and behaviour](docs/ARCHIVING.md).

## Schedule full recovery backups

1. Keep the approved installation ZIP and Python installer at their registered paths. Setup's `-OfflinePackagePath` and `-PythonInstallerPath` options register them for recovery; the application must match that ZIP.
2. Open **Admin → Backups**. Enter an approved destination, select **Test folder**, choose the interval, run time and retained-copy count, then enable and save. New schedules default to **every 30 days at 03:00**, **7 successful full copies**, and **Off until configured**.
3. Confirm **verified and saved**. Enabling after today's run time starts one catch-up backup; otherwise select **Back up now** for a test. Wait for an active job to finish. Keep a trusted copy of its SHA-256 separately. Protect backups: they include personal data, notification credentials and TLS private keys; PlateLog does not encrypt them.

Use a separate protected volume or backup server. For UNC shares the runtime identity needs share/NTFS access; Local Service normally cannot authenticate remotely. CSV reports and quarterly archives are not complete recovery backups.

On Windows, use a short destination path and verify one complete backup. **Test folder** checks access; a full backup also checks that its generated filenames fit the server's path limits.

**Standalone Windows share:** IT first provisions a dedicated non-administrator storage account and a persistent, signed/encrypted SMB global mapping restricted to the runtime account, SYSTEM and Administrators. Add these two options to the registration command below, using the exact approved share root and the storage account's full SID:

```powershell
        --backup-storage-root '\\backup-server\PlateLogBackups$' `
        --backup-storage-sid 'S-1-5-21-<storage-server-account-domain>-<account-RID>' `
```

The SID is an identity, not a password; obtain the actual value from IT. Store the SMB credential in Windows, never in this command or application configuration. Recreate the mapping and re-register this binding after restore. [Storage permissions and recovery notes](docs/BACKUP-RESTORE.md#standalone-windows-backup-share).

**Existing installation / after upgrade or certificate change:** re-register the reviewed assets in Administrator PowerShell, using the active paths and launch options. The example enables camera HTTPS; use `off` if it is disabled. Include every configured `--staff-alias` and preserve any existing `--backup-storage-root` / `--backup-storage-sid` binding; registration replaces the recovery descriptor. The storage-binding options apply to full backups, not daily CSV reports.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $Package = 'C:\Program Files\PlateLog\server'
    Set-Location -LiteralPath (Join-Path $Package 'app')
    & (Join-Path $Package '.venv\Scripts\python.exe') -E -s -B -m platelog recovery-register `
        --settings 'C:\ProgramData\PlateLog\config\installation.json' `
        --package-zip 'C:\Staging\PlateLog-Windows-Offline.zip' `
        --python-installer 'C:\Staging\python-3.15.3-amd64.exe' `
        --camera-transport https --timezone Australia/Sydney --replace
    if ($LASTEXITCODE) { throw 'Recovery registration failed; review the active paths and launch options.' }
}
```

Restart through IT's normal supervisor so the application loads the registration. A changed or missing registered asset disables full backups until it is reviewed and registered again.

## Restore on a fresh server

From the approved offline handover folder on a fresh server in **Administrator PowerShell**, use a target path that **does not exist** and the independently retained backup SHA-256. Do not create the target folder first. The optional `-PythonPath` uses an existing approved runtime that matches the backup; omit it to install the matching bundled official runtime into the new target.

```powershell
.\Restore-PlateLog.ps1 -BackupPath 'D:\Recovery\platelog-full-<timestamp>-<id>.zip' `
    -BackupSHA256 '<trusted backup SHA-256>' -TargetDirectory 'D:\PlateLog-Restored' `
    -PythonPath 'C:\Program Files\Python315\python.exe'

& 'D:\PlateLog-Restored\package\Install-PlateLogTask.ps1' `
    -SettingsPath 'D:\PlateLog-Restored\config\installation.json'
Start-ScheduledTask -TaskName 'PlateLog'
```

This recreates the environment offline and starts in **Recovery hold**: staff access only, camera intake and automated jobs paused. Verify sign-in, counts/photos, an archived Search and an export. IT then checks DNS/certificate trust, NTP, source/report/backup paths, permissions, firewall and startup. After acceptance, stop the owned task and update it with **`-UpdateExisting -ResumeAfterRecovery`**, repeating **`-EnableCamera`** if previously used; then start it again. For another supervisor, add `-ResumeAfterRecovery` to its approved command. Nothing reconfigures DNS, firewall, trust or startup automatically. [Full recovery checklist and exclusions](docs/BACKUP-RESTORE.md).

## Download diagnostics

**Admin → Diagnostics → choose a period → Download diagnostics ZIP.** Use 24 hours, 2 days, 3 days or all available retained history. Copy the ZIP through the approved transfer process. Nothing is uploaded automatically.

If PlateLog will not start, edit the paths and run this from PowerShell. It uses only Python's standard library and also works with a missing or unreadable database. The output folder must exist; existing files are never overwritten.

```powershell
& {
    $Package = 'C:\Program Files\PlateLog\server'
    $Data = 'D:\PlateLog\data'
    $Output = 'C:\Staging\platelog-support.zip'
    & (Join-Path $Package '.venv\Scripts\python.exe') -I -S -B `
        (Join-Path $Package 'app\platelog\diagnostics.py') --data-dir $Data --days 1 --output $Output
    if ($LASTEXITCODE) { throw 'Diagnostics export failed. Check the paths, permissions and output filename.' }
}
```

Change `--days 1` to `2`, `3` or `all`. Detailed logs keep up to **30 days or 8 MiB** and begin with this version. The ZIP contains runtime versions, safe settings summaries, counts, job outcomes, error types/codes and code locations. Passwords, number plates, photos, raw payloads, addresses and file paths are excluded. `health.json` reports unreadable or limited history. It is a support file, not a database backup.

**CSV imports:** open **Admin → Registered vehicles**. **Current directory** searches registration, Name or PSF and filters status, with 25 vehicles per page and all linked people/conflicts. **Add vehicle** previews one new vehicle and rejects existing registrations. **Import list** accepts an uploaded CSV/XLSX or pasted CSV: preview totals, then confirm. **Scheduled refresh** replaces the directory daily. The default **Replace entire list** removes absent vehicles, including manual additions; a failed refresh preserves the current directory. Cardholder imports in **Add** mode replace a matching plate's linked people: include everyone who should remain linked.

Headers: `Cardholder Name,PSF #,Vehicle,Cardholder Authorised`. Without a Team assignment, **Yes** = **Site Registered**, **No** = **Offboarded User**; absent = **Site Unregistered**. Name and PSF are optional and hideable on the log; keep PSF as text. Commas separate plates and spaces are removed. **Skipped entries** and **Duplicate registrations** retain source-row details for the latest 30 imports. Multiple Name/PSF records show **Shared vehicle**; click for linked people. Mixed Yes/No remains Site Registered with a conflict warning. Names/PSF appear in exports and details, not diagnostics or Tester downloads. [Directory guide](docs/OPERATOR-GUIDE.md#site-registration-directory).

**Team vehicles:** in **Admin → Team vehicles**, add a Team Name and registrations separated by commas or new lines. Each registration belongs to at most one Team. An assignment grants **Site Registered**, even for imported **No** or missing records, and survives CSV Replace. Displays, Excel and scheduled CSV reports use **Team vehicle: Team Name** with blank PSF; details retain imported cardholders. Removing an assignment restores imported status, or Site Unregistered when absent. Recorded status-at-read history is unchanged. Blacklist alert priority still applies. [Team guide](docs/OPERATOR-GUIDE.md#team-vehicles).

**Blacklist:** use **Admin → Blacklisted vehicles** to add a registration, reason/operator instructions and Enabled. No expiry date. CSV imports leave it intact. Operators click the flagged registration or photo to see the reason. The rounded whoop-whoop chirp defaults on; only **Admin → Audible alerts** can disable it or preview it with **Test blacklist sound**. Main-page mute buttons leave this alert armed. Browser sound permission and a visible tab are required. Blacklisting does not operate an output automatically; configure an explicit **Blacklisted** rule where required. [Details](docs/OPERATOR-GUIDE.md#blacklisted-vehicles)

`START-HERE.md` and `docs/HARDENING.md` inside the ZIP cover deployment, acceptance and rollback.

**Commissioning sender:** use **Admin → Axis cameras → Tester**; enable commissioning intake, save, then select **Download Tester**. Extract the ZIP and run **Start-AxisSender.cmd**. Its server and dedicated credential are already configured. Allow camera HTTPS from the approved test workstation and retain certificate trust. Enable **Commissioning intake** before downloading; it is disabled by default and can be turned off without deleting its protected credential. Rules exclude its events unless an Admin selects **Tester only** or **All cameras → Include Tester**; Live mode can then operate outputs or send email. Start in Log only. Its passes remain in normal logs and reports under `platelog-tester`. Tick **Mix in registered plates** and **Include offboarded vehicles** to cycle sampled Registered, Offboarded and generated absent registrations. Download again after directory or Team changes. The server's current Team, directory and blacklist policy determines effective status; a saved sample can change classification. Names and PSF come from server records. **Offboarded User** is a separate rule trigger; Site Unregistered requires no current directory or Team authorisation, with blacklist priority retained.

The Tester displays the paired server and camera port separately. Port **8766** is the default. Download a fresh Tester if the endpoint changes. Use a workstation that can reach that port and trusts the HTTPS certificate for the displayed name or IP. Follow the workstation certificate setup above for a PlateLog-generated certificate, then reopen Tester.

Choose **Direction** and **View**, then **Send passage**. The Tester sends **New → Update** as separate POSTs for one track, with the JPEG only on New. Set **Interval (seconds)** before starting auto-send. The default is 5 seconds and the range is 1 to 3,600. Auto-send mixes all four In/Out and Front/Rear combinations. **Preview packet** selects a complete New or Update JSON packet for inspection, copying or saving. Completed passages count once in PlateLog. Errors or uncertain delivery stop auto-send without retry.
