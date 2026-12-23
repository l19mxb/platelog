# PlateLog operator guide

Use this guide after [setting up PlateLog](../README.md). For server configuration, workstation access and maintenance, see the [IT commands](../IT-COMMANDS.md).

## Live and Historic Search

**Live** refreshes page one every five seconds. **Monitor cameras** selects the cameras for that browser's rows, counters, graph and sounds. All sources continue recording, and **All cameras** includes newly configured sources. **Clear filters** also clears the monitoring selection. [Camera monitoring](CAMERA-MONITORING.md)

**Historic Search** supports relative periods and custom dates while Live continues recording. Search retained live and archived records by registration, camera, site registration and time. Click a registration or photo to see up to **100 recent passes**, **25 per page**. Select **View all history** for the remaining retained matches.

**Searching vehicle records…** shows that a manual search is in progress. **Admin → System** contains the time-zone selector and **Site Unregistered history (days)**. Search Admin settings for **history** to find this option. The history window controls the previous-visit count, independently of retention.

Use **Columns** to hide or show Name, PSF, History, Camera, Direction, View, Make, Model and Colour. The main table shows the capture date as **DD/MM/YYYY**. **Direction** is In, Out or Unknown. **View** is Front, Rear or Unknown. The server clock and **Last read received** help identify stale intake. Synchronise cameras and Windows to the site's approved NTP source. The time-zone setting controls how PlateLog displays the time.

Manage sources in **Admin → Axis cameras**. **Remove** asks for confirmation, removes the source's intake credentials and holds pending actions. The source's camera-specific rule goes to **Off**, and its historical passes and photos remain searchable. The built-in Tester remains available for commissioning.

Camera activity shows the last event PlateLog accepted and the last new passage for each configured source. Set **Warn after no events** to a threshold longer than a normal traffic gap, or leave it at **0** to turn off that camera's silence warning. Event-only cameras can be quiet without a fault. The Tester never clears a warning for another source.

The **!** beside the Live clock opens current warnings, including stale cameras, stale Live data, overdue reports and interrupted backups. Signed-in staff see the issue. Administrators can open the relevant settings from the panel.

![PlateLog Live vehicle log and activity chart](images/register.png)

## Sign-in and REGSTAT kiosks

Use **Admin → Access & security → Plate log access** to require or disable staff sign-in. PlateLog keeps saved user accounts and passwords when this setting changes. With staff sign-in off, anyone who can reach the staff listener can use Live, Historic Search, vehicle details, photos and exports. Admin always requires authentication. Follow IT's access policy and approved network scope.

For a gatehouse display, enable **REGSTAT** for a camera in **Admin → Axis cameras**, then open `/REGSTAT/<camera-id>` in the managed kiosk browser. Each camera's REGSTAT screen starts disabled. When enabled, its separate sign-in option defaults to off. Main PlateLog access follows its own policy. [REGSTAT setup and access](REGSTAT.md)

The screen shows Name and PSF above a large registration. The colour panel shows green for **Site Registered** and red for **Site Unregistered**, **Blacklisted** or **Offboarded User**, alongside the written status. Flashing is optional, and sound follows the configured PlateLog tones. The display goes black after the default **30-second** period. Connection and sign-in faults stay visible. The browser may require an initial **Enable sound** click.

## Site registration directory

Open **Admin → Registered vehicles**.

- **Current directory** searches Vehicle Registration, Name or PSF and filters by Site Registered or Offboarded User. It shows 25 vehicles per page, their linked people and any Yes/No conflicts.
- **Add vehicle** previews one registration before adding it and checks for duplicates to protect shared records.
- **Import list** accepts CSV/XLSX uploads or pasted CSV with headers. Review the preview before confirming.
- **Scheduled refresh** replaces the directory daily from a CSV file.

Use the headers `Cardholder Name,PSF #,Vehicle,Cardholder Authorised`. For vehicles without a Team assignment, **Yes** means **Site Registered**, **No** means **Offboarded User**, and an absent plate means **Site Unregistered**. PlateLog takes Name and PSF from the directory. Keep PSF as text. Separate multiple registrations with commas. PlateLog removes spaces within plates.

The default **Replace entire list** removes absent vehicles, including manual additions. A failed refresh preserves the directory. In **Add** mode, the import updates the entire list of people linked to each matching plate. Include everyone who should remain linked.

**Skipped entries** and **Duplicate registrations** retain source-row details for the latest 30 imports. Multiple linked people appear as **Shared vehicle**, with all linked records in the vehicle details. Mixed Yes/No records show Site Registered with a conflict warning. Treat the plate read as a record of the vehicle only.

## Team vehicles

Open **Admin → Team vehicles**. Enter a **Team Name** and registrations separated by commas or line breaks. Edit the team to rename it or change its registrations. A registration belongs to one team at most. Remove it from its previous team before assigning it elsewhere.

Teams are managed manually and persist through CSV imports, including **Replace entire list**. PlateLog Live, Historic Search, REGSTAT, Excel and scheduled CSV reports show **Team vehicle: Operations** with a blank PSF. The vehicle details retain the imported cardholders and PSFs.

