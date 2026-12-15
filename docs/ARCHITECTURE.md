# PlateLog system architecture

Deployment view for the **native offline Windows Server deployment**. Staff and cameras connect directly to the server over separate HTTPS listeners. The ports below are the deployment defaults.

![PlateLog system architecture: clients, cameras, Windows Server, local storage and optional integrations](images/architecture.svg)

[Open editable SVG](images/architecture.svg) · [IT installation commands](../IT-COMMANDS.md)

## Connections and ports

Arrows show the **connection initiator → destination**. Responses return over the same established connection. Dashed arrows identify optional integrations or the Tester. Shaded network groups show logical roles; IT defines the actual VLANs, subnets and access rules.

| Initiator → destination | Protocol / destination port | Purpose |
| --- | --- | --- |
| Staff or Admin browser → PlateLog | HTTPS, TCP **443** by default | Live plate log, search, dashboard, exports and Admin. Both use the same listener. |
| AXIS camera → PlateLog | HTTPS POST, TCP **8766** by default | JSON vehicle events, with an optional embedded JPEG. Enable the camera listener separately. |
| PowerShell Tester → PlateLog | HTTPS POST, TCP **8766** | Simulated camera events using the paired, dedicated Tester credential. |
| PlateLog → AXIS VAPIX destination | HTTPS, TCP **443** by default or the configured device port | Optional timed output / virtual-input action when a matching rule is **Live**. |
| PlateLog → approved SMTP relay | Configured SMTP port / TLS mode; e.g. **587** with STARTTLS or **465** with implicit TLS | Optional rule email notifications. |
| PlateLog → approved file server | SMB, TCP **445**, only when using UNC paths | Read the scheduled registration CSV; write daily CSV reports and full recovery backups. Local folders need no SMB connection. |

Restrict Windows Firewall and network rules to the approved sources and destinations. Staff/camera ports are configurable and must differ. See [camera setup](../IT-COMMANDS.md#connect-one-camera) and [notification commissioning](HARDENING.md#5-commission-notifications).

## Server, storage and identity

- **Runtime:** native Python with FastAPI/Uvicorn. Both listeners run within the same Python application. The optional Windows Task Scheduler helper registers startup under Local Service; an alternate supervisor must use the configured non-admin runtime identity. Setup does not start the application automatically.
- **Local state:** SQLite in WAL mode plus local JPEG files. The database stores passages, current directory/cardholder records, blacklist, settings, rules and audit history. Keep the database, photos and quarterly SQLite archive files on local storage. The main database retains a searchable archive catalogue; Search, history and exports can consult it while Live remains limited to live storage.
- **Access:** Admin requires its password. Fresh staff sign-in is required; Admin can explicitly make main access optional without removing User accounts. Optional access opens the log, searches, photos and exports to the listener's network audience. Operator accounts have no Admin access. Each opt-in [REGSTAT screen](REGSTAT.md) has its own access choice. Camera HTTPS authentication is required per source. Commissioning intake is disabled until an Admin enables it. VAPIX passwords entered in Admin use Windows DPAPI machine-protected storage in the restricted database; existing VAPIX environment references remain compatible. SMTP passwords use the runtime environment.
- **File shares:** grant the runtime identity read access to the source CSV and appropriate write access to the report folder. Local Service is the setup default and presents anonymous credentials remotely; authenticated shares need an approved service identity and matching share/NTFS permissions.
- **Retention and archives:** nightly archiving defaults to **On**, **02:00**, with **90 days live** and older records preserved in quarterly files. Photo cleanup remains **90 days** independently. Archives have no automatic expiry; a paused/failed archive never enables unarchived passage deletion. Back up every recorded archive location with the main data. [Archive details](ARCHIVING.md). Directory records, the latest 30 import-review runs, reports and backups need separate retention policies.
- **TLS and operations:** IT supplies DNS, trust on browsers/cameras, clock synchronisation, firewall rules, renewal monitoring and backup/restore procedures. Both HTTPS listeners use the configured server certificate and key; certificate/startup configuration is separate from the writable data folder. PlateLog operates without public internet access.
- **Recovery backups:** Admin schedules complete verified sets to protected storage after IT registers the exact offline installation assets. An online SQLite snapshot, coordinated quarter copies and deferred photo-file deletion preserve a matched dataset while intake continues. The offline restore recreates the runtime and data in a fresh target, with intake and automated jobs held for acceptance. Backups also contain private keys and notification secrets; protect/encrypt them separately. [Rebuild procedure](BACKUP-RESTORE.md).

Use [IT-managed certificates or the generated fallback](CERTIFICATES.md), and follow the [hardening guide](HARDENING.md) and [production readiness and site acceptance](PRODUCTION-READINESS.md) before live use. Browser sound still requires a user gesture and a visible, connected page. **Log only** records a rule match without sending its VAPIX/email action.

This diagram describes implemented components as checked against the published application and deployment guides on **15 December 2026**. It is an architecture reference, not workplace acceptance or a security certification.
