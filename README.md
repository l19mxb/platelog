# <img src="platelog/assets/platelog-mark.png" alt="" width="40" height="40"> PlateLog

PlateLog is a prototype for a local Axis licence plate log. It receives camera POST events and provides live plate search, vehicle photos, three-way site registration classification, searchable quarterly archives, Excel exports, scheduled CSV reports and full recovery backups. The [technical design notes](technical-spec.md) distinguish implemented features from future proposals.

## Offline Windows Server pilot

**Start here for IT:** [Pilot meeting brief](docs/IT-PILOT-BRIEF.md) · [System architecture diagram](docs/ARCHITECTURE.md) · [Install and workstation commands](IT-COMMANDS.md) · [Benchmarks and server sizing](docs/PERFORMANCE.md).

**Starting VM request:** Windows Server 2025, **4 vCPUs, 8 GB RAM, 80 GB OS + 200 GB expandable data storage**, SSD-backed, and 1 Gbps LAN. Expected workload: **7,000 passages/week and ten mostly monitoring desks**. This allocation is a starting recommendation; the benchmark host had eight logical processors and the actual VM needs acceptance testing.

**Measured at 360,000 passages / 1.08 million packets:** ten monitoring desks returned live rows in **0.37 s median**; two concurrent full-plate searches in **3.17 s**; ten concurrent searches in **9.31 s**. These are short local synthetic tests, excluding browser/photo downloads and LAN/TLS. [Method, limits and full results](docs/PERFORMANCE.md)

**Security review:** [SOC 2 readiness assessment — 3 December 2026](docs/SOC2-READINESS.md) · [Windows hardening guide](docs/HARDENING.md). Review the open site acceptance gates before live capture.

**Latest functional validation:** revision `d603168c` passed **546 packaged Windows tests** on the offline Windows Server VM. **View** is appended to Excel exports and nightly CSV reports. The Tester sends **New → Update** for one passage with one optional photo, mixing **In/Out** and **Front/Rear** across the three site-registration scenarios. Existing data, settings, credentials and all seven user accounts were preserved; the database schema and schedules are unchanged. [Validation scope](docs/validation/windows-server-view-reports-2026-12-14.json). [Earlier column/browser acceptance](docs/validation/windows-server-vehicle-observations-2026-12-14.json), [Blacklisted-trigger acceptance](docs/validation/windows-server-blacklist-trigger-2026-12-14.json) and [synthetic recovery evidence](docs/validation/windows-server-admin-polish-2026-12-14.json) retain their original scopes. Full backups default Off until configured.

**Measured 10,000-passage export on revision `9c1b343`:** **1.55 s** without photos; **68.95 s** with 10,000 photos in a ZIP of two workbooks. One trusted HTTPS run, including server generation, TLS, LAN and download write; validation and native Excel opening excluded. [Method and limits](docs/validation/windows-server-export-2026-12-07.json).

