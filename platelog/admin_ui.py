"""Shared Admin navigation, fields, contextual help and responsive layout."""

from html import escape

SECTIONS = {
    "axis-cameras": ("Axis cameras", "Connect cameras and configure their event intake and REGSTAT kiosk display."),
    "registered-vehicles": ("Registered vehicles", "Import and maintain the list used to recognise registered vehicles."),
    "team-vehicles": ("Team vehicles", "Manage team names and their vehicles independently of CSV imports."),
    "blacklisted-vehicles": ("Blacklisted vehicles", "Flag specific registrations and show operators the reason and instructions."),
    "ignored-vehicles": ("Ignored registrations", "Hide repeat misreads from Plate log while retaining their evidence."),
    "alarms": ("Alarm rules", "Choose what happens when a vehicle is read."),
    "audible-alerts": ("Audible alerts", "Choose the sounds staff hear for new vehicle reads."),
    "csv-reports": ("Scheduled day report", "Schedule a CSV report for the previous calendar day."),
    "archives": ("Archives", "Keep recent passages live and preserve older passages in quarterly archives."),
    "backups": ("Backups", "Schedule verified full backups and stage a recovery ZIP for restore."),
    "retention": ("Data & retention", "Manage stored passages, photos and automatic cleanup."),
    "access": ("Access & security", "Control sign-in requirements and the administrator password."),
    "post-accounts": ("User accounts", "Manage operator usernames, passwords and account access for teams such as Main Gate and Reception."),
    "system": ("System", "View the installed release and manage display time, Site Unregistered history and service settings."),
    "updates": ("Updates", "Check compatibility, stage a verified offline update and review update history."),
    "diagnostics": ("Diagnostics", "Download a support bundle for offline troubleshooting."),
}

# Only public setting names belong here. Never index rendered forms or stored
# values: searching must not expose a configured username, path or credential.
SEARCH_TERMS = {
    "axis-cameras": "camera event receiver http https push authentication credentials username password address enabled tester commissioning disable download sender regstat kiosk registration status green red endpoint name psf silence freshness last contact last passage offline",
    "registered-vehicles": "csv xlsx excel import replace paste text manual add vehicle current list search directory registration authorised authorized offboarded name psf scheduled refresh duplicate skipped",
    "team-vehicles": "team shared fleet pool vehicle registration owner name override manual independent csv imports",
    "blacklisted-vehicles": "blacklist blocked vehicle registration reason instructions alert",
    "ignored-vehicles": "ignore ignored misread plate registration hide viewer evidence",
    "alarms": "rule vapix relay output pulse smtp email mail notification registered unregistered offboarded blacklist command log only live",
    "audible-alerts": "audio sound chime ding tone siren volume registered unregistered offboarded blacklist mute",
    "csv-reports": "csv export report reports schedule scheduled daily nightly destination folder path read write permissions test previous day",
    "archives": "archive archiving ninety 90 days live window nightly quarterly quarter history storage folder search older preserve restore",
    "backups": "backup recovery restore rebuild full zip schedule interval frequency nightly destination folder path read write permissions test keep copies",
    "retention": "retention photo image cleanup purge delete expiry expiration days age storage",
    "access": "login sign in security authentication administrator admin password change required",
    "post-accounts": "user users account accounts post operator team username password reset enable disable active sessions revoke audit activity login sign in main gate reception",
    "system": "system version release revision build commit display time date timezone time zone clock ntp ports staff camera listener restart service site unregistered history days repeat vehicle previous visits",
    "updates": "offline update upgrade patch version release compatible compatibility jump bridge zip sha256 checksum rollback history stage",
    "diagnostics": "debug logs errors fault support download bundle troubleshooting one two three days all",
}


UNREGISTERED_HISTORY_HELP = (
    "Choose how far back the History column looks for earlier Site Unregistered visits by the same vehicle. "
    "Only vehicles currently marked Site Unregistered show this count. This setting does not delete records."
)


def setting_search_text(key: str) -> str:
    label, description = SECTIONS[key]
    return f"{label} {description} {SEARCH_TERMS.get(key, '')}".lower()


def section_url(key: str) -> str:
    return "/admin/alarms" if key == "alarms" else f"/admin?section={key}"