**Team vehicles are Site Registered**, even when the CSV says Authorised = No or has no record for that registration. Blacklist status takes priority for sounds, kiosks and alarm rules. A blacklisted vehicle matches only a Blacklisted rule trigger. Removing a team assignment returns current status to the imported authorisation records or to Site Unregistered if no record exists. The import, authorisation values and passage history are retained, and new reads use the current policy. Full backups include team assignments.

## Blacklisted vehicles

Admins maintain a registration, reason or operator instructions, and an Enabled flag. Open a flagged vehicle to see its reason. Blacklist status is independent of site registration, and Admin controls the blacklist alert separately from the main-page mute controls. Browser audio permission and workstation sound settings also apply.

**Ignored registrations** suppress exact matching reads in the viewer and ordinary alerts, while PlateLog retains the evidence. Blacklist status takes priority. Excel includes matching ignored reads and their reason. Scheduled CSV reports have a separate inclusion setting.

## Exports and daily reports

**Export Excel** uses the selected search scope and includes archived matches. Photos are optional. Exports support up to **10,000 passes**. Photo exports split into workbooks at **5,000 photos or 32 MiB of prepared thumbnails** and download together in one ZIP. You can monitor progress or cancel the export. Narrow the search if it reaches a thumbnail or download limit.

Reports include **Device capture time**, **Server received time**, **Direction** and **View**, including columns hidden in the browser. Device capture time is the earliest recorded capture. Server received time is the receipt of the first inserted packet. The export includes UTC offsets and shows both times to the second.

**Admin → Scheduled day report** schedules a headered CSV for the previous local day. Test the destination under the service identity before saving it, especially for UNC shares. [Daily CSV and network-folder setup](../IT-COMMANDS.md#schedule-daily-csv-reports)

## Archives and backups

- **90 days live** by default. Passages older than this configurable window move into searchable archives.
- **02:00 daily** by default in the site timezone. Archive files are grouped by UTC capture-calendar quarter.
- **90 days of photos** by default. Photo retention is independently configurable. Archiving preserves passage records after photo expiry.

Archives are retained indefinitely. Search, history and exports include matching archived records automatically. Keep SQLite files on local storage. [Archiving](ARCHIVING.md)

Admin shows **Photo storage** in decimal GB. Archive status shows progress for the current phase and an **Archived files** count. A percentage appears when the phase has a reliable total.

Use **Admin → Backups** to schedule full recovery sets to a protected destination. New schedules default to **every 30 days at 03:00** with **7 successful copies** retained. Adjust the interval and retention count independently. The schedule starts disabled. Register the exact deployment ZIP and approved Python installer before enabling it. Full backups include data, photos, archives, configuration, credentials and private keys. Protect them with site-approved encryption and permissions. Use the full recovery set to restore PlateLog. [Backup and restore](BACKUP-RESTORE.md)

## Alert rules and commissioning

Rules select a camera scope and a status (**Site Registered**, **Offboarded User**, **Site Unregistered** or **Blacklisted**) and send an approved **VAPIX** command or **SMTP** email. Start in **Log only**. Confirm actual relay operation or inbox delivery before switching a rule to **Live**. Unconfirmed actions require manual review.

For VAPIX, use the destination device's **Username** and masked **Password** fields. Leave the password field blank when editing to keep the current password. Windows protects new saved passwords with DPAPI. Use a complete protected [recovery backup](BACKUP-RESTORE.md) when rebuilding on another host. SMTP uses its own credential settings.

**Recent delivery activity** shows matches, delivery attempts and faults. Admin, user-account and delivery activity each show the latest **100 matching events**, **25 per page**, with relative-time search and CSV export. [Activity logs](ADMIN-ACTIVITY.md)

### Commissioning Tester

The Tester starts disabled and is available only to Admin. The download requires staff HTTPS and an enabled HTTPS camera listener. Camera HTTPS uses **TCP 8766** by default. Ask IT to enable the listener and allow the commissioning PC to reach it. [Camera HTTPS setup](../IT-COMMANDS.md#connect-one-camera)

1. Open **Admin → Axis cameras** and find **Tester (built in)**.
2. Tick **Enable commissioning Tester** and click **Save Tester setting**.
3. Click **Download Tester** in the same row. If Windows marks the approved ZIP and IT policy permits it, select **Unblock** in the ZIP's **Properties** before extraction. Extract the whole ZIP and run **Start-AxisSender.cmd**. If the workstation requires signed software, ask IT for an approved signed Tester and launch method.

The paired PowerShell GUI already has its dedicated camera credential and endpoint. Choose vehicle details and an optional JPEG, or mix generated data with imported registrations. Each simulated passage sends **New → Update** with one optional photo. Auto-send cycles In/Out and Front/Rear without overlapping requests.

Tester events appear in the normal log and reports. Rules match them only when the Tester is explicitly selected. Keep rules in **Log only** during commissioning and disable the Tester when finished. Protect the download because it contains an intake credential and may contain registration samples. [Sender instructions](../examples/AXIS-SENDER.txt)

## Troubleshooting

In **Admin → Diagnostics**, download 24 hours, 2 days, 3 days or all retained diagnostic history. The download excludes raw camera payloads, registrations, photos, credentials and file paths. If PlateLog cannot start, follow the [offline diagnostics instructions](../IT-COMMANDS.md#download-diagnostics).