The [3 December security review](docs/validation/windows-server-security-review-2026-12-03.json) passed 53 additional synthetic security assertions and corrected Tester permission reporting in diagnostics. It was not rerun for this functional update. [Site acceptance gates](docs/SOC2-READINESS.md#findings-and-owners) and the OpenSSL runtime patch decision remain open; this is not SOC 2 certification.

Tested on **Windows Server 2025** with **CPython 3.15.2 x64** and **SQLite 3.53.4**. The offline ZIP includes Python source, local wheels, a hash-locked requirements file and the deployment guide. [SQLite WAL advisory](https://sqlite.org/wal.html#the_wal_reset_bug)

IT supplies the approved Python runtime separately. Use the **offline handover ZIP** for installation; GitHub's **Download ZIP** contains source and requires a separate offline build. Setup uses readable PowerShell/Python source. IT configures the startup supervisor, runtime permissions, firewall rules, backups and certificate maintenance.

- **Staff and Admin** use HTTPS on **TCP 443** by default. Set an alternate staff port with `--port` if IT requires one.
- **Cameras** use HTTPS on **TCP 8766** when enabled. Follow the [single-camera setup](IT-COMMANDS.md#connect-one-camera).

The offline Windows **Setup.ps1** offers [IT-managed certificates (preferred) or a PlateLog-generated fallback](docs/CERTIFICATES.md). The fallback defaults to **365 days**, with a selectable **1–730 day** lifetime. Setup displays expiry and renewal responsibility. The [native setup guide](deploy/pilot/README.md) covers installation and renewal.

### Workstation certificate trust

Use the site's managed certificate policy. Run the [staff PC check](IT-COMMANDS.md#2-check-from-a-staff-pc) before handing over the link.

### Offline troubleshooting

Open **Admin → Diagnostics**, choose **Last 24 hours**, **Last 2 days**, **Last 3 days** or **All available history**, then select **Download diagnostics ZIP**. Copy the ZIP through the site's approved USB or file-transfer process for support. Nothing is uploaded automatically.

The bundle includes runtime versions, safe configuration summaries, event counts, job outcomes and structured errors with code locations. It excludes passwords, number plates, photos, raw payloads, addresses and file paths. Detailed logs start with this version and retain up to **30 days or 8 MiB**, whichever is reached first. **All** includes available retained history; the bundle reports unreadable or limited input. If the web page cannot start, use the [offline diagnostics command](IT-COMMANDS.md#download-diagnostics).

## Searchable quarterly archives

**Admin → Archives** separates three settings:

- **90 days live** is the age window: newer passages stay in the live database; older eligible passages move to archives.
- **02:00 each day** is when PlateLog checks for passages to move, using the site's display timezone.
- **Quarterly files** group archived passages by their device capture date in UTC calendar quarters. This is file organisation, not a job that waits three months to run.

Search, vehicle history, Excel and daily CSV include matching archived passages automatically; no manual restore is needed to search them. Live monitoring uses live storage. Archive failures preserve unarchived records and produce an explicit search/export error.

Photo retention is independent and defaults to **90 days**. Archives have **no automatic expiry**; agree retention and backups with IT. Keep archive files on local storage and back up the main database, every catalogued archive folder and photos together. [Configuration, search and recovery instructions](docs/ARCHIVING.md).

### Full recovery backups

**Admin → Backups** schedules a verified full recovery set to a custom local or supported UNC destination. Configure and test the folder, choose the run time and retained-copy count, then enable the schedule. Defaults are **03:00**, **7 successful backups**, and **Off until configured**. **Back up now** uses the saved destination.

Recovery sets include the main database, quarterly archives, retained photos, protected configuration/certificates/secrets and matching offline installation files. IT must register the approved package and Python installer first. Restore into a fresh target starts in **Recovery hold**, with camera intake and automated actions paused. These sensitive ZIPs are not diagnostic downloads. [Backup and rebuild guide](docs/BACKUP-RESTORE.md).

## Cameras to monitor

On **Live → Monitor cameras**, select one camera, several cameras or **All cameras**. The visible **Monitoring:** label identifies the selected coverage. Rows, counters, the graph and browser sounds follow the selection, which is remembered by that browser. New cameras appear automatically; **All cameras** includes them automatically. Every camera continues recording, and saved alarm rules and scheduled jobs operate independently. [Operator guide](docs/CAMERA-MONITORING.md).

Under **Columns** on Live and Historic Search, toggle **Direction** and **View** to show or hide those values; the browser remembers each choice. Direction is **In**, **Out** or **Unknown**, relative to the camera's configured direction. A first **New** read remains Unknown until an **Update** or **Lost** packet supplies direction. View is the separately reported **Front**, **Rear** or **Unknown**, using the latest known camera information. Missing or unsupported view values are Unknown, and view is not inferred from direction. Hiding columns changes presentation only.

## PowerShell GUI test sender

Open **Admin → Axis cameras → Tester (built in) → Download Tester**. Extract the ZIP and double-click **Start-AxisSender.cmd**. The PlateLog server and Tester credentials are already configured. It requires **Windows PowerShell 5.1**, with **no Administrator access or Python installation**.

Enter a rego, make, model, colour, **Direction** and **View**, or select **Random vehicle**. Editing a field clears the previous preview; select **Preview payload** to inspect your changes. The timestamp defaults to **now at send time**; a manual date/time is also available. Optionally choose a JPEG, inspect the JSON and select **Send passage**. Each passage sends **New → Update** with one shared track and one photo on New; Update populates In/Out without counting a second vehicle. **Preview packet** selects New or Update; **Copy JSON / Save JSON** contain that one complete camera packet. [Sender instructions](examples/AXIS-SENDER.txt)

Tick **Attach a random JPG** to use the ten bundled generic vehicle photos, all with blank number plates. **Choose folder** selects another folder of JPG/JPEG files. Preview shows the photo that will be sent; the next event selects another image. The photo option does not change the vehicle fields or registration you enter. Leave it unticked to choose one JPEG manually or send without a photo.

Select **Start auto-send** for a random vehicle passage immediately, then every **5 seconds**, using the current time and image option. Direction/View cycle through all four **In/Out × Front/Rear** combinations independently of registration status. The accepted count counts completed passages. **Stop auto-send** prevents future passages while the current pair may finish; **Cancel send** also cancels unsent follow-ups. Slow requests never overlap or build up a queue. Any error or unconfirmed response stops auto-send without retry. Closing the tester stops it too. Auto-send is stopped when the tester opens.

Tick **Mix in registered plates** and **Include offboarded vehicles** to cycle through **Site Registered → Offboarded User → Site Unregistered**. Each selected category requires records in the imported directory; unavailable options explain what to import. This applies to **Random vehicle** and auto-send. Admin downloads include separate snapshots of up to 100 active and 100 offboarded registrations, plus generated plates absent from the directory at download. Import vehicles and download a new Tester after list changes. Make, model, colour and photos remain simulated; **Name and PSF # come from the current server import**, never the payload. PlateLog determines each event's actual status from its current directory. The private Tester download contains registrations and its credential; keep it out of public Git and support uploads.

The protected `platelog-tester` camera stays enabled and cannot be deleted or edited. Test passes appear in the log, graphs and exports under that camera and follow normal retention. Relay/email rules exclude Tester by default. To test a saved rule, choose **Tester only** or **All cameras → Include Tester** in Admin; in Live mode this permits real actions. The three site statuses still come from the imported directory.

The sender uses the supplied AXIS Q1700-LE JSON structure and embeds the selected photo. Copy/Save includes the full image; credentials are excluded. HTTPS certificate validation stays enabled. There are no automatic retries. The downloaded folder contains this site's Tester-only credential: keep it within the test team. The source checkout also supports manually configured camera endpoints for advanced testing.

![PowerShell sender with vehicle fields, image picker, timestamp and JSON preview](docs/images/axis-sender.png)

## Local developer preview

The browser demo uses simulated captures to show vehicle photos, live plate search, date and time filters, Excel export with photos, and password-protected application settings.

![Compact Plate log with 24-hour passage counters, line graph and synthetic vehicle reads](docs/images/register.png)

Typing filters the plate log after every keystroke. This synthetic example searches for `L19` and shows the registered `L19MXB` vehicle.

![Plate log filtered to the registered L19MXB demo vehicle](docs/images/register-search.png)

One of the simulated camera captures features `L19MXB`, a nod to PlateLog’s creator.

![Simulated camera capture of a black 2023 Subaru WRX Sportswagon with the L19MXB number plate](docs/images/demo-l19mxb.jpg)

With Python 3.12 or 3.13 installed, run the following from the repository root, then open `http://127.0.0.1:8765/`:

```sh
python -m pip install -r requirements.txt
python -m platelog preview
```

## Run the demo

From this directory, with Python 3.12 or newer:

```sh
python -m pip install -r requirements.txt
python -m platelog demo
```

The demo starts a temporary HTTP server on `127.0.0.1`, sends simulated camera payloads, and shuts down. It uses two fictitious cameras, generated JPEGs marked as synthetic, and a temporary SQLite database. It exits with an error if any expected outcome fails.

| Case | Expected result |
| --- | --- |
| JSON with an embedded JPEG | The saved JPEG matches the original bytes and SHA-256. |
| Replay of the same packet | The receiver returns the original packet and passage IDs. |
| Plate correction arrives after the closing event | The entry shows `DEMO-A01`, direction `in`, three packets, and the original photo. The initial OCR text `DEMO-AO1` remains searchable. |
| A second camera sends multipart metadata and a JPEG | The exit shows `DEMO-B02`, direction `out`, and its own photo, even though both cameras use runtime ID `42`. |
| Unauthenticated photo request and invalid payload | The server returns HTTP `401` and `400` respectively. |

The simulator follows the documented Axis push fields. The multipart fixture represents a JSON part and a separate JPEG. A real payload from the candidate firmware is still needed to confirm wire compatibility, camera authentication, buffering and the passage correlation window. [Axis push event API](https://developer.axis.com/vapix/applications/license-plate-verifier-api/#push-events)

## Keep a local demo running

Set `PLATELOG_DEMO_TOKEN` to the same randomly generated value of at least 24 URL-safe characters in both terminals. Start the server in the first terminal:

```sh
python -m platelog serve
```

Send and verify the synthetic sequence in the second terminal:

```sh
python -m platelog simulate
```

Use the returned passage ID to read its history. For example, in PowerShell:

```powershell
$headers = @{ Authorization = "Bearer $env:PLATELOG_DEMO_TOKEN" }
Invoke-RestMethod -Headers $headers 'http://127.0.0.1:8765/api/passages?camera=demo-entry'
```

The server binds to loopback and stores this mode’s data in `.platelog-data/` by default. The temporary `demo` command is the quickest way to get a fresh run. For the storage and parser regression tests, run `python -m unittest discover -s tests -v`. Developers with Node.js can also run `python tests/run_audible_controls.py` for the browser sound logic checks; Node.js is not needed to run PlateLog.

## Open the browser preview

Run `python -m platelog preview --timezone Australia/Sydney`, then open `http://127.0.0.1:8765/`. **Live** monitors new vehicle reads; **Historic Search** reviews a chosen time window. Type part of a registration to filter as you type; `AO1` also finds the corrected demo entry by its original OCR read. Click a registration or thumbnail for the vehicle photo, packet details and vehicle history. **Columns** remembers your choice of Name, PSF, History, Camera, Make, Model and Colour.

**Live** shows 50 passages per page, newest first. Page one refreshes every five seconds with the selected filters. Older pages pause automatic row updates; **Return to Live** resumes them. The compact header shows server time, Last read received and Sign out. The clock and last-received time keep updating in both tabs, using the configured display timezone.

Displayed full timestamps use **13 December 2026 14:00** in the site's display timezone; table Date and Time columns remain separate. Camera payloads, API values and report timestamps retain their machine-readable formats, including ISO 8601 dates and UTC offsets where supplied. This changes presentation, not the captured or received time.

| Live monitoring | Historic Search |
| --- | --- |
| ![Live monitoring with vehicle sounds and activity](docs/images/live-tab.jpg) | ![Timed-search controls with Last 10 minutes and adjacent Search button](docs/images/search-tab.jpg) |

**Vehicle history** on the passage detail page shows the latest **100** retained passages for that exact registration, **25 per page**, newest first. Each row has a thumbnail, **Vehicle Registration**, device capture time, camera and **status at read**. The chosen event is marked **Selected pass** when listed. **View all history** shows all retained matches on the same page. Matching uses the latest effective OCR registration after normalisation; ignored reads remain excluded unless blacklisted. New passages do not shift open history pages; OCR corrections and retention can change existing results.

![Vehicle history with a visible Vehicle Registration column](docs/images/history-registration.jpg)

**Vehicle activity** on Live shows **Total passes**, **Site Registered**, **Site Unregistered**, **Offboarded** and **Blacklisted** above the 24-hour line graph. Repeat visits count again; duplicate packets do not. The three site statuses sum to Total; Blacklisted overlaps them. Counts use the latest effective OCR, current directory and enabled blacklist, with the selected Camera. Other table filters and Search time windows do not narrow these counters. Heading counts keep updating while the graph is collapsed. Rows and photo borders identify registered, offboarded and unregistered vehicles.

Use **Site registration** in Live or Search to show **All vehicles**, **Site Registered**, **Offboarded User**, **Site Unregistered** or **Blacklisted**. Blacklisted matches the current enabled blacklist across all three site statuses; disabled and removed entries are excluded. It combines with Vehicle Registration and Camera; Search also applies its saved time window. Pagination and Excel exports retain the selected filter, including archived Search/export results. Matching uses the current directory and blacklist, including historical passages whose vehicle was later added or removed. The recorded previous-pass classification stays unchanged. **Clear filters** resets Live; **Reset search** returns Search to its default Last 10 minutes. Table filters do not narrow the camera-scoped 24-hour activity or sounds.

Open **Historic Search** for **Timed search**. It starts at **Last 10 minutes**. Choose **Last…** with 1–3650 minutes, hours or days; a preset; **Today**; **Yesterday**; **All retained data**; or **Custom dates**. Press **Search** to apply the time settings or update the window to now. Editing time fields alone does not change the applied results.

Search uses a fixed time window based on the server clock when you press **Search**. It does not poll for new rows while you review or paginate. Registration, camera and site-status filters keep that applied window. OCR corrections, imports and retention can still change underlying records; this is not an immutable evidence snapshot. **Return to Live** resumes monitoring.

**Custom dates** initially suggests midnight (`00:00`) in the site timezone for both fields. Choose the dates and end time you need, then press **Search**. The full **To** minute is included, not the entire day; clear either bound for an open-ended search. **Today/Yesterday** use local calendar boundaries, including daylight-saving changes. Excel uses the applied window and records its bounds and timezone.

Open **Export Excel** beside **Columns**, choose the photo option, then **Download Excel**. Reports use the applied filters across all pages and **always include matching ignored reads**, labelled **Ignored** and **Ignore reason**, even though Live and Search hide them. **Include vehicle photos** starts unticked and increases export time. Progress, elapsed time and **Cancel export** remain available while you use the page.

The limit is **10,000 passages for the whole export**. Each photo workbook holds up to **5,000 photos and 32 MiB of thumbnails**. PlateLog automatically splits larger photo selections: one workbook downloads as `.xlsx`; multiple workbooks arrive in **one ZIP**, with a count summary. A selection with 10,000 photos normally produces two workbooks; the image-size limit can require more. Missing or expired photos retain their labels, and rows are not dropped during splitting.

PlateLog prepares one Excel export at a time. The complete export also has limits of **128 MiB of prepared thumbnails** and **256 MiB of download data**. If a safeguard is exceeded, choose a shorter **Timed search** or export without photos. Preparation must finish successfully before any workbook is returned; it does not deliver a partial report. Cancellation can wait for an image already being processed to finish.

Both Excel and daily CSV reports include **Device capture time** and **Server received time**, to seconds with ISO 8601 UTC offsets. Capture time is the earliest device capture in the passage; server received time is the stored receipt timestamp of its first inserted packet. These can describe different packets. Server received time is not NIC arrival time or a network-latency measurement; database timestamps retain milliseconds. The table's **Capture time** help explains the source and recommends synchronising cameras and the server to the approved NTP source.

![Excel options with optional photos and ignored reads always included](docs/images/excel-options.jpg)

![Export preparation progress and Cancel export](docs/images/export-progress.jpg)

The browser preview uses a fresh database unless you specify `--data-dir`. The two JPEG fixtures are generated images of front-facing vehicles with fictitious plates. The simulator supplies make, model and colour. Missing fields appear as a dash. Axis documents colour in `vehicle_info`. Make and model require a source that supplies them. A Docker image can serve the same preview:

```sh
docker build -t platelog-preview .
docker run --rm --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m,mode=1777 -p 127.0.0.1:8765:8765 platelog-preview
```

For a LAN demo, publish `8765:8765` and pass `preview --host 0.0.0.0 --allowed-host SERVER_NAME` after the image name. Use the server hostname or IPv4 address in place of `SERVER_NAME`. Anyone who can reach the listener can view and export the sample register.

### Run Docker on an offline Linux server

On an internet-connected machine with Docker, build the image from this repository. Use the same CPU architecture as the destination server.

```sh
docker build -t platelog-preview:latest .
docker save -o platelog-preview.tar platelog-preview:latest
```

Transfer `platelog-preview.tar` to the offline Linux server using your approved file transfer process. With Docker already installed, run these commands from the folder containing the archive.

```sh
docker load -i platelog-preview.tar
docker run -d --name platelog --restart unless-stopped --pull=never \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m,mode=1777 \
  -p 0.0.0.0:8765:8765 platelog-preview:latest \
  preview --host 0.0.0.0 --allowed-host '*'
```

From a desk that can reach TCP port `8765` on the server, open `http://SERVER-NAME:8765/` using the Linux server's hostname or IPv4 address. This setup recreates the synthetic register on restart.

For an empty, persistent instance with camera intake and Admin settings, load the same image archive and run the following on the Linux host. Use a separate container name or stop the temporary demo to free TCP `8765` first. The image runs as UID and GID `65532`.

```sh
sudo install -d -m 0750 -o 65532 -g 65532 "$PWD/platelog-data"
docker run -d --name platelog --restart unless-stopped --pull=never \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m,mode=1777 \
  --mount "type=bind,source=$PWD/platelog-data,target=/data" \
  -p 0.0.0.0:8765:8765 -p 0.0.0.0:8766:8766 platelog-preview:latest \
  preview --host 0.0.0.0 --allowed-host '*' --data-dir /data --no-demo
```

Sign in to **Admin** on TCP `8765` with the initial password `admin`, then set a new password to unlock settings. Register each camera before sending events to TCP `8766`. For scheduled CSV reports, `/data` is writable by default with this setup. An additional destination can be mounted when creating the container.

## Admin

Under **Registered vehicles**, upload a UTF-8 CSV or an `.xlsx` file using the first worksheet. **Download CSV template** provides `Cardholder Name,PSF #,Vehicle,Cardholder Authorised`. Name and PSF are optional; Vehicle and Cardholder Authorised are required for this format. A simple `Plate` column is also accepted and treats every entry as Site Registered without personal details. Format Excel registrations and PSF numbers as **Text** to preserve leading zeros. **Replace entire list** is selected by default. **Preview import** shows additions, metadata/status updates, removals and the active/offboarded totals. Confirm before applying a replacement. **Add to existing list** updates listed cardholder records while retaining absent vehicles; a simple Plate-only Add preserves existing details. Each file supports up to 25,000 rows and registration entries and 4 MiB.

For cardholder exports, `Cardholder Authorised` must contain `Yes` or `No`. **Both are imported**: Yes means **Site Registered**; No means **Offboarded User**. A plate absent from the directory is **Site Unregistered**. Split Vehicle at commas, remove whitespace and uppercase letters. For example, `L19 MXB, ABC 123` supplies `L19MXB` and `ABC123`. Quote fields containing commas:

```csv
Cardholder Name,PSF #,Vehicle,Cardholder Authorised
Alex Example,001001,"L19 MXB, ABC 123",Yes
Taylor Example,001002,XYZ789,No
```

The hideable **Name** and **PSF #** columns use linked cardholders from the current import. When a plate has more than one distinct Name/PSF record, Name shows **Shared vehicle**. Click that label or the registration/photo to see all linked people and their individual status. Identical repeated rows do not create extra cardholders. Sharing is informational and does not change vehicle status or trigger a separate alarm. A plate read does not verify who is driving. A plate linked to both Yes and No remains **Site Registered**, displays **Shared authorisation conflict**, and retains both people for review. Repeated registrations are merged. Other source columns are ignored. Blank entries and punctuation are skipped with row numbers and reasons. Only commas separate registrations; PlateLog does not guess missing separators.

![Synthetic plate log showing Shared vehicle, all three statuses and PSF numbers](docs/images/register-directory.jpg)

[See full shared-vehicle details](docs/images/shared-vehicle-details.jpg).

Name and PSF are independently hideable in **Columns**, with the choice saved in that browser. They are also included in Excel and daily CSV exports, together with current **Site status** and **Status at read**. Keep imports and exports within the site's approved access controls. Diagnostics exclude cardholder names and PSF numbers.

Open **Admin → Registered vehicles → Skipped entries** for the full review after an import. Select a manual upload or scheduled refresh to see its source file, time, result, and every skipped entry with the source row number, original `Vehicle` value, and reason. Results are paginated at 50 entries per page. **Download skipped rows CSV** includes the full original values and reasons, with one row per affected source row. Fix those records in the source system and import the corrected file. The latest 30 runs are retained across restarts, including rejected uploads and failed scheduled refreshes. A failed import keeps the registered list. Detailed skipped values from imports before this update are unavailable.

The adjacent **Duplicate registrations** view lists every source occurrence of a repeated canonical registration, including the first row: **Vehicle Registration**, **Name**, **PSF #**, **Cardholder Authorised**, **Source row** and **Entry**. Review shared vehicles and repeated identical rows here; correct stale records in the source system. Results use 50 source entries per page and share the same 30-run retention. Older imports have no duplicate-row details; run a new import to capture them. Names and PSF remain available in vehicle details and exports. This view does not decide who owns or drove a vehicle.

![Admin duplicate-registration review with synthetic names and source rows](docs/images/duplicate-registrations.jpg)

Use **Scheduled list refresh** to replace the list daily from either CSV format above. Set the refresh time in the plate log's time zone and enter the full source file path on the server or a Windows UNC share. Give the PlateLog service account read access and have the source system publish the finished CSV before the scheduled time, for example by writing a temporary file and renaming it when complete. PlateLog attempts the refresh once per day. It can catch up after a restart on the same day. Admin shows the last successful refresh and any skipped-entry counts and row numbers. If the file is missing, unreadable, has invalid headings or authorisation values, or supplies no valid registrations, PlateLog keeps the current list. The simple `Plate` format also keeps the current list if any plate row is invalid. An all-No file is valid. A successful replacement removes vehicles absent from the file, including offboarded records. Reports and dashboard counts use the current directory.

### Blacklisted vehicles

Open **Admin → Blacklisted vehicles → Add vehicle**. Enter one **Vehicle Registration**, an optional **Reason / operator instructions**, and leave **Enabled** ticked. There is no expiry date. Use **Edit**, **Disable / Enable** or **Remove** to maintain the list; removal requires confirmation. Tooltips explain each field. Spaces are removed and matching uses the same plate normalisation as camera reads. Duplicate registrations are rejected.

An enabled match shows a red **Blacklisted** badge and highlighted row in Plate log. Click the registration or photo to see its reason above the photos. Reasons are plain text and visible to everyone with access to vehicle details. Keep instructions concise and avoid unnecessary personal information.

Blacklisting is separate from **Site Registered / Offboarded User / Site Unregistered** status: a vehicle can be both Site Registered and Blacklisted. CSV imports and passage/photo cleanup do not change the blacklist. The current enabled list applies to retained passages, using their latest OCR registration; changing an entry updates existing flags on the next live refresh. This is not an at-read blacklist history. Admin changes are audited and stale forms cannot overwrite newer edits. Up to 1,000 manual entries are supported.

Blacklisted reads use a distinct **rounded whoop-whoop chirp**, enabled by default and controlled only in **Admin → Audible alerts**. The main page has no blacklist sound card or mute button; manage and test this sound in Admin. Muting both ordinary vehicle sounds leaves it armed. It takes priority over the normal chime, works without a registration CSV and follows the selected camera filter. Browser sound permission and a visible tab are still required. Admin includes **Test blacklist sound**.

Blacklisting alone does not change gate access or existing relay/email rules. A rule must explicitly select **Blacklisted** to act on that flag; the three site-status triggers keep their existing matching. Report formats are unchanged. Diagnostics include its count, effective sound settings and redacted Admin activity, excluding registrations and reasons. Database backups include the list; protect them with the same permissions as the passage database.

![Blacklisted vehicles in Admin, with a synthetic entry and no expiry date](docs/images/admin-blacklist.jpg)

![Operator-visible blacklist reason above the synthetic vehicle photo](docs/images/blacklist-reason.jpg)

### Ignored registrations

Open **Admin → Ignored registrations** to add an exact registration and reason, edit it, disable/enable it or remove it with confirmation. Matching removes spaces, normalises the registration and applies across all cameras. CSV imports do not change this independent list; up to 1,000 entries are supported.

Enabled entries hide matching passages from Plate log, its counters, graph and previous-pass history, and suppress ordinary audible, VAPIX and email alerts. **An enabled blacklist entry overrides Ignore.** Camera events and photos are still stored under normal retention, and **Last read received** still advances. Changing the ignore list does not replay earlier alerts.

![Admin Ignore list for exact registrations and retained reads](docs/images/admin-ignored.jpg)

**Excel always includes matching ignored reads**, labelled **Ignored** and **Ignore reason**. The daily CSV schedule keeps its separate **Include ignored reads** option, off by default. Ignored reads remain hidden in Live, Search and vehicle history; there is no operator visibility toggle.

### Unregistered passage history

The **Plate log** shows **Previous Site Unregistered passes** for vehicles missing from the current site registration list. Site Registered and Offboarded User vehicles show a dash; their visits do not contribute to unregistered history. Use the **History** checkbox beside Make, Model and Colour to show or hide the column; each browser remembers that choice. The default window is **30 days**; change it in **Admin → System → Display → Site Unregistered history (days)**, for example to 90 days.

Each row counts earlier unregistered passages for that plate across all cameras in the rolling window ending at that read, excluding the current passage. A first unregistered visit shows **0**; the next shows **1**. Duplicate payloads and camera updates do not add another passage. Classification is saved against the vehicle list at first receipt; OCR corrections use that same list version. A later CSV import does not rewrite those classifications. Once a vehicle is registered, its history count is hidden on every row. If it is removed from the list later, earlier unregistered visits still count while they remain in the window; registered and offboarded visits never contribute. The status saved at first receipt distinguishes all three categories; upgrading older data preserves its recorded Yes/No classification without guessing historical offboarding.

Older passages without a recorded classification, ambiguous passages and reads received before a vehicle list was available are **unknown**. The column shows unknown counts separately and uses a dash when it cannot confirm any unregistered history. It does not guess historical status from today's list. Counts use retained passage records, so photo expiry does not remove them. Hover, focus or tap the column's help button for the counting rules.

### Audible alerts

In **Admin → Audible alerts**, enable the success chime for registered vehicles and the alert chime for unregistered vehicles. These two normal chimes start off. The separate **Blacklisted vehicle · rounded whoop-whoop chirp** defaults on and can only be disabled in Admin. Use the three **Test ... sound** buttons to check the workstation's audio.

The success chime uses two soft notes. The unregistered alert uses four short, sharper alternating buzzer pulses. **Offboarded User** uses this same ordinary alert and its operator mute control. The blacklist tone uses two short, smooth police-style chirps over about 0.7 seconds. [Listen to the blacklist pattern](examples/blacklist-rounded-whoop-whoop.wav). It takes priority over either normal chime, including for a Site Registered vehicle.

The Live sound strip has separate **Site Registered** and **Site Unregistered** Mute/Unmute controls. Both default to unmuted, subject to Admin availability; each tab remembers its choices through refresh and navigation. PlateLog tries to start audio automatically when browser policy permits it, then retries on your first real click or key press. This preserves existing mutes. If still blocked, **Resume sound** remains available. The status reports Sound on, Muted, Disabled in Admin or waiting; it does not claim playback while blocked. [IT-managed browser audio setup](IT-COMMANDS.md#allow-sound-on-managed-workstations).

Blacklist sound stays controlled in **Admin → Audible alerts**; there is no operator blacklist sound card. Muting both ordinary categories leaves this alert armed, and their saved mute preferences cannot disable it. It works without a registration CSV. All three sounds follow the selected Camera filter. Keep Live visible and allow browser audio to hear new reads. PlateLog waits two seconds for camera corrections; duplicate replays stay quiet. A late OCR correction can upgrade a normal notification to a blacklist alert once. Returning to the tab, reconnecting or enabling a sound starts with new reads.

![Admin-only blacklist sound setting and its test button](docs/images/blacklist-alert-admin.jpg)

### Alarm rules: VAPIX and SMTP

Admin uses separate sections for cameras, registered vehicles, alarm rules, sounds, reports, archives, photo retention, user accounts, access and system settings. Use **Search settings** to find a section by a setting name such as password, SMTP, retention or backup, then choose a result. Searching does not save settings. The sidebar and narrow-screen **Settings section** menu remain available. Question-mark buttons explain fields on hover, keyboard focus or tap; press **Escape** to dismiss help. Save and validation messages remain in the section being edited.

In **Admin → Alarm rules**, each camera rule can run **VAPIX**, **Email (SMTP)**, or **VAPIX + Email**. Choose **Site Registered**, **Offboarded User**, **Site Unregistered** or **Blacklisted** as the trigger. Blacklisted matches an enabled blacklist entry regardless of its imported site status and works without a CSV. It is an additional flag: a Site Registered vehicle can also be Blacklisted. **All vehicles** is a search-filter choice, not an alarm trigger. Existing saved triggers keep their meaning.

For email, open **Email delivery (SMTP)** and configure the server, port, TLS mode and approved sender address. **STARTTLS** is the default; implicit TLS is also supported. An IP-authorised internal relay can use **None** without password authentication. Supply optional SMTP credentials through a service environment variable named `PLATELOG_SMTP_PASSWORD_…`; enter its name in Admin. TLS certificates are verified. **Test connection** checks the entered settings without saving or sending email. Python's standard SMTP library provides delivery; there are no additional dependencies. [Python SMTP documentation](https://docs.python.org/3/library/smtplib.html)

Set up to ten comma-separated recipient addresses and a subject in each email rule. The subject supports `{plate}`, `{camera}` and `{status}`. Emails contain the plate, source camera, classification, capture and receipt times with UTC offsets, time zone and passage ID. Photos are not attached. **Accepted** means the SMTP server accepted the message; it does not prove inbox delivery. Partial recipient acceptance and timeouts are recorded without automatic retries. Combined rules record each action's result independently. SMTP settings changes hold pending email actions; new passages use the saved settings.

#### VAPIX action

In **Admin → Alarm rules**, select **Tester only**, a source camera or **All cameras**, choose a trigger, and paste the timed HTTPS VAPIX URL for the destination device. Tester only excludes real camera events. All cameras covers current and future configured cameras. A camera-specific rule takes priority, even when Off or its trigger does not match; each passage uses only one rule. **Include Tester** is available on All cameras and is off by default. Enable it explicitly to include the built-in sender; Live mode can then operate outputs or send email for test events. You can change the Camera selection on a saved rule; this cancels pending actions, preserves activity and replaces the old scope atomically.

The destination can be an Axis camera, relay module, or other supported VAPIX device. For virtual inputs, map the input to an action on that device. This example activates virtual input 2 for one second on an A9210 that drives a relay. [Axis event rules](https://help.axis.com/en-us/get-started-with-rules-for-events) · [VAPIX virtual inputs](https://developer.axis.com/vapix/network-video/input-and-outputs/#virtual-input-api)

```text
https://a9210.example.internal/axis-cgi/virtualinput/activate.cgi?schemaversion=1&port=2&duration=1
```

For a direct physical output 2 pulse lasting two seconds, ending inactive:

```text
https://axis.example.internal/axis-cgi/io/port.cgi?action=2%3A%2F2000%5C
```

Start in **Log only**. Check **Recent delivery activity** with registered, offboarded, unknown and blacklisted passes, plus a replay. Existing Unregistered rules match absent plates only; select **Offboarded User** explicitly to act on No records. This mode contacts neither the Axis device nor the SMTP server. PlateLog waits two seconds after the latest packet. The three site-status triggers need a populated imported directory; **Blacklisted** uses the enabled manual blacklist instead. Other safety holds and one-rule selection still apply.

For **Live**, enter that device's Axis Operator username and a password variable such as `PLATELOG_AXIS_RELAY_PASSWORD_ENTRY` in the rule editor. Supply the password to the PlateLog service through that variable. Use the hostname or IPv4 address from the device's trusted certificate and include the HTTPS port if it differs from 443. Pulses must last 1–30 seconds. Live alarms use captures at most one minute old, with five seconds of tolerance for a camera ahead. PlateLog sends one request per qualifying passage. Check **Axis accepted** against the device's configured action during commissioning. An uncertain delivery is recorded as **Unconfirmed** and receives no automatic retry. [Axis authentication](https://developer.axis.com/vapix/authentication/)

Start the preview with a persistent directory:

```sh
python -m platelog preview --data-dir .platelog-data --timezone Australia/Sydney --manage-web-port
```

The centred login accepts username **admin** with the configured administrator password. The separate `/admin` sign-in remains available. A fresh persistent preview starts with **admin/admin**; this initial sign-in opens only the required password-change form. Set a replacement of at least 14 characters before using Admin or viewing vehicle data through that session. The old default never works after the change. To choose a strong password before opening the listener, run `python -m platelog admin-password --data-dir .platelog-data` first. Windows setup offers the same first-sign-in option: press Enter at its passphrase prompt, or explicitly use `-UseInitialAdmin` for unattended setup. Existing credentials are never reset by setup or an application update.

The preview plate log opens without sign-in by default. Open **Admin → User accounts** to create operator usernames such as **Main Gate** or **Reception**, each with its own password of at least 14 characters. Spaces are supported and usernames are not case-sensitive. Then enable **Require staff sign-in to view the plate log** under **Access & security**. Sign-in uses a centred Username/Password form without navigation tabs or a tagline. A compact account menu sits in the existing Live/Historic Search navigation row.

User accounts have the Operator role and can use Live, Search, passage details, photos and Excel exports. The separate administrator password controls Admin. Disable an account, reset its password or use **Sign out all sessions** to invalidate its active sessions immediately; other user accounts stay signed in. In-progress exports are bound to the originating session and are denied if its access is revoked. Account activity records sign-ins, sign-outs, searches and exports with account, time, outcome and connection IP, retaining up to 10,000 events. It identifies the named account; a shared team account does not automatically identify the operator's Windows account. A proxy may appear as the connection IP. Support bundles omit account names, IPs and password verifiers; full recovery backups preserve the account database and activity.

Existing installations with no user accounts retain the old shared password under the fixed username **Staff**; old password-only clients remain compatible in that legacy mode. Creating the first user account retires the legacy Staff login and its sessions. Disabling every user account keeps operator access blocked; it never restores the old shared login. Administrator access remains available for recovery. No named user accounts are created automatically; the initial administrator password is available only during first setup. Operators cannot disable accounts or reset passwords themselves. Five failed Operator sign-ins cause a five-minute cooldown for that connection IP; they do not permanently disable the account. Admin has a separate five-minute cooldown shared by its two sign-in endpoints. IT can reset a forgotten administrator password locally using the documented [recovery command](IT-COMMANDS.md#change-or-reset-the-admin-password).

Under **Data & retention**, automatic photo cleanup keeps its saved enabled state and defaults to **90 days**. Photo cleanup runs at startup and hourly while enabled; the explicit purge removes expired photos. Photo lifetime is based on each image capture time. Shorter photo retention leaves a searchable passage with **Image expired**. The archive policy replaces automatic passage deletion: pausing archiving or losing access to an archive never falls back to the old 360-day deletion limit. **Storage** and Admin activity show maintenance outcomes. See [searchable archives](docs/ARCHIVING.md).

Under **Daily reports**, enable the schedule, choose a time such as `00:05`, and enter an existing destination folder. **Test folder** checks the entered path from the PlateLog service by writing, reading back, and removing a temporary file. Use **Save CSV schedule** to apply your changes. PlateLog writes `platelog-YYYY-MM-DD.csv` for the previous calendar day in the plate log's time zone. It includes headers even on empty days. The rows reflect retained passages when the report runs. **Include ignored reads** starts unticked and is saved with this schedule. If the folder is temporarily unavailable, PlateLog retries the previous day's export while it is still due and shows the result in Admin.

![Daily CSV report settings with Test folder beside the destination field](docs/images/admin-csv-folder.png)

For a remote Windows share, use a UNC folder such as `\\fileserver\reports\PlateLog` with authenticated access for the actual runtime identity. [Daily report and share setup](IT-COMMANDS.md#schedule-daily-csv-reports). In Docker, mount the destination into the container and enter its path inside the container. [Microsoft guidance on services and redirected drives](https://learn.microsoft.com/en-us/windows/win32/services/services-and-redirected-drives)

Once signed in, use **Change administrator password** and enter the current password. Changing the password ends all Admin sessions. In a persistent preview, **Restart PlateLog** restarts the web server, keeps the data in the same directory, and returns Admin to sign-in.

**Admin → System → Display** changes the time zone used for the plate log, date and time filters, and Excel reports. In a preview started with `--manage-web-port`, **Admin → System → Listener ports** sets the staff web port and dedicated camera POST port. They default to `8765` and `8766`. Allow a new TCP port in the firewall before applying it. Saving either port restarts PlateLog. When the camera port changes, update the POST destinations on the cameras. The staff web port passed at launch is the fallback if the saved staff port is occupied at startup. If the camera port is unavailable, the plate log and Admin can still start.

In the preview, Admin and staff sign-in work over HTTP once their passwords are configured. To reach the preview from an approved private LAN, add `--host 0.0.0.0 --allowed-host YOUR_HOST` to the preview command. HTTP carries passwords and session cookies in clear text. To require HTTPS for both sign-ins, use `--require-https-admin --tls-cert CERT.pem --tls-key KEY.pem` with a certificate trusted by clients. The `admin-password` command resets the administrator password and invalidates administrator sessions.

### Configure Axis HTTP POST

These steps apply to the preview. The [offline Windows Server pilot](#offline-windows-server-pilot) has a dedicated HTTPS camera setup above. Use a persistent `--data-dir` to enable the preview camera listener. Starting with `--no-demo` and a fresh data directory gives you an empty register. In **Admin → Axis cameras**, add a camera ID such as `entry`. Select **HTTP Basic** and set a username and password, or select **No credentials** for a network where IT restricts access to the camera. Camera POSTs are accepted once a camera is configured and enabled. Camera settings apply when saved.

In AXIS License Plate Verifier, open **Integration → Push events**, select **HTTP POST**, and enter the camera listener address and path. For `entry` on the default port, use `http://SERVER-NAME:8766/api/axis/entry/events`. If you selected Basic, enter the same username and password on the camera. Use the camera's **Test** button and check that the test plate appears on the register. PlateLog accepts JSON and multipart from configured cameras. Verify the target firmware with a controlled pass before accepting a live deployment. [Axis push event setup](https://help.axis.com/en-us/axis-license-plate-verifier#push-event-information-to-third-party-software) · [Axis push event API](https://developer.axis.com/vapix/applications/license-plate-verifier-api/#push-events)

To test a configured receiver from PowerShell, send the `L19MXB` demo as an Axis Q1700-LE `new` event. The example follows a captured HTTP JSON request and uses synthetic camera details and a JPEG in `ImageArray[].BinaryImage`.

```powershell
.\examples\Send-AxisEvent.ps1 -Uri http://127.0.0.1:8766/api/axis/entry/events
```

For HTTP Basic, append `-Credential (Get-Credential)` and enter the camera credential from **Admin → Axis cameras**. To replay a captured request body byte for byte, add `-CapturePath .\axis-capture.json`. For a raw multipart capture, pass its original `-ContentType` including the boundary.

For a persistent Docker instance, publish the staff and camera ports separately, for example `-p 8765:8765 -p 8766:8766`. To use a different camera port on the host, change the first number in the camera mapping. Keep `--manage-web-port` off in Docker so its internal ports stay aligned with the published mappings.

## Legacy Windows preview installer

The [legacy WinSW installer](deploy/windows/README.md) uses Python 3.13.17 and serves a synthetic register over HTTP on TCP 8765. For the workplace setup, follow the [offline Windows Server pilot](#offline-windows-server-pilot).

## Suggested workplace trial

Review the register and export with the supplied synthetic captures. The demo runs without access to the camera network. If the workflow fits, arrange a controlled vehicle pass with one Axis camera and the site's agreed access and retention settings.

## License

PlateLog is available under the [MIT License](LICENSE).
