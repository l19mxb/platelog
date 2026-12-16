# PlateLog technical design notes

PlateLog is a local register of vehicle passages reported by Axis License Plate Verifier cameras. It uses one FastAPI process, server-rendered HTML, SQLite in WAL mode, and JPEG files on persistent storage.

The [Windows Server deployment](README.md#windows-server-deployment) serves staff HTTPS on TCP `443` by default and can enable HTTPS camera intake on TCP `8766`. Operators use configured User accounts; a separate administrator credential controls Admin. Fresh production deployments require staff sign-in; an explicit saved Admin choice can make it optional. PlateLog includes Excel exports, nightly CSV, a 24-hour activity chart, per-camera REGSTAT kiosks, and timed HTTPS VAPIX rules. The [IT command sheet](IT-COMMANDS.md) covers deployment.

For the implemented native deployment, see the [system architecture diagram and connection table](docs/ARCHITECTURE.md).

## Implemented operator dashboard

**Live** (`/`) and **Historic Search** (`/search`) are separate operator tabs with the same staff access controls. The compact header groups the clock, last received read and Sign out. Live shows the latest retained passages, 50 per page, and refreshes page one every five seconds. Vehicle Registration filters after each keystroke; Camera and Site registration apply immediately. Older pages pause table refresh until **Return to live** is selected.

Live has two visible sound controls with independent per-tab Site Registered/Site Unregistered mute choices; Offboarded uses the unregistered channel. Sound starts automatically when the browser permits it; otherwise, an ordinary click, tap or keypress can resume it, and **Resume sound** remains available. Sounds require a visible tab. Blacklist audio remains Admin-controlled without an operator mute. Search has no sound controls, alert polling or activity chart, so reviewing historical results cannot replay operator sounds. The header clock and Last read received still update.

On Live, the Vehicle activity heading shows Total, Site Registered, Site Unregistered, Offboarded and Blacklisted passage counts for the rolling 24-hour window. Repeat visits are separate passages; duplicate packets and OCR updates do not add passages. Counts use passage first capture time, the latest effective OCR and the current directory/enabled blacklist in one SQL snapshot. The three site status counts sum to Total; Blacklisted overlaps them. The selected Camera applies, while table plate and site-status filters do not. Heading counters keep polling while collapsed; the graph retains its 96 fifteen-minute bins.

### Camera monitoring

Live offers **Monitor cameras** with All, one camera, multiple cameras or No cameras, and an explicit **Monitoring:** status. Its selection consistently scopes live rows, 24-hour activity and every browser sound category. Changes hide the previous view and pause sounds until both matching rows and counters have applied. Camera changes discard stale responses and queued tones, then establish a fresh audio baseline.

The browser stores its choice in local storage for this origin. Explicit camera URLs override it; Search keeps its independent camera filter. A configured-camera catalogue refreshes every 30 seconds while visible, including cameras before their first read. All mode includes additions automatically; selected mode leaves new cameras unticked and retains unavailable selected IDs. Invalid saved preferences show No cameras and ask for a new choice. This is a presentation preference, not an authorisation boundary; intake, server alarm rules, scheduled reports and recovery backups are unchanged. [Operator guide](docs/CAMERA-MONITORING.md).

On Live, **Clear filters** resets plate, site registration and camera monitoring to **All cameras** and saves that browser preference.

## Implemented Timed search

Search has an open **Timed search** panel with its **Search** button and **Reset search** link together. Its default is **Last 10 minutes**, with an editable amount and minutes/hours/days. Presets span 15 minutes, 1/6/24 hours and 7/30 days; arbitrary relative ranges accept 1–3650 minutes/hours/days. **All retained data** remains an explicit option. Relative days are rolling 24-hour periods. Today and Yesterday use site-local calendar boundaries, including 23/25-hour daylight-saving days.

Time-field edits stay pending until **Search** is selected; the applied period remains identified separately. Vehicle Registration, Camera and Site registration filter immediately within that applied window. Search results do not poll or advance with the clock. Relative searches resolve from the server clock and carry an `as_of` millisecond anchor across every results page and Excel export. Selecting **Search** again resolves a fresh window; Reset restores Last 10 minutes and clears the other filters. This freezes time bounds, not database contents: OCR corrections, directory changes and retention can still affect results.

Custom date/time fields suggest the site's date at **00:00** on first selection. Edited times and intentionally blank, open-ended bounds are preserved. Custom includes the full selected To minute, not the whole day, and rejects nonexistent local times. Existing absolute or relative search URLs on `/` redirect to Search with their filters retained. Live has no timed filter; its activity chart retains its own rolling 24-hour window.

Manual asynchronous searches show a spinner and mark the results busy until the current request finishes. A superseded request cannot clear a newer request's progress or replace its results. Failures and sign-in expiry clear the busy state; ordinary background Live refresh does not show the spinner.

**System → Time zone** is a grouped IANA dropdown retaining valid saved aliases. Runtime fixed offsets require an explicit IANA choice before saving. The display zone controls rendering and daily schedules, not the Windows or camera clock. Admin search indexes public setting labels and aliases, including Site Unregistered history, without indexing configured values.

## Implemented REGSTAT kiosk display

Each configured camera can opt into a dedicated `/REGSTAT/<camera-id>` page and scoped `/api/regstat/<camera-id>` polling endpoint. It starts disabled and has separate sign-in, red-flash, sound and display-period settings in **Axis cameras**. The default display period is 30 seconds. A separate form and configuration revision protect saves; disabling/removing a camera makes its display unavailable. Removing a camera clears its kiosk opt-in so reusing an ID does not silently expose a new screen.

The page shows modest Name/PSF above a large registration square and written status: green Site Registered; red Site Unregistered, Blacklisted or Offboarded User. Current directory/shared-vehicle and Ignore/blacklist precedence follow Plate log. Polls are serialized and read only the live camera's latest eligible passage, without opening archives. Updates for the same passage do not replay its sound.

REGSTAT sign-in defaults off when an Admin enables it. Public kiosk access exposes that camera's latest registration and identity fields independently of main Plate log sign-in. A protected screen always requires a valid user/Admin session, even when main access is optional; the response rechecks configuration and session validity after reading. Responses are no-store. The display clears expired reads and connection failures to neutral, using server receipt age rather than an unsynchronised device timestamp. Flash respects reduced motion; browser policy may require a gesture to enable sound. IT supplies the kiosk browser and network scope. [Operator/configuration guide](docs/REGSTAT.md).

## Implemented Excel exports

Live and Search have a separate **Export Excel** disclosure beside **Columns**, an **Include vehicle photos** checkbox off by default, and a **Download Excel** button. Submitting Search or pressing Enter in a search field does not initiate an export. Export selection uses the applied plate, camera, site-status and time filters across all pages. On Search, unapplied time edits do not change the report; both photo options retain the displayed window's anchor.

Manual Excel exports always include matching ignored reads, labelled with **Ignored** and **Ignore reason**, even though those rows remain hidden in Live and Search. The 10,000-passage limit includes them. A single SQL selection snapshot bounds the entire export. Every workbook retains the filter context, its part number, total part count and the selected passage total.

Photo paths are authorised in batches through the database. Two JPEG preparation workers with a four-item buffer preserve input order and bound concurrent image work. Thumbnails are prepared once for an export, then reused by the workbook writer. There is no persistent thumbnail cache or new image-retention store. Missing, expired, corrupt or concurrently removed source photos retain the appropriate image labels; their passages stay in the report.

The bundle builder splits on actual embedded-photo count and thumbnail bytes: at most 5,000 photos or 32 MiB of thumbnails per workbook. One completed workbook downloads as XLSX; multiple completed workbooks are wrapped in one ZIP with stable part filenames and a count-only JSON summary. No rows are duplicated or omitted, and a byte-bound split may create more than two workbooks. Aggregate limits are 128 MiB of prepared image bytes and 256 MiB of rendered download data. The complete operation must succeed before the response is delivered.

The existing process-wide export lock allows one export at a time. The browser reports preparation stage, completed passages, elapsed time and download progress. **Cancel export** aborts the request; the server checks for disconnect/cancellation between bounded preparation and workbook stages. An image already being processed may finish before cancellation releases resources. Export progress does not pause ordinary log polling or camera intake.

## Imported vehicle directory

`vehicle_directory` stores each canonical plate, current registered/offboarded status and linked cardholders (name, PSF and Yes/No authorisation). `registered_plates` remains an active-only compatibility table. Yes wins when a plate has both Yes and No associations; the UI shows a conflict and lists both people. Missing plates are Site Unregistered. Camera JSON cannot set directory metadata or status. Import preview and apply share an optimistic revision; a metadata-only change also invalidates older previews.

CSV/XLSX cardholder imports accept both Yes and No records. The optional headings are `Cardholder Name` and `PSF #`; the required headings are `Vehicle` and `Cardholder Authorised`. Plain Plate-only imports remain supported. Replacement applies to the whole directory. Add updates listed cardholder records and keeps absent entries. No-only files are valid. Names are limited to 200 characters, PSF to 80, and each plate to 100 distinct linked cardholders. Invalid vehicle entries remain available in Skipped entries. Duplicate registrations is an adjacent Admin-only review. The additive `registration_import_duplicates` table retains every source occurrence for repeated canonical plates (including the first), with Name, PSF, Yes/No, source row and entry number. It cascades with the latest 30 `registration_import_runs`, including partial rejected/scheduled imports. The view pages source occurrences at 50, bounded to 100 per store call; one large duplicate group cannot make an unbounded page. Older runs report that duplicate-row details were not captured. All rendered source text is escaped.

The main Name cell shows **Shared vehicle** for more than one distinct `(name, psf)` pair; Yes/No alone does not count as another person. Identical repeated rows do not create extra cardholders. The link opens the full current directory details. PSF remains independently hideable; reports retain full linked names/PSF. This is a neutral display of source records, not ownership/driver verification, a status change or an alarm trigger.

Manual Team vehicles take precedence over the individual or Shared vehicle Name display in live and historic rows and REGSTAT. The label is `Team vehicle: <Team Name>` and the displayed PSF is blank. Details show the team label separately and retain every imported cardholder. Excel, scheduled CSV and alarm identity data retain the imported names and PSFs. Team membership does not alter imported authorisation, status snapshots, blacklist priority or alarm triggers. Separate SQLite team and membership tables survive all registration imports and are covered by full database backups. A normalized registration belongs to at most one team; revision checks prevent stale Admin edits from overwriting newer changes.

`offboarded_membership` records generation ranges alongside active `registration_membership`. Each passage saves `site_status_at_read`, using its first-receipt directory generation even after OCR corrections. Legacy Boolean classifications migrate to registered/unregistered; unknown remains unknown. Historical offboarding is never inferred. Current status, Name and PSF in the UI and reports follow the current directory. Previous Site Unregistered passes exclude registered/offboarded reads. Directory and membership records are included in normal database backup/restore; passage retention does not delete the directory.

Alarm rules accept the third `offboarded` trigger; migration preserves existing scopes, modes and activity. Unregistered continues to mean absent from the directory. The original one-rule-per-source priority and delivery protections remain. Email includes current linked Name/PSF when available. Offboarded reads use the ordinary unregistered audible channel; the Admin-only blacklist chirp retains priority.

Admin Tester downloads contain separate bounded plate-only snapshots (up to 100 active, 100 offboarded, 100 generated absent keys), with no Name or PSF. Selected categories cycle through active/offboarded/absent; server-side current classification remains authoritative. Downloads retain the existing intake-only credential and require Admin authentication/CSRF. Cardholder details are excluded from diagnostic bundles and public examples; exports and skipped-row reviews require the site's normal access controls.

The GUI tester sends New followed by Update as separate JSON POSTs with one carID/profile/ROI/plate, consecutive counters and a 100 ms capture-time increment. Only New carries the JPEG. Movement and view controls are independent; auto-send cycles all four In/Out × Front/Rear combinations independently of the three registration scenarios. Copy/Save operate on one selected wire packet. Follow-ups require an accepted response for the same passage; rejection, cancellation or an uncertain result stops the sequence without retry. The receiver's New-direction normalization and passage/alarm identity semantics are unchanged.

## Implemented manual blacklist

Admin maintains an independent `blacklisted_plates` table: stable entry ID, canonical plate key (unique), display registration, plain-text reason, enabled flag and optimistic edit revision. There is no expiry date. CSV replacement and passage retention leave it intact. SQLite database backups retain it.

The main page and passage details match the latest effective OCR against the current enabled list. A match adds a highlighted row, Blacklisted badge and operator-visible reason in details, independently of site registration. Fresh settled reads have a distinct rounded whoop-whoop chirp, enabled by default and controlled only by Admin. The operator mute controls cannot disable this category; a registration CSV is not needed. A blacklist alert takes priority over the normal vehicle chime. Browser playback permission, visibility, deduplication, stale-capture checks and the selected camera filter still apply. A late OCR upgrade to blacklisted can alert once without replaying the normal chime.

There is no historical blacklist snapshot or automatic gate denial. Blacklisting does not operate an output automatically; configure an explicit **Blacklisted** VAPIX/SMTP rule where required. Reasons do not appear in diagnostics ZIPs. Only the Admin blacklist sound setting changes that category's audio permission.

All mutations use the existing administrator session, same-origin and CSRF checks. Changes and audit records commit together; stale edits/actions fail without overwriting newer work. Removal requires explicit confirmation. Registrations and reasons are validated and HTML-escaped. The list is bounded to 1,000 manual entries. Existing staff access settings govern viewing; administrator access governs changes.

## Implemented vehicle history

Passage details include the latest 100 retained passages for the selected vehicle, ordered by device capture time newest first and paged at 25 rows. **View all history** stays on the same detail page and removes the 100-passage cap while keeping pagination. Rows show a thumbnail, **Vehicle Registration**, capture date/time, camera and recorded status at read; unknown legacy status stays unknown. The registration links to that passage's details. The selected passage is marked when present.

Grouping uses the exact canonical registration from each passage's latest effective OCR, across all cameras. It does not match earlier OCR guesses or partial plates. Current Ignore exclusions apply, with blacklist priority. History links carry a validated rowid/UUID high-water anchor so new passages cannot displace the open pages. OCR corrections and purge can still change existing results; this is not an immutable evidence snapshot. If retention removes the anchor passage, the view resets to page one with a notice.

## Implemented ignored registrations

Admin maintains an independent `ignored_plates` list with unique canonical registration, display registration, plain-text reason, enabled flag, stable ID and optimistic edit revision. Exact normalised matching is global across cameras. Add/edit/enable/disable/remove use Admin authentication, same-origin and CSRF protections; removal requires confirmation. CSV replacement leaves the list unchanged. It is bounded to 1,000 entries.

Enabled matches are excluded from the viewer, 24-hour counters/graph and previous-pass history; ordinary audible alerts and VAPIX/SMTP actions are suppressed. The latest effective OCR and current enabled list determine matching. An enabled blacklist entry overrides Ignore. Ingestion, packet/photo storage, normal retention and Last read received continue. Changing entries does not replay earlier alerts; ignoring is not deletion or an alteration to site registration.

Manual Excel always includes matching ignored reads; there is no operator inclusion checkbox. Scheduled daily CSV retains its independent Admin **Include ignored reads** setting, off by default. Both formats keep stable **Ignored** (Yes/No) and **Ignore reason** columns. Reasons are escaped for the output format and omitted from support diagnostics. Database backup/restore includes the list.

## Implemented report timestamps

Excel and daily CSV label **Device capture time** and **Server received time** explicitly. Device time is the earliest capture timestamp assigned to the passage. Server time is `received_ms` from the first inserted packet (`rowid` order), exposed as `server_received_ms`; it is not the minimum clock value across later packets. A server clock adjustment therefore does not select a different packet. These two timestamps need not describe the same packet.

Receipt time is assigned during server storage, not at socket/NIC arrival, and does not prove one-way network latency. Both report timestamps use ISO 8601 seconds with the configured site's UTC offset; stored database milliseconds are unchanged. The table's Capture time help explains device provenance and directs IT to synchronise cameras and the PlateLog server to the approved NTP source.

## Camera intake

Start with one camera and the native Axis HTTP POST integration. Axis documents JSON with embedded base64 images and multipart with separate image parts. Use JSON with images enabled for initial commissioning, then use the capture to confirm the exact field names and payload shape before claiming support for that camera and app version. Multipart is the second format to verify. Enable the Axis event buffer where supported and test what it replays after a receiver outage. The built-in **Test** button can verify delivery with a virtual plate; a controlled pass by a test vehicle verifies the real photo and direction. [Axis user manual](https://help.axis.com/en-us/axis-license-plate-verifier) · [Axis push event API](https://developer.axis.com/vapix/applications/license-plate-verifier-api/)

- Give each registered camera its own receiver path and credential. Use the authentication mode verified on that camera. Use HTTPS with a certificate the camera trusts. Keep the receiver on the approved private network and restrict it to camera sources. Camera credentials grant intake only. Use the authenticated camera registration for identity, and check a reported serial number against the registration when one is configured.
- Read `capture_timestamp` as UTC epoch milliseconds and save server receipt time separately. Preserve the reported plate text and its corrections; store a normalised search key separately. Capture `carState`, `carMoveDirection`, `carID`, `packetCounter`, profile and area of interest when present. Keep the remaining JSON metadata without embedded image bytes. Use the configured site timezone for display and day boundaries.
- Set explicit limits on the body, image count and decoded image size. Validate JPEGs before storing them. Never fetch `imagesURI` or use camera paths as local filenames. Missing photo bytes are valid and visible as “No image received”; an invalid attachment is a reject logged without the plate text, raw body or credentials. Return success only after durable storage. An exact replay also returns success.

## One passage, multiple packets

Axis sends `new` at first recognition, `update` when a reading changes and `lost` when tracking ends. `new` has no direction. A later packet can correct the number or supply a direction. `carID` is a runtime identifier, so it cannot identify a passage forever. [Axis push event API](https://developer.axis.com/vapix/applications/license-plate-verifier-api/)

1. Give each accepted packet an internal ID. Use a unique fingerprint scoped to the registered camera, derived from canonical event JSON without inline images and the ordered image hashes. Keep the packet history. A changed plate, direction or image is new information, even if it uses a previously seen counter.
2. Give each passage a separate stable ID. Correlate packets only within the same camera, profile and area, using `carID` within a bounded capture-time window. Set the window after checking the test camera’s timings. Treat `lost` as closure. A fresh `new` after closure can start another passage; a delayed packet may join a closed passage only when its capture time fits that passage unambiguously. An ambiguous packet stays separate and is flagged for review. Never merge by plate text alone.
3. Show one row per passage. Order by first capture time, display the newest usable plate and known direction, and keep earlier values in packet history. A delayed packet or an unknown direction must not replace newer known information. A later packet with no image must not remove an earlier photo. Show the photo’s source packet and capture time if it came from an earlier reading.

## Authentication and HTTP boundaries

The **Operator** role can view/search vehicle data and export Excel. **Admin** manages accounts, cameras, directory imports, rules, maintenance, recovery and diagnostics. Production startup requires a configured strong Admin credential; there is no default password. Operator accounts can identify a post or an individual, but a shared account does not establish the human operator's identity.

Main staff sign-in starts required and can be toggled in Admin with named accounts present. A saved choice survives restart without changing account verifiers or revisions. Public access opens the log, searches, details, photos and exports to the listener's network audience; Admin remains authenticated and CSRF-protected. Requiring sign-in again retains the enabled-account guard; disabled or revoked user sessions do not regain authority. Each REGSTAT screen enforces its own policy.

Admin, user-account and delivery activity offer the latest 100 matching entries, 25 per page, with relative-time search. CSV export can include older retained matches, capped at 10,000 entries with an explicit limit error. Display times use the configured zone without a repeated time-zone label. Delivery browsing/export uses the live delivery log and hides routine nonmatches before pagination; matches, attempts and faults remain. Stored decisions, delivery execution and existing log retention are unchanged. [Activity guide](docs/ADMIN-ACTIVITY.md).

Administrator, Operator and camera POST passwords use salted **scrypt** verifiers. Signed, expiring Secure/HttpOnly cookies authenticate browser sessions over HTTPS; revision checks revoke sessions after password/account changes. Browser writes require Admin authority and CSRF verification. Camera HTTPS uses separate per-source Basic credentials and rejects anonymous modes. Commissioning intake has a separate disabled-by-default Admin gate, rechecked atomically before storing a Tester event or claiming an action.

VAPIX destination passwords entered in Admin are Windows DPAPI machine-scope ciphertext in the restricted database, with a separate opaque reference for each replacement. Blank edits preserve the saved credential. Legacy VAPIX environment references and SMTP environment credentials remain supported. The full recovery backup resolves referenced credentials from the same SQLite snapshot into its sensitive recovery-secret component; database ciphertext alone is not portable to another Windows host.

Camera removal requires explicit Admin confirmation and the displayed configuration revision. It removes intake credentials, retains historical reads/photos and the specific alarm rule in Off mode, and holds pending source actions. Incoming requests carry the authenticated configuration revision into the write transaction, so an edit, removal or same-ID reconfiguration cannot admit an already-authenticated stale request. Previously dispatched actions cannot be undone by removal.

SQLite uses parameterised values, indexed passage/camera/registration lookups and WAL storage. JPEG paths are generated by the server, outside the web root. Image bytes are durably placed before the reference commits; reconciliation handles interrupted writes. Exact duplicate packets are acknowledged without another stored passage or photo.

Camera requests are bounded by **8 active uploads**, **2 seconds of credential queue wait**, **30 seconds per request body** and **13 MiB**. HTTP server concurrency limits are **64 staff / 16 camera**. Overload and expired uploads fail explicitly before event persistence; database commits are not cancelled by the body deadline. A failed HTTPS listener stops its sibling so the supervisor can restart the process.

The **/healthz** endpoint reports production mode, recovery hold and bounded read-only database availability without exposing vehicle data. It does not prove camera freshness, free space, scheduled-job success or physical alert delivery; monitor those separately.

XLSX Passages sheets and nightly CSV reports append View after all existing columns, preserving their prior positions. Values are the same latest-known Front/Rear/Unknown projection used by the log, including archived passages. Existing daily CSV files are not rewritten. Column visibility remains a browser preference and does not omit report fields.

## Implemented retention and searchable quarterly archives

The nightly archive policy defaults to enabled, 90 live days and 02:00 in the display timezone. Quarter names use the earliest passage capture in UTC. Separate local SQLite files preserve raw passage/packet evidence and original arrival row IDs. A compact indexed catalogue in the main database supports combined searches without attaching every quarter file; this avoids SQLite's attached-database limit. Copy, commit and logical/hash verification precede catalogue publication and live-row deletion. Resumable batch receipts protect interrupted writes; no cross-database WAL commit is assumed atomic.

Live/activity/sounds use live data. Search, history and reports can include archived records with normal current directory, Blacklist and Ignore semantics. Original recorded classification and first-inserted server receipt order are retained. Duplicate archived packets remain deduplicated on intake, and watermark allocation prevents arrival row IDs being reused after archive moves. Missing or invalid archive evidence fails the affected search/export explicitly; live intake remains available.

Packet and photo summaries use indexed lookups in the selected passage's live or archive tables. Reads with no relevant archive quarter use the live tables directly, avoiding repeated materialisation of a combined photo catalogue.

Admin configures enable/pause, live days, nightly time and a local folder, with a service-identity folder test and job status. Old quarters retain their recorded paths after a destination change. Pausing or failure never enables automatic deletion of unarchived records. Archives have no automatic expiry. Photo retention defaults to 90 days independently; archive image references protect retained global JPEGs from orphan reconciliation, and expired images remain labelled. [Operator and recovery instructions](docs/ARCHIVING.md).

Use SQLite’s backup API for a consistent database copy. Pin the images referenced by that snapshot against retention until they have been copied and verified. Keep backups on approved separate storage and perform a restore test that checks records and JPEG hashes. Log and alert on failed maintenance or low disk space; never report a successful ingest after a write fails.

## Implemented full recovery backups

Admin has a separate full-backup schedule, custom destination and runtime-identity folder test, retained-copy count, queued manual run and status/checksum display. Scheduling defaults off until configured; defaults are 03:00 in the site display timezone and seven successful full copies. A trusted launch-time recovery profile binds the active data/configuration, effective listener settings, TLS files and exact offline package/approved Python installer. Missing, changed or mismatched installation assets fail closed rather than producing a partial backup labelled full.

An online SQLite read snapshot captures the main database and archive catalogue. Archive writers coordinate while exact quarter files are copied; a cross-process lock defers physical JPEG deletion until the snapshot's photos have been read. Normal WAL intake can continue. Streaming ZIP64 output includes every required quarter/photo, credential/configuration asset and matching offline installation media, with per-member hashes and a verified recovery manifest. Only completed, verified recovery sets are published. Failed jobs retain the previous successful backup and do not trigger successful-copy retention.

The offline restore requires an independently trusted whole-backup SHA-256 and a fresh target. It verifies the dataset, recreates the environment from local media, remaps archive catalogue paths and recreates protected configuration/runtime permissions. It preserves original event identities, capture/receipt times, directory/import review, credential verifiers and operational claims. Recovery hold suppresses camera intake and background work without overwriting the saved schedule/rule configuration. IT supplies Windows, DNS, certificate trust, external share access and its startup supervisor, then explicitly resumes after acceptance. [Backup/rebuild commands and limits](docs/BACKUP-RESTORE.md).

Recovery ZIPs contain private keys, paired Tester credentials, notification passwords and personal data in plaintext. Windows ACLs restrict the application-owned destination subfolder; PlateLog does not provide encryption or an external immutable backup service. Diagnostics expose only safe job summaries and never include backup contents. Existing generated reports and external registration source files are excluded; the imported directory is in the database.

Standalone Windows SMB storage can use an IT-provisioned authenticated global mapping restricted to the runtime identity, SYSTEM and Administrators. The protected recovery registration optionally binds one exact UNC root to a dedicated non-administrator storage account SID. Only that root and its descendants use the remote SID for private ACL checks; local staging and restore permissions are unchanged. The web UI cannot set a SID or SMB password. Restore clears the binding and records it for IT to re-provision; Windows mapping credentials are an external dependency, not a backup asset.

## Build and operational acceptance

### Implemented offline diagnostics

**Admin → Diagnostics** exports an authenticated support ZIP for a rolling 1, 2 or 3 days, or all available retained history. The standard-library exporter can also run directly when the web app or its dependencies will not start. It collects runtime/source fingerprints, current safe configuration and database counts, redacted activity and structured operational errors. It does not collect raw payloads, number plates, photos, addresses, paths, credentials, exception messages or local variables, and does not contact any external destination.

Detailed operational logs rotate across four 2 MiB files and expire after 30 days on the next write. Collection reads a maximum of 8 MiB of detailed logs, limits each retained activity file to 5,000 entries and rejects bundle input above 12 MiB. The manifest and health file state the selected period, available records and collection limits. Logging failures do not fail camera ingestion. New detailed history begins with this version; a support ZIP does not replace a database backup or an independent audit trail.

### Acceptance checks

1. **Ingest and replay.** Verify a synthetic JSON payload with a JPEG and a metadata-only payload. Confirm that replay keeps one packet, two cameras can use the same runtime ID, a correction keeps the original evidence, and delayed data cannot rewrite newer state. Verify disk-write failure and recovery.
2. **Register and accounts.** Verify search, filters, the 24-hour activity chart, auto-refresh and photo access. Confirm fresh defaults require sign-in; an explicit Admin toggle with existing users preserves their credentials and survives restart. Check the approved anonymous/authenticated boundaries, private/public REGSTAT screens and revoked sessions independently. Admin routes must retain Admin authority and CSRF checks.
3. **Export and housekeeping.** Verify filtered Excel exports with and without photos and a scheduled daily CSV. Exercise retention and restore both the database and photos in a disposable instance.
4. **Camera commissioning.** Record the Axis model, License Plate Verifier version, enabled push options and a sanitised sample request. Verify the built-in Test first, then a controlled real pass with image, direction, timestamps and replay. Expand to other cameras only after the first one passes.

For Windows Server, use the [offline deployment](README.md#windows-server-deployment), approved runtime and a local persistent data directory. Staff HTTPS defaults to TCP 443. Verify the actual camera/client paths, startup identity, reboot, report shares and a full recovery restore before operational acceptance.