TERMINOLOGY_HELP = {
    "name": "Recorded vehicle owner/cardholder. Shared vehicles can have several linked people. A manually assigned team is shown as Team vehicle: followed by its name, including in reports. Vehicle details retain the imported owners. The plate does not identify the driver.",
    "psf": "Unique User Identifier supplied by your site. Leading zeros are preserved.",
    "authorised": "Whether access is valid in the supplied site record: Yes means authorised; No means not authorised.",
    "plate": "Vehicle registration plate(s). Commas separate multiple plates in an import; spaces within each plate are removed.",
    "registered": "Vehicle belongs to a manually assigned team or has at least one imported Authorised = Yes record. Team membership takes priority over Authorised = No. Blacklisting still takes priority for alerts.",
    "offboarded": "Vehicle has an imported Authorised = No record, with no linked Yes record and no Team vehicle assignment.",
    "unregistered": "Vehicle has no Team vehicle assignment and is absent from the current imported site directory. This does not refer to road registration.",
    "blacklisted": "Vehicle matches an enabled entry manually added to the blacklist. This is independent of site registration.",
}
TERM_LABELS = {"name": "Name", "psf": "PSF", "authorised": "Authorised", "plate": "Vehicle Registration",
               "registered": "Site Registered", "offboarded": "Offboarded User",
               "unregistered": "Site Unregistered", "blacklisted": "Blacklisted"}
SITE_REGISTRATION_HELP = " ".join(f"{TERM_LABELS[key]}: {TERMINOLOGY_HELP[key]}"
                                  for key in ("registered", "offboarded", "unregistered", "blacklisted"))


def help_tip(key: str, label: str, text: str) -> str:
    return (f'<span class="help-wrap"><button type="button" class="help-button" '
            f'aria-label="Help: {escape(label)}" aria-describedby="help-{escape(key)}" data-help>?</button>'
            f'<span id="help-{escape(key)}" class="help-tip" role="tooltip" hidden>{escape(text)}</span></span>')


def term_tip(key: str, term: str, label: str | None = None) -> str:
    return help_tip(key, label or TERM_LABELS[term], TERMINOLOGY_HELP[term])


def field(key: str, label: str, control: str, help_text: str = "", *, wide: bool = False) -> str:
    identity = f"field-{escape(key)}"
    for tag in ("input", "select", "textarea"):
        if f"<{tag}" in control:
            control = control.replace(f"<{tag}", f'<{tag} id="{identity}"', 1)
            break
    tip = help_tip(key, label, help_text) if help_text else ""
    return (f'<div class="field{" field-wide" if wide else ""}"><div class="field-label">'
            f'<label for="{identity}">{escape(label)}</label>{tip}</div>{control}</div>')


def admin_shell(section: str, content: str, csrf: str, *, message: str = "", error: bool = False,
                actions: str = "", heading: str = "", description: str | None = None,
                show_updates: bool = False) -> str:
    section = section if section in SECTIONS else "axis-cameras"
    title, intro = SECTIONS[section]
    title = heading or title
    intro = description if description is not None else intro
    links, options = [], []
    for key, (label, description_text) in SECTIONS.items():
        if key == "updates" and not show_updates:
            continue
        current = ' aria-current="page"' if key == section else ""
        links.append(f'<a href="{section_url(key)}" data-admin-search-link '
                     f'data-search="{escape(setting_search_text(key))}"{current}>'
                     f'<span>{escape(label)}</span><span class="setting-summary">{escape(description_text)}</span></a>')
        options.append(f'<option value="{section_url(key)}"{" selected" if key == section else ""}>{escape(label)}</option>')
    notice = (f'<p class="notice{" error" if error else ""}" role="{"alert" if error else "status"}">{escape(message)}</p>'
              if message else "")
    search_help = help_tip("settings-search", "Search settings",
        "Find a settings section by name or setting, such as password, SMTP, retention or backup. Choose a result to open it. Searching does not change or save settings.")
    return f'''<div class="admin-shell"><aside class="admin-sidebar"><h2>Administration</h2>
        <div class="admin-settings-search"><div class="settings-search-label"><label for="admin-settings-search">Search settings</label>{search_help}</div>
        <input id="admin-settings-search" type="search" data-admin-search placeholder="e.g. backup" autocomplete="off" spellcheck="false" aria-controls="admin-settings-links" aria-describedby="admin-settings-search-status">
        <p id="admin-settings-search-status" class="settings-search-status" data-admin-search-status role="status" aria-live="polite" aria-atomic="true" hidden></p></div>
        <nav id="admin-settings-links" aria-label="Admin settings">{"".join(links)}</nav>
        <div class="mobile-admin-nav"><label for="admin-section-nav">Settings section</label>
        <select id="admin-section-nav" data-admin-nav>{"".join(options)}</select></div>
        <form method="post" action="/admin/logout"><input type="hidden" name="csrf" value="{escape(csrf)}">
        <button class="secondary" type="submit">Sign out</button></form></aside>
        <div class="admin admin-content"><div class="admin-heading"><div><h2>{escape(title)}</h2>
        <p class="section-intro">{escape(intro)}</p></div>{actions}</div>{notice}{content}</div></div>'''


