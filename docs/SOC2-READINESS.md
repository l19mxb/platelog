# PlateLog SOC 2 readiness assessment

The [18 December 2026 readiness assessment](SOC2-READINESS-2026-12-18.md) covers the latest tested offline ZIP. This page preserves the earlier findings and dated evidence.

**Reviewed: 3 December 2026 · Australia/Sydney**

**Reviewed application:** `bc08d015a32f9ff7887dd58975c4ffdcc2b12e94`

**Decision:** suitable for IT review and an isolated pilot. **Workplace live use remains conditional on the site gates below.**

This is an internal source, configuration and synthetic-control review. It is not an independent SOC 2 examination, certification or proof of workplace operating effectiveness. The [AICPA Trust Services Criteria](https://www.aicpa-cima.com/resources/download/2017-trust-services-criteria-with-revised-points-of-focus-2022) provide the readiness framework; a [SOC engagement](https://www.aicpa-cima.com/resources/landing/system-and-organization-controls-soc-suite-of-services) is a separate professional examination. The proposed 2027 criteria are an exposure draft; this review uses the published 2017 criteria with 2022 points of focus.

## 16 December 2026 configuration addendum: access, REGSTAT and activity

Fresh deployments still require staff sign-in. Admin can now explicitly make main Plate log access optional, including with named User accounts present; accounts and passwords are preserved. Optional access makes Live, searches, vehicle details, photos and exports available to everyone who can reach the staff listener. Admin and diagnostic access remain separately authenticated. Record the approved network audience and identity-data decision; hiding columns does not restrict access.

Per-camera **REGSTAT** displays start disabled. When enabled, their own sign-in option defaults off and exposes the latest registration, Name and PSF for that camera. A required main Plate log login does not protect an independently public kiosk. Protected kiosk screens use a valid existing user/Admin session, including when main Plate log sign-in is optional. Expired reads and connection failures clear to neutral; optional flash/sound are operator indicators, not driver verification or evidence of a physical output. [REGSTAT configuration](REGSTAT.md).

Recent delivery activity hides routine nonmatches while retaining the stored decisions. Admin, account and delivery activity now provide pagination, relative-time search and bounded CSV export. The display covers the latest 100 matching events; these locally editable retained records do not establish an immutable or complete external audit trail. [Activity scope](ADMIN-ACTIVITY.md).

This addendum describes configuration choices and control boundaries. It is not a new SOC 2 assessment, advisory-feed review, certification, physical-hardware test or operating-effectiveness conclusion. The original reviewed revision, findings and dated receipts below retain their scope. Use [production readiness](PRODUCTION-READINESS.md) for current runtime/deployment controls and the exact package's validation record for acceptance.

## 12 December 2026 functional addendum: shared user accounts

Revision `a02d50b7` adds named **Operator user accounts**, separate from the shared Administrator login. [Functional acceptance](validation/windows-server-post-accounts-2026-12-12.json): 470 packaged Windows tests, actual independent user sign-ins and trusted HTTPS passed. Admin can enable/disable accounts, reset passwords and revoke their sessions; revisions are checked per request. Sign-in/out, Search and export activity records the account, time, outcome and direct peer IP, capped at 10,000 rows. No query, password or session token is retained in that activity log.

These are **shared team identities**, not individual Windows identity, SSO or MFA. No Operator accounts or Operator passwords are seeded; create user accounts and require staff sign-in in Admin. The first named account permanently retires legacy Staff authentication, including if all user accounts are later disabled. **F1 and all other open site gates below remain open** until IT records acceptance and ownership. This dated functional addendum does not replace the 3 December findings or evidence and is not a new SOC 2 assessment, 53-probe security rerun or operating-effectiveness conclusion.

## 12 December 2026 functional addendum: administrator sign-in and first setup

Revision `70a6691a` allows the reserved administrator username on the centred login using the existing administrator verifier and session. [Functional acceptance](validation/windows-server-admin-login-2026-12-12.json): 497 packaged Windows tests include synthetic Admin/bootstrap and cooldown cases; actual updated-VM checks cover Operator regression and trusted HTTPS. The existing VM administrator password and user accounts were preserved; its Admin password was not attempted.

Fresh setup can explicitly select the well-known initial administrator credential, which opens only a required 14+ character password-change form. Complete this first sign-in before sharing access. Unattended setup requires an explicit selection and pilot startup requires its typed opt-in setting; the normal strong-password setup path remains available. Changing the password permanently retires that default. Existing configured credentials never gain a fallback. **F1 and all other open site gates remain open** until IT records acceptance and ownership. This is a dated functional addendum, not a new SOC 2 assessment, security-probe rerun, full fresh Windows installer acceptance or operating-effectiveness conclusion.

## Decision for IT

- **No new Critical or High application exploit was identified in the examined paths.** This bounded review cannot establish the absence of defects.
- **One Medium application reporting defect was found and fixed:** diagnostics incorrectly stated that Tester alarm actions were always disabled. The corrected summary follows Tester-only / All cameras priority and Live opt-in. Rule behaviour and permissions did not change.
- **Four High-priority site gates remain:** access, network/credentials, personal-data governance and workplace acceptance. These are deployment decisions, not four demonstrated code exploits.
- **Runtime patch approval remains open.** The tested Python runtime still contains OpenSSL 3.5.9; upstream 3.5.10 is now released. No runtime or DLL was replaced during this review.

Use the [hardening guide](HARDENING.md) and [IT command sheet](../IT-COMMANDS.md). Assign owners and close or explicitly accept findings with evidence before live capture/actions.

## Scope and evidence

Scope: readable-source offline Windows Server pilot; staff/Admin HTTPS 443; separate camera HTTPS 8766; three-state vehicle imports and Name/PSF; staff browsing, details and exports; diagnostics; Tester; blacklist/audio; SMTP and timed VAPIX rules; native certificate setup and dependency inventory.

The legacy HTTP preview/installers, workplace infrastructure, organisation-wide policies and physical relay wiring are outside this acceptance scope. The separate owner-protected remote lab gateway is not the proposed workplace deployment. No network penetration test, destructive load test or full-year soak was performed.

| Evidence | Result and boundary |
| --- | --- |
| Exact application ZIP | SHA-256 `a2dc58075ed05c9f9bac21145ee788e122b7ab116b17cda4a33b9b3a89330ec0`; manifest and 16 locked wheel hashes verified. Site data, credentials and private keys excluded. |
| Windows Server 2025 | **186 packaged tests passed** on the actual offline VM; Python **3.15.2**, SQLite **3.53.4**, Local Service; no guest default route. Existing data counts and credential/rule/settings fingerprints matched before and after the correction. |
| New security probes | **53 assertions passed** on the corrected source, using disposable synthetic data. The baseline reproduction found F9; the corrected run had no unexpected failures. These are additional local checks, not 53 new packaged Windows tests. |
| Role/session boundaries | Anonymous access denied when sign-in is required; staff cannot change Admin settings or obtain diagnostics/Tester; Secure/HttpOnly/SameSite cookies, credential-revision invalidation, Host/Origin and CSRF checks. |
| Identity/import/export | Name/PSF HTML escaping, camera identity spoof exclusion, literal XLSX cells and CSV formula protection; tampered metadata invalidates import approval; file/form limits enforced. |
| Support downloads | All four periods exclude seeded Name/PSF, plate, secret and free-text values. Original database/photos/payloads and paired credentials are not included. |
| Alarm checks | A fresh Offboarded event requested one VAPIX and one SMTP action against **mocks**, with correct imported identity; no repeat dispatch. Existing packaged tests cover scope/Off, corrections, stale reads, TLS errors and uncertain outcomes. No real device or email action in this review. |
| Earlier functional evidence | [Three-state import/Tester/browser checks](validation/windows-server-offboarded-2026-12-03.json), [blacklist chirp](validation/windows-server-rounded-chirp-2026-12-03.json), [capacity measurements](PERFORMANCE.md). These retain their own dates, revisions and limits. |

The [machine-readable security evidence](security-evidence-2026-12-03.json) binds this review to its source, checksums and checks. The [release receipt](validation/windows-server-security-review-2026-12-03.json) records Windows acceptance. The [26 November assessment](archive/SOC2-READINESS-2026-11-26.md) is retained as historical evidence; this assessment supersedes it for the source above.

## Control review

| Area | Verified control | Remaining boundary |
| --- | --- | --- |
| Access and transport | Native pilot requires a non-initial Admin password and HTTPS; separate staff/Admin sessions, scrypt verifiers, protected mutations, explicit Host handling, CSP and no-store responses. Default runtime TLS minimum is 1.2. Fresh staff and camera connections negotiated TLS 1.3 with normal certificate/hostname validation. | Shared credentials, a 14-character minimum, no common-password screening, MFA or individual export attribution. Admin can make staff sign-in optional. **Hidden columns are a visual preference, not access control**: authorised staff can still retrieve identities through details/exports. |
| Vehicle directory | Both Yes and No imported; No-only = Offboarded User, absent = Site Unregistered. Shared Yes/No plate stays Site Registered with conflict warning and linked people. Signed preview binds file bytes/mode/session/revision; metadata-only changes invalidate stale previews. | Current status and identities follow the current import. A plate does not verify the driver. Confirm that No has the intended business meaning. Complete-but-wrong/stale files can replace the directory. |
| Processing history | Three-state at-read snapshots and generation history; upgrades preserve recorded old Boolean classifications without inventing historical offboarding. Offboarded visits do not inflate Site Unregistered history. | Current details are not historical proof of who held a plate at an earlier read. One effective rule per passage: a camera-specific rule overrides All cameras even when Off or non-matching. |
| Exports and retention | Excel: maximum 10,000 passages, 5,000 photo rows, 32 MiB combined thumbnails, one export at a time. CSV formula neutralisation; photo/passage retention defaults 90/360 days with cleanup on. | Name/PSF are included in reports and emails. The directory has no time-based purge; import review retains the latest 30 runs. Reports, source files, paired plate snapshots, mail and backups need separate access/disposal rules. |
| Tester and alarms | Admin/CSRF-protected paired download; intake-only credential, bounded three-category plate samples, no Name/PSF; explicit Tester rule scope/opt-in; timed HTTPS commands, TLS verification, freshness/settle checks, deduplication and no uncertain resend. | Tester is permanent and can operate real destinations through a qualifying Live rule. The corrected diagnostics flag reports configured authority, not successful delivery or physical state. |
| Diagnostics and evidence | Allowlisted structured fields, safe error types/code locations, redacted activity; one collection at a time and bounded periods/input/log retention. | Best-effort, locally editable rotating logs; unencrypted ZIP. Counts/checksums are not immutable or individually attributable audit evidence. Standard supervisor/Windows logs need separate handling. |
| Installation and recovery | Readable setup; hash-locked offline dependencies; IT-managed TLS preferred, generated self-signed fallback with selected lifetime/permissions; matching package/database rollback material. | IT owns supervisor, effective ACL/firewall rules, certificate renewal, internal time and recovery acceptance. Database-only backup does not pin photos against cleanup. |

## Findings and owners

Severity reflects this pilot's threat model. High **site gates** require a documented decision before live use. Record an owner, due date, acceptance evidence and an expiry for exceptions; none is silently accepted by this review.

| ID / priority / status | Finding | Required action and owner |
| --- | --- | --- |
| F1 · High · Open site gate | Shared accounts and optional staff sign-in provide no named identity/MFA. Optional access exposes imported Name/PSF as configured; column hiding does not restrict disclosure. | **IT/service owner:** require staff sign-in for workplace use; restrict approved desks, manage custody/rotation/departures and approve shared-account limitations. Implement named authentication if policy requires it. |
| F2 · High · Open site gate | Optional HTTP/no-auth intake and Admin-selected destinations/secret references expand trust. Secret references are not bound to a destination by the app. | **Network/camera owner:** require camera HTTPS and per-camera credentials; effective ingress/egress allowlists and approved destination-to-secret mapping. Treat paired Tester keys as credentials: the app has no GUI revoke/rotate control. Test denied paths and record containment/rotation procedures. |
| F3 · High · Open site gate | Name/PSF, original photos/metadata, skipped values, exports and email create personal-data copies. Directory/import-review retention is separate from passage retention. | **Data owner/IT:** approve purpose/fields/viewers/recipients, encrypted storage/media, ACLs and disposal for source, current directory, reports, mail, backups, Tester downloads and support copies. No unnecessary workplace data in public Git or external AI/support uploads. |
| F4 · High · Open site gate | Workplace reboot/recovery, real camera reconciliation and physical relay/mailbox acceptance remain unverified. One host is a failure point. | **IT/service/camera owners:** approve a supported/licensed server for the whole trial; witness startup/restore and recovery targets; confirm clock/freshness, camera crossing, mailbox and output return to idle. Keep rules Off/Log only until accepted. |
| F5 · Medium · Open platform decision | OpenSSL 3.5.9 remains installed; 3.5.10 security fixes are released. Application trigger-condition assessment does not replace patch ownership. | **IT platform:** approve a supported Python runtime supplying the required fixes or record a dated exception; repeat exact-package/runtime acceptance. Do not swap an isolated DLL. |
| F6 · Medium · Open operating control | Shared/rotating local logs lack durable individual attribution. Readiness does not prove capture, list freshness or delivery. | **Service/Security:** retain change/access evidence off-host; monitor camera freshness, disk, jobs, alarm outcomes, certificates and runtime patches. |
| F7 · Medium · Open data control | Incomplete/stale valid CSV can replace the list without a removal threshold. No-only labels/shared vehicles can be misinterpreted as verified driver/employment status. | **List/data owner:** approve Yes/No semantics; atomic publication, count/skip/conflict reconciliation, freshness checks and known-good source. Suspend dependent Live actions when uncertain. |
| F8 · Medium · Open acceptance control | Serial notifications and per-I/O timeouts provide no delivery guarantee. Sound requires browser permission/visibility and usable workstation audio. Historical load tests predate Name/PSF. | **Service owner:** test current build at representative peaks and unavailable destinations; investigate Held/Failed/Partial/Unconfirmed; witness physical/mail results and maintain a manual procedure. |
| F9 · Medium · **Resolved in this source** | Support ZIP previously hard-coded Tester actions false, even when a Live rule permitted them. The redacted rule list was accurate. | Fixed to follow effective scope, mode and Tester opt-in. Regression covers All cameras, Tester-only overrides, Off, Log only, moved scope and absent opt-in. Verified by the 53-probe run and 186 packaged tests. No authority was widened. |
| F10 · Medium · Open availability limit | Camera credential work is serialised without a bounded waiter queue/per-source rate limit; the launcher sets no global request-concurrency cap. Staff/Admin failed-login limits are shared and can temporarily affect all desks. | **Network/service owner:** enforce approved ingress and suitable admission/rate limits; test abusive/slow clients and representative current-build load in an isolated environment before wider exposure. Request size limits do not bound aggregate connections. This review did not perform a DoS test. |

## Dependency and native-runtime review

On **3 December 2026**, the OSV exact-version query returned **zero matching advisories for the 16 locked PyPI packages and installer pip 26.2.2**. The h11 0.14.0 positive control returned two advisory IDs. All 16 wheel hashes matched inventory. This is a dated feed result, not an absence guarantee or a review of all native libraries, Python standard library, Windows or camera firmware. [OSV query API](https://google.github.io/osv.dev/post-v1-querybatch/)

The signed Python reference reports **3.15.2 / SQLite 3.53.4 / OpenSSL 3.5.9**. Python's executable signature is valid for the Python Software Foundation; installer pip version was checked. SQLite is newer than the [WAL-reset fixed versions](https://www.sqlite.org/wal.html#the_wal_reset_bug). Pillow's bundled native component versions were recorded separately; no claim that the PyPI query clears them is made.

**OpenSSL update:** [3.5.10 was released on 1 December](https://openssl-library.org/news/openssl-3.5-notes/) with fixes for 13 Low-severity CVEs. The [December advisory](https://openssl-library.org/news/secadv/20261201.txt) adds an AES-SIV issue affecting 3.5; its three Moderate issues affect the 4.0/4.1 lines, not 3.5. The [3.5 advisory index](https://openssl-library.org/news/vulnerabilities-3.5/index.html) records all applicable ranges.

**Inference from source/configuration:** the documented trigger paths (QUIC, Suite B flag, direct AES-SIV/GCM-SIV APIs, CMS/PKCS#7 and DANE) were not found in the examined application paths. Ordinary verified TCP TLS is used. F5 remains open: no patched runtime was selected, installed or tested by this review.

## Trust Services Criteria mapping

This is a high-level readiness mapping, not a completed professional control examination.

| Area | Application evidence | Workplace evidence still needed |
| --- | --- | --- |
| CC1–CC5 · Governance/risk | Versioned source, dated assessment, findings and test receipts. | Owners, access roster, risk acceptance, support/incident process, trial end and review cadence. |
| CC6 · Logical access | HTTPS, role/session boundaries, verifiers, Origin/CSRF, intake-only Tester and no-store. | Approved identities/ACLs, effective network rules, certificate trust and credential custody. |
| CC7–CC9 · Operations/change | Bounded diagnostics, action outcomes, reproducible offline package, preserved settings/rollback. | Off-host evidence, monitoring, patch decisions, incident/recovery exercises and approvals. |
| A1 · Availability | WAL storage, lab restore/retention, bounded reports and historical capacity data. | Current-build peak/abuse tests, protected storage, reboot and measured recovery targets. |
| PI1 · Processing integrity | Three-state import/history, signed approval, conflict/skipped review, action scope/deduplication. | Authoritative CSV semantics/freshness, camera reconciliation, report checks and physical/mailbox acceptance. |
| C1 / Privacy | Redacted diagnostics, protected viewing, separate retention controls. | Purpose, minimum fields, recipients, encryption, disposal and support-sharing approval across every copy. |

## 14 December 2026 functional addendum: Admin clarity and archived-data recovery

Revision `a07c884a` clarifies the daily archive schedule, 90-day live window and UTC quarterly file grouping; labels Operator logins **User accounts**; adds settings search, a PlateLog logo and readable UI dates such as **13 December 2026 14:00**. Account roles, machine timestamps and report formats are unchanged. Local synthetic browser checks passed at desktop and 390px widths. The exact candidate ZIP passed **509 native Windows Server tests, zero skips, in 376.817 seconds**, after correcting stale visible-date test assertions without changing application assets. [Functional receipt](validation/windows-server-admin-polish-2026-12-14.json).

A separate synthetic recovery drill restored **6 passages, 6 photos and 3 quarter files** into a fresh local folder in **Recovery hold**, using the existing approved runtime. Browser checks covered Live, archived Search, photos, details and history. Separate restored ASGI export checks verified six rows with and without photos; a browser-downloaded workbook was not captured. The restored `d37ce255` package and latest candidate have **38 byte-identical application assets**; the latest ZIP was not itself restored. This did **not** create a fresh VM, reinstall Windows/Python, or restore the actual large overnight backup.

This is dated functional evidence, **not a new SOC 2 assessment, security-probe rerun or operating-effectiveness conclusion**. The 3 December findings, OpenSSL runtime decision and all open site acceptance gates remain unchanged until IT records acceptance and ownership. Earlier evidence retains its original dates and scope.

The source-only demo update and normal trusted-HTTPS Admin UI checks passed. Original records, seven enabled accounts and ten protected configuration hashes were preserved; runtime, TLS, listener configuration and scheduled jobs were retained.