CSS = """
.admin-page { background: #fff; }
.admin-page main { padding: 0; }
.admin-page main > header { display:flex; align-items:center; justify-content:space-between; gap:16px;
    padding:10px 28px; margin:0; background:#172638; color:#fff; min-height:44px; }
.admin-page main > header h1 { font-size:28px; letter-spacing:-.035em; }
.admin-page .header-top > div { display:flex; align-items:center; gap:24px; }
.admin-page .header-top p { color:#e4edf5; font-size:15px; padding-left:24px; border-left:1px solid #5c6b7b; }
.admin-page .tabs { margin:0; border:0; gap:12px; }
.admin-page .tabs a { color:#fff; padding:7px 16px; border:0; border-radius:5px; font-size:15px; }
.admin-page .tabs a[aria-current] { background:#194b79; }
.admin-shell { display:grid; grid-template-columns:232px minmax(0,1fr); min-height:calc(100dvh - 64px); }
.admin-sidebar { background:#f4f7fa; padding:24px 12px; border-right:1px solid #d3dce5; }
.admin-sidebar h2 { font-size:19px; margin:0 12px 20px; }
.admin-sidebar [hidden] { display:none !important; }
.admin-settings-search { margin:0 8px 16px; }
.settings-search-label { display:flex; align-items:center; gap:7px; margin-bottom:6px; }
.settings-search-label label { font-size:13px; font-weight:600; color:#40576e; }
.admin-settings-search input { box-sizing:border-box; width:100%; min-width:0; padding:9px 10px; border:1px solid #9eacb9;
    border-radius:5px; background:#fff; color:#172638; font:14px/1.35 system-ui,sans-serif; }
.settings-search-status { margin:7px 2px 0; color:#4b5d70; font-size:12px; }
.admin-sidebar nav { display:grid; gap:4px; }
.admin-sidebar nav a { display:block; padding:10px 12px; font-size:15px; color:#172638; text-decoration:none; border-radius:5px; }
.admin-sidebar nav .setting-summary { display:none; }
.admin-sidebar.searching nav .setting-summary { display:block; font-size:12px; line-height:1.45; margin-top:3px; opacity:.85; }
.admin-sidebar nav a:hover { background:#e3ebf4; }
.admin-sidebar nav a[aria-current] { background:#194b79; color:white; font-weight:650; }
.admin-sidebar form { margin:28px 12px 0; }
.mobile-admin-nav { display:none; }
.admin.admin-content { max-width:none; min-width:0; padding:24px 32px 44px; font-size:15px; }
.admin-content .admin-heading { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; margin-bottom:24px; }
.admin-heading h2 { font-size:28px; line-height:1.2; letter-spacing:-.025em; margin:0; }
.admin .section-intro { color:#4b5d70; margin:6px 0 0; }
.admin-content :is(h3,h4) { margin:24px 0 10px; font-size:19px; line-height:1.4; }
.admin-content > section:first-of-type > h3:first-child { margin-top:0; }
.admin-content section + section { margin-top:28px; padding-top:20px; border-top:1px solid #d3dce5; }
.admin-content p { max-width:85ch; }
.release-revision { overflow-wrap:anywhere; }
.admin-content form { display:flex; flex-wrap:wrap; gap:16px; align-items:flex-end; margin-top:16px; }
.admin-content .form-grid, .admin-content .camera-form { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px 24px; }
.admin-content .field { display:flex; flex-direction:column; min-width:0; gap:6px; }
.admin-content .field-label { display:flex; align-items:center; gap:7px; min-height:22px; }
.admin-content .field-label label { display:inline; font-weight:600; font-size:14px; }
.admin-content .field-wide, .admin-content .form-actions, .admin-content .form-note { grid-column:1/-1; }
.admin-content :is(input:not([type="checkbox"]):not([type="hidden"]),select,textarea) {
    box-sizing:border-box; min-width:0; width:100%; max-width:100%; padding:9px 11px; border:1px solid #9eacb9;
    border-radius:5px; background:#fff; color:#172638; font:15px/1.35 system-ui,sans-serif; }
.admin-content input[type="number"] { width:100%; }
.admin-content input[type="checkbox"] { width:17px; height:17px; accent-color:#194b79; flex-shrink:0; }
.admin-content .enable { flex-direction:row; align-items:center; gap:10px; font-weight:500; }
.admin-content .enable > label.enable { width:auto; }
.admin-content .enable .help-wrap { margin-left:0; }
.admin-content button, .admin-content .camera-add, .admin-sidebar button { font:600 14px/1.4 system-ui,sans-serif; padding:9px 14px; }
.admin-content .camera-add { display:inline-block; white-space:nowrap; }
.admin-page .secondary, .admin-content .sound-tests button { background:#fff; color:#194b79; border:1px solid #9eacb9; }
.admin-page button:hover, .admin-content .camera-add:hover { filter:brightness(.95); }
.admin-content .form-actions { display:flex; gap:12px; align-items:center; flex-wrap:wrap; }
.admin-content .form-note { color:#4b5d70; font-size:14px; margin:0; }
.admin-content .update-command { background:#f4f7fa; border:1px solid #d3dce5; border-radius:5px;
    max-width:100%; padding:12px; white-space:pre-wrap; overflow-wrap:anywhere; user-select:all; }
.admin-content .notice { background:#edf4fa; padding:12px 14px; border-left:3px solid #194b79; margin:0 0 20px; }
.admin-content .notice.error { border-color:#a32c2c; color:#7c2323; background:#fff2f2; }
.admin-content .notice:empty { display:none; }
.admin-content .camera-heading { margin-bottom:12px; }
.admin-content .camera-heading h3 { margin:0; }
.admin-content .camera-editor, .admin-content .rule-editor { margin-top:20px; padding:18px 20px; background:#fff; border:1px solid #c3cfda; border-radius:6px; }
.admin-content :is(.camera-editor,.rule-editor) > :is(h3,h4):first-child { margin-top:0; }
.admin-content .camera-table { margin-top:12px; }
.admin-content .camera-table :is(td,th) { font-size:14px; padding:11px 12px; }
.admin-content table code { font-size:12px; overflow-wrap:anywhere; white-space:normal; }
.admin-content .camera-table code { max-width:40ch; display:inline-block; }
.admin-content .camera-table a + a { margin-left:12px; }
.admin-content .camera-remove { color:#912323; }
.archive-job-progress { display:grid; gap:8px; max-width:640px; margin:12px 0 18px; }
.archive-job-progress label { font-weight:600; }
.archive-job-progress progress { width:100%; height:18px; accent-color:#194b79; }
[data-archive-status][data-result="error"] progress { accent-color:#912323; }
.archive-job-progress span { color:#4b5d70; font-size:14px; }
.admin-content .camera-password input { width:100%; }
.admin-content .alarm-rule-form { display:block; }
.admin-content .alarm-action-fields { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px 24px;
    padding:0; margin:20px 0 0; border:0; min-width:0; }
.admin-content .alarm-action-fields legend { font-size:18px; font-weight:650; margin-bottom:10px; }
.admin-content .alarm-rule-form textarea { min-width:0; resize:vertical; }
.admin-content .alarm-rule-form > .form-actions { margin-top:18px; }
.admin-content [hidden] { display:none !important; }
.admin-content .subtabs { display:flex; gap:6px; border-bottom:1px solid #c3cfda; margin-bottom:24px; }
.admin-content .subtabs a { padding:9px 14px; text-decoration:none; border-bottom:3px solid transparent; color:#4b5d70; font-weight:600; }
.admin-content .subtabs a[aria-current] { color:#194b79; border-bottom-color:#194b79; }
.admin-content .smtp-warning { color:#8b3c17; }
.admin-content .storage-summary { display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:12px; padding:14px 0; }
.admin-content .storage-summary div { display:grid; gap:3px; }
.admin-content .storage-summary dt { color:#4b5d70; font-size:13px; }
.admin-content .storage-summary dd { font-size:20px; font-weight:600; margin:0; }
.admin-content .danger-zone { border:1px solid #e4bcbc; border-radius:6px; padding:16px 20px; margin-top:28px; }
.admin-content .danger-zone h3 { margin-top:0; }
.admin-content .danger { background:#a32c2c; }
.admin-content .activity-list { padding:0; list-style:none; }
.admin-content .activity-list li { padding:10px 0; border-bottom:1px solid #e3ebf4; }
.admin-content .activity-list time { display:block; color:#4b5d70; font-size:13px; }
.admin-content details > summary { cursor:pointer; font-weight:600; color:#194b79; }
.admin-content .review-table { max-width:100%; }
.admin-content .rule-summary { color:#4b5d70; display:block; font-size:13px; }
.admin-content .tester-choice { margin-top:16px; }
.admin-content .tester-choice[hidden] { display:none; }
.admin-content .tester-choice label { display:inline-flex; gap:8px; align-items:center; margin-right:8px; font-weight:600; }
.help-wrap { display:inline-flex; position:relative; align-items:center; flex-shrink:0; }
button.help-button { display:inline-flex; justify-content:center; align-items:center; padding:0; width:19px; height:19px;
    border:1px solid #64778a; border-radius:50%; background:transparent; color:#40576e; font:600 12px/1 system-ui,sans-serif; cursor:help; }
.help-tip { position:fixed; z-index:1000; box-sizing:border-box; width:max-content; max-width:min(320px,calc(100vw - 24px));
    background:#172638; color:#fff; border-radius:5px; padding:10px 12px; font:400 13px/1.5 system-ui,sans-serif;
    box-shadow:0 3px 10px #17263826; white-space:normal; pointer-events:auto; }
.help-tip[hidden] { display:none; }
.admin-page :focus-visible { outline:3px solid #4385bf; outline-offset:3px; }
.admin-login { padding:32px 24px; max-width:30rem; margin:32px auto; }
.admin-login h2 { font-size:26px; }
.admin-content pre { max-width:100%; overflow-x:auto; padding:12px; background:#f3f6fa; border-radius:6px; font-size:12px; }
.admin-login form { display:grid; gap:16px; }
@media (max-width:1050px) { .admin-shell { grid-template-columns:200px minmax(0,1fr); }
    .admin.admin-content { padding:24px; } }
@media (max-width:760px) {
    .admin-page main > header { padding:10px 16px; gap:8px; }
    .admin-page .header-top p { display:none; }
    .admin-page .tabs { gap:4px; }
    .admin-page .tabs a { padding:7px 10px; }
    .admin-shell { display:block; }
    .admin-sidebar { display:flex; align-items:center; flex-wrap:wrap; gap:12px; padding:12px 16px; border:0; border-bottom:1px solid #d3dce5; }
    .admin-sidebar h2, .admin-sidebar nav { display:none; }
    .admin-settings-search { flex:1 0 100%; margin:0; }
    .admin-sidebar.searching nav { display:grid; flex:1 0 100%; }
    .admin-sidebar.searching .mobile-admin-nav { display:none; }
    .admin-sidebar form { margin:0; padding-top:17px; }
    .mobile-admin-nav { display:grid; flex:1; min-width:0; gap:4px; color:#4b5d70; font-size:12px; }
    .mobile-admin-nav select { width:100%; min-width:0; padding:8px; color:#172638; background:white; border:1px solid #9eacb9;
        border-radius:5px; font:14px system-ui,sans-serif; }
    .admin.admin-content { padding:22px 16px 36px; }
    .admin-heading h2 { font-size:25px; }
    .admin-content .admin-heading { gap:12px; }
    .admin-content .camera-editor, .admin-content .rule-editor { padding:16px; }
    .admin-content .subtabs a { padding:8px 10px; font-size:14px; }
    .admin-content .storage-summary { grid-template-columns:repeat(2,minmax(0,1fr)); }
}
@media (max-width:600px) {
    .admin-content .form-grid, .admin-content .camera-form, .admin-content .alarm-action-fields { grid-template-columns:minmax(0,1fr); }
}
"""

JS = r"""
(() => {
    const nav = document.querySelector('[data-admin-nav]');
    nav?.addEventListener('change', () => { location.href = nav.value; });
    const updateForm = document.querySelector('[data-update-stage]');
    updateForm?.addEventListener('submit', async event => {
        event.preventDefault();
        const result = updateForm.querySelector('[data-update-result]');
        const button = updateForm.querySelector('button[type="submit"]');
        const file = updateForm.elements.package.files[0];
        if (!file || !file.size || file.size > Number(updateForm.dataset.maxBytes)) {
            result.textContent = 'Choose a non-empty ZIP up to 128 MiB.';
            return;
        }
        button.disabled = true;
        result.textContent = 'Uploading and checking the offline ZIP…';
        try {
            const response = await fetch(updateForm.action, {method: 'POST', redirect: 'error',
                headers: {'Content-Type': 'application/zip', 'X-PlateLog-CSRF': updateForm.elements.csrf.value,
                          'X-PlateLog-SHA256': updateForm.elements.sha256.value.trim()}, body: file});
            const data = await response.json();
            if (response.ok && data.status === 'ready') {
                location.href = '/admin?section=updates';
                return;
            }
            result.textContent = data.message || data.detail || 'The update could not be staged.';
        } catch {
            result.textContent = 'The update could not be staged. Check your connection and try again.';
        } finally {
            button.disabled = false;
        }
    });
    const search = document.querySelector('[data-admin-search]');
    if (search) {
        const sidebar = search.closest('.admin-sidebar');
        const links = Array.from(sidebar.querySelectorAll('[data-admin-search-link]'));
        const status = sidebar.querySelector('[data-admin-search-status]');
        const visibleLinks = () => links.filter(link => !link.hidden);
        function filterSettings() {
            const words = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
            for (const link of links) link.hidden = words.some(word => !link.dataset.search.includes(word));
            sidebar.classList.toggle('searching', words.length > 0);
            status.hidden = !words.length;
            if (words.length) {
                const count = visibleLinks().length;
                status.textContent = count ? `${count} ${count === 1 ? 'section' : 'sections'} found. Choose a result.`
                    : 'No settings found. Try camera, password or backup.';
            } else status.textContent = '';
        }
        search.addEventListener('input', filterSettings);
        search.addEventListener('search', filterSettings);
        search.addEventListener('keydown', event => {
            if (event.key === 'Escape') { search.value = ''; filterSettings(); }
            if (search.value.trim() && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
                const found = visibleLinks();
                if (found.length) { event.preventDefault(); found[event.key === 'ArrowDown' ? 0 : found.length - 1].focus(); }
            }
        });
        for (const link of links) link.addEventListener('keydown', event => {
            if (!search.value.trim()) return;
            const found = visibleLinks(), index = found.indexOf(link);
            if (event.key === 'ArrowUp') { event.preventDefault(); (found[index - 1] || search).focus(); }
            if (event.key === 'ArrowDown' && found[index + 1]) { event.preventDefault(); found[index + 1].focus(); }
            if (event.key === 'Escape') { search.value = ''; filterSettings(); search.focus(); }
        });
        filterSettings();
    }
    // Older documentation links still select the right Admin section.
    if (document.querySelector('.admin-shell') && location.pathname === '/admin' && !location.search.includes('section=')) {
        const aliases = {'axis-cameras':'axis-cameras','camera-editor':'axis-cameras',
            'registered-vehicles':'registered-vehicles','registered-refresh':'registered-vehicles',
            'audible-alerts':'audible-alerts','csv-reports':'csv-reports','register-access':'access'};
        const section = aliases[location.hash.slice(1)];
        if (section) { const url = new URL(location.href); url.searchParams.set('section', section); location.replace(url.href); }
    }
    let open, pinned = false;
    function closeHelp() {
        if (open) open.querySelector('[role="tooltip"]').hidden = true;
        open = undefined; pinned = false;
    }
    function showHelp(wrap) {
        if (open !== wrap) closeHelp();
        open = wrap;
        const button = wrap.querySelector('[data-help]');
        const tip = wrap.querySelector('[role="tooltip"]');
        tip.hidden = false;
        const target = button.getBoundingClientRect(), box = tip.getBoundingClientRect();
        tip.style.left = `${Math.max(12, Math.min(target.left, innerWidth - box.width - 12))}px`;
        const below = target.bottom + 8;
        tip.style.top = `${Math.max(8, below + box.height < innerHeight - 8 ? below : target.top - box.height - 8)}px`;
    }
    // Delegate so help also works in live-updated table headers.
    document.addEventListener('pointerover', event => {
        const wrap = event.target.closest?.('.help-wrap');
        if (wrap && !wrap.contains(event.relatedTarget)) showHelp(wrap);
    });
    document.addEventListener('pointerout', event => {
        const wrap = event.target.closest?.('.help-wrap');
        if (wrap && !wrap.contains(event.relatedTarget) && !pinned && document.activeElement !== wrap.querySelector('[data-help]')) closeHelp();
    });
    document.addEventListener('focusin', event => {
        const button = event.target.closest?.('[data-help]');
        if (button) showHelp(button.closest('.help-wrap'));
    });
    document.addEventListener('focusout', event => {
        if (open && event.target === open.querySelector('[data-help]')) closeHelp();
    });
    document.addEventListener('click', event => {
        const button = event.target.closest?.('[data-help]');
        if (!button) return;
        const wrap = button.closest('.help-wrap');
        if (open === wrap && pinned) closeHelp(); else { showHelp(wrap); pinned = true; }
    });
    document.addEventListener('keydown', event => { if (event.key === 'Escape') closeHelp(); });
    document.addEventListener('pointerdown', event => { if (open && !open.contains(event.target)) closeHelp(); });
    addEventListener('resize', closeHelp);
    addEventListener('scroll', closeHelp, true);
    for (const form of document.querySelectorAll('[data-rule-editor]')) {
        const action = form.querySelector('[name="action"]');
        const camera = form.querySelector('[name="camera"]');
        const tester = form.querySelector('[name="include_tester"]');
        function update() {
            for (const group of form.querySelectorAll('[data-alarm-action]')) {
                const active = action.value === 'both' || action.value === group.dataset.alarmAction;
                group.hidden = !active;
                group.disabled = !active;
            }
            const allowTester = camera.value === '*';
            form.querySelector('[data-rule-tester]').hidden = !allowTester;
            form.querySelector('[data-rule-tester-only]').hidden = camera.value !== 'platelog-tester';
            tester.disabled = !allowTester;
            if (!allowTester) tester.checked = false;
        }
        action.addEventListener('change', update);
        camera.addEventListener('change', update); update();
    }
    const security = document.querySelector('#field-smtp-security');
    if (security) {
        const warning = document.querySelector('[data-smtp-plain-warning]');
        function updateSecurity() { warning.hidden = security.value !== 'none'; }
        security.addEventListener('change', updateSecurity); updateSecurity();
    }
    const archive = document.querySelector('[data-archive-status]');
    if (archive) {
        let stopped = false, busy = archive.dataset.result === 'running';
        const progress = archive.querySelector('progress');
        function text(selector, value, fallback = 'None yet') {
            const element = archive.querySelector(selector), label = value || fallback;
            if (element && element.textContent !== label) element.textContent = label;
        }
        async function updateArchive() {
            if (stopped) return;
            try {
                const response = await fetch('/admin/archives/status', {credentials:'same-origin', cache:'no-store'});
                if (response.status === 403) {
                    text('[data-archive-message]', 'Admin session expired. Sign in again to check archive status.');
                    archive.querySelector('[data-archive-progress]').hidden = true;
                    stopped = true; return;
                }
                if (!response.ok) throw new Error('Archive status is temporarily unavailable. Retrying…');
                const state = (await response.json()).status;
                busy = state.busy;
                archive.dataset.result = state.result;
                text('[data-archive-message]', state.message);
                text('[data-archive-attempt]', state.attempted_at);
                text('[data-archive-success]', state.last_success);
                for (const key of ['passages','packets','photos','files']) {
                    text('[data-archive-counter="' + key + '"] dd', state.counters[key]);
                }
                const message = archive.querySelector('[data-archive-message]');
                message.classList.toggle('error', state.result === 'error');
                message.setAttribute('role', state.result === 'error' ? 'alert' : 'status');
                archive.querySelector('[data-archive-progress]').hidden = !state.progress_visible;
                text('[data-archive-progress-label]', state.progress.label);
                text('[data-archive-progress-detail]', state.progress.detail, '');
                progress.hidden = !state.progress.show_meter;
                if (state.progress.percent === null) progress.removeAttribute('value');
                else progress.value = state.progress.percent;
            } catch (error) { text('[data-archive-message]', error.message); }
            if (!stopped) setTimeout(updateArchive, document.hidden ? 30000 : busy ? 2000 : 10000);
        }
        addEventListener('pagehide', () => { stopped = true; }, {once:true});
        setTimeout(updateArchive, 1000);
    }
    const backup = document.querySelector('[data-backup-status]');
    if (backup) {
        let stopped = false;
        function text(key, value) {
            const item = backup.querySelector('[data-backup-' + key + ']');
            const label = value || 'None yet';
            if (item && item.textContent !== label) item.textContent = label;
        }
        async function updateBackup() {
            if (stopped) return;
            try {
                const response = await fetch('/admin/backups/status', {credentials:'same-origin', cache:'no-store'});
                if (response.status === 403) {
                    text('message', 'Admin session expired. Sign in again to check backup status.');
                    stopped = true; return;
                }
                if (!response.ok) throw new Error('Backup status is temporarily unavailable. Reload this page to retry.');
                const data = await response.json(), state = data.status;
                text('message', state.message);
                text('attempt', state.attempted_at_display ?? state.attempted_at);
                text('success', state.last_success_display ?? state.last_success);
                text('size', state.size_label);
                text('files', state.files_label);
                text('verification', state.verification_label);
                text('name', state.backup_name);
                text('sha256', state.sha256);
                text('phase', state.phase_label || 'Backup queued or running');
                text('progress-at', state.progress_at_display || 'None yet');
                const meter = backup.querySelector('[data-backup-meter]');
                if (Number.isInteger(state.phase_percent)) meter.value = state.phase_percent;
                else meter.removeAttribute('value');
                const restoreChecksum = document.querySelector('[data-backup-restore-checksum]');
                const noChecksum = document.querySelector('[data-backup-no-checksum]');
                const checksumAvailable = state.sha256 !== 'None yet';
                restoreChecksum.hidden = !checksumAvailable;
                noChecksum.hidden = checksumAvailable;
                backup.dataset.result = state.result;
                const failed = state.result === 'error' || state.result === 'failed';
                const message = backup.querySelector('[data-backup-message]');
                message.classList.toggle('error', failed);
                message.setAttribute('role', failed ? 'alert' : 'status');
                const busy = state.result === 'queued' || state.result === 'running' || state.result === 'verifying';
                backup.querySelector('[data-backup-progress]').hidden = !busy;
                const button = document.querySelector('[data-backup-now]');
                if (button) button.disabled = busy || !data.recovery.available || data.recovery_hold || !data.configured;
            } catch (error) { text('message', error.message); }
            if (!stopped) setTimeout(updateBackup, document.hidden ? 30000 : 5000);
        }
        addEventListener('pagehide', () => { stopped = true; }, {once:true});
        setTimeout(updateBackup, 1500);
    }

    const restore = document.querySelector('[data-restore-upload]');
    if (restore) {
        const inbox = '/admin/backups/restore-inbox';
        const message = document.querySelector('[data-restore-message]');
        const panel = document.querySelector('[data-restore-staged]');
        const backupPath = panel.querySelector('[data-restore-path]');
        const backupHash = panel.querySelector('[data-restore-hash]');
        const remove = panel.querySelector('[data-restore-discard]');
        const interruptedPanel = document.querySelector('[data-restore-interrupted]');
        const interruptedMessage = interruptedPanel.querySelector('[data-restore-interrupted-message]');
        const clearInterrupted = interruptedPanel.querySelector('[data-restore-clear-interrupted]');
        const send = restore.querySelector('[data-restore-upload-button]');
        const cancel = restore.querySelector('[data-restore-cancel]');
        const progress = restore.querySelector('[data-restore-progress]');
        const meter = progress.querySelector('progress');
        const fileInput = restore.elements.backup;
        const checksum = restore.elements.sha256;
        let staged = null, interrupted = null, xhr = null;

        function showStaged(result) {
            staged = result.staged;
            interrupted = result.interrupted || null;
            panel.hidden = !staged;
            interruptedPanel.hidden = !interrupted;
            clearInterrupted.hidden = interrupted?.state !== 'interrupted';
            interruptedMessage.textContent = interrupted?.state === 'interrupted'
                ? 'The previous upload was interrupted. Clear it before uploading another ZIP.'
                : 'Restore storage needs review. Use a local backup ZIP in Windows Setup or ask IT to check the restore inbox.';
            backupPath.textContent = staged ? staged.path : '';
            backupHash.textContent = staged ? staged.sha256 : '';
            send.disabled = Boolean(xhr || staged || interrupted);
        }

        async function loadInbox() {
            try {
                const response = await fetch(inbox, {credentials:'same-origin', cache:'no-store'});
                const result = await response.json();
                if (!response.ok) throw new Error(result.detail || 'Restore storage is unavailable.');
                if (!xhr) showStaged(result);
            } catch (error) { message.textContent = error.message; }
        }

        restore.addEventListener('submit', (event) => {
            event.preventDefault();
            const file = fileInput.files[0];
            if (!file || xhr || staged || interrupted) return;
            xhr = new XMLHttpRequest();
            send.disabled = true;
            cancel.hidden = false;
            progress.hidden = false;
            meter.value = 0;
            message.textContent = 'Uploading backup ZIP.';
            xhr.open('POST', inbox);
            xhr.responseType = 'json';
            xhr.setRequestHeader('Content-Type', 'application/zip');
            xhr.setRequestHeader('X-PlateLog-CSRF', restore.elements.csrf.value);
            xhr.setRequestHeader('X-PlateLog-SHA256', checksum.value.trim());
            xhr.upload.addEventListener('progress', (e) => {
                if (e.lengthComputable) meter.value = e.loaded * 100 / e.total;
            });
            xhr.upload.addEventListener('load', () => {
                cancel.hidden = true;
                meter.removeAttribute('value');
                message.textContent = 'Checking the uploaded ZIP.';
            });
            xhr.addEventListener('load', () => {
                const result = xhr.response;
                if (xhr.status === 200 && result?.staged) {
                    showStaged(result);
                    message.textContent = 'ZIP verified and ready for Windows Setup.';
                    fileInput.value = '';
                    checksum.value = '';
                } else message.textContent = result?.detail || 'The backup upload did not complete.';
            });
            xhr.addEventListener('error', () => { message.textContent = 'The connection was interrupted.'; });
            xhr.addEventListener('abort', () => { message.textContent = 'Upload cancelled.'; });
            xhr.addEventListener('loadend', () => {
                xhr = null;
                cancel.hidden = true;
                progress.hidden = true;
                send.disabled = Boolean(staged || interrupted);
                void loadInbox();
            });
            xhr.send(file);
        });
        cancel.addEventListener('click', () => { if (xhr) xhr.abort(); });
        remove.addEventListener('click', async () => {
            if (!staged || !confirm('Remove this staged upload from the destination server?')) return;
            if (remove.disabled) return;
            remove.disabled = true;
            try {
                const body = new URLSearchParams({csrf:restore.elements.csrf.value, sha256:staged.sha256});
                const response = await fetch(inbox + '/discard', {method:'POST', credentials:'same-origin', body});
                const result = await response.json();
                if (!response.ok) throw new Error(result.detail || 'Could not remove the staged upload.');
                showStaged(result);
                message.textContent = 'Staged upload removed.';
            } catch (error) { message.textContent = error.message; }
            finally { remove.disabled = false; }
        });
        clearInterrupted.addEventListener('click', async () => {
            if (!interrupted?.id || clearInterrupted.disabled || !confirm('Clear the incomplete restore upload?')) return;
            clearInterrupted.disabled = true;
            try {
                const body = new URLSearchParams({csrf:restore.elements.csrf.value, upload_id:interrupted.id});
                const response = await fetch(inbox + '/clear-interrupted', {method:'POST', credentials:'same-origin', body});
                const result = await response.json();
                if (!response.ok) throw new Error(result.detail || 'Could not clear the interrupted upload.');
                message.textContent = 'Interrupted upload cleared. You can upload the ZIP again.';
                await loadInbox();
            } catch (error) { message.textContent = error.message; }
            finally { clearInterrupted.disabled = false; }
        });
        loadInbox();
    }
})();
"""
