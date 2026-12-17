"""Bounded, read-only Administrator view of the current vehicle directory."""

import json
from contextlib import closing
from dataclasses import dataclass
from html import escape
from urllib.parse import urlencode

from .admin_ui import SITE_REGISTRATION_HELP, TERMINOLOGY_HELP, field, help_tip, term_tip
from .axis import plate_key
from .directory import STATUS_LABELS, status_sql


PAGE_SIZE = 25
SEARCH_LIMIT = 200
STATUSES = {"": "All vehicles", "registered": STATUS_LABELS["registered"],
            "offboarded": STATUS_LABELS["offboarded"]}


@dataclass
class DirectoryPage:
    rows: list[dict]
    total: int
    counts: dict
    page: int
    pages: int
    query: str
    status: str


def _literal_pattern(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def directory_page(store, q: str = "", status: str = "", page: int = 1) -> DirectoryPage:
    """Filter before LIMIT; count and results describe one SQLite snapshot."""
    if not isinstance(q, str) or len(q) > SEARCH_LIMIT:
        raise ValueError(f"Search the directory using up to {SEARCH_LIMIT} characters.")
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError("Choose All vehicles, Site Registered or Offboarded User.")
    if isinstance(page, bool) or not isinstance(page, (int, str)):
        raise ValueError("Choose a valid directory page.")
    try:
        number = max(1, int(page))
    except ValueError as exc:
        raise ValueError("Choose a valid directory page.") from exc
    query = q.strip()
    where, arguments = [], []
    if status:
        where.append(f"({status_sql('d')})=?")
        arguments.append(status)
    if query:
        fields, values = [], []
        key = plate_key(query) if all(char.isalnum() or char.isspace() or char in "-." for char in query) else ""
        if key:
            fields.append("d.plate_key LIKE ? ESCAPE '\\'")
            values.append(_literal_pattern(key))
        fields.append("""EXISTS (SELECT 1 FROM json_each(d.cardholders) person
            WHERE directory_casefold(json_extract(person.value,'$.name')) LIKE ? ESCAPE '\\'
               OR directory_casefold(json_extract(person.value,'$.psf')) LIKE ? ESCAPE '\\')""")
        pattern = _literal_pattern(query.casefold())
        values.extend((pattern, pattern))
        where.append("(" + " OR ".join(fields) + ")")
        arguments.extend(values)
    condition = " WHERE " + " AND ".join(where) if where else ""
    with closing(store.connect()) as db:
        # The per-connection function gives names and PSF values Unicode case
        # folding without changing stored values or the database schema.
        db.create_function("directory_casefold", 1, lambda value: str(value or "").casefold(), deterministic=True)
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        effective_status = status_sql("d")
        counts = dict(db.execute(f"SELECT {effective_status},count(*) FROM vehicle_directory d GROUP BY 1"))
        total = db.execute("SELECT count(*) FROM vehicle_directory d" + condition, arguments).fetchone()[0]
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        number = min(number, pages)
        rows = db.execute(f"SELECT d.plate_key,d.plate,d.status AS imported_status,d.cardholders,{effective_status} AS status,"
                          "(SELECT t.name FROM team_vehicle_plates m JOIN vehicle_teams t ON t.id=m.team_id WHERE m.plate_key=d.plate_key) AS team_name FROM vehicle_directory d"
                          + condition + " ORDER BY d.plate_key LIMIT ? OFFSET ?",
                          (*arguments, PAGE_SIZE, (number - 1) * PAGE_SIZE)).fetchall()
    result = []
    for row in rows:
        people = json.loads(row["cardholders"])
        result.append({**dict(row), "cardholders": people,
                       "shared_vehicle": len({(person["name"], person["psf"]) for person in people}) > 1,
                       "registration_conflict": (any(person["authorised"] for person in people)
                                                 and any(not person["authorised"] for person in people))})
    counts = {"registered": counts.get("registered", 0), "offboarded": counts.get("offboarded", 0)}
    counts["total"] = sum(counts.values())
    return DirectoryPage(result, total, counts, number, pages, query, status)


def directory_url(q: str = "", status: str = "", page: int = 1) -> str:
    query = {"section": "registered-vehicles", "view": "current"}
    if q:
        query["directory_q"] = q
    if status:
        query["directory_status"] = status
    if page != 1:
        query["directory_page"] = str(page)
    return "/admin?" + urlencode(query)


def _people(row: dict) -> str:
    if not row["cardholders"]:
        return '<span class="muted">No cardholder details provided</span>'
    people = []
    for person in row["cardholders"]:
        name = escape(person["name"]) or '<span class="muted">Not provided</span>'
        psf = escape(person["psf"]) or '<span class="muted">Not provided</span>'
        people.append(f'<li><span><strong title="{escape(TERMINOLOGY_HELP["name"])}">Name:</strong> {name}</span>'
                      f'<span><strong title="{escape(TERMINOLOGY_HELP["psf"])}">PSF #:</strong> {psf}</span>'
                      f'<span><strong title="{escape(TERMINOLOGY_HELP["authorised"])}">Authorised:</strong> {"Yes" if person["authorised"] else "No"}</span></li>')
    return '<ul class="directory-people">' + "".join(people) + '</ul>'


def render_directory(store, q: str = "", status: str = "", page: int = 1) -> str:
    current = directory_page(store, q, status, page)
    search = field("directory-query", "Search current directory",
                   f'<input type="search" name="directory_q" value="{escape(current.query)}" '
                   f'maxlength="{SEARCH_LIMIT}" autocomplete="off" spellcheck="false">',
                   "Find a vehicle registration, linked cardholder name or PSF number. This searches the current imported list, not vehicle passage history. Spaces, dashes and dots are ignored when matching registrations.")
    options = "".join(f'<option value="{key}"{" selected" if key == current.status else ""}>{escape(label)}</option>'
                      for key, label in STATUSES.items())
    filtering = field("directory-status", "Site registration", f'<select name="directory_status">{options}</select>',
                      SITE_REGISTRATION_HELP)
    body = []
    for row in current.rows:
        notes = []
        if row["team_name"]:
            notes.append(f'<span class="directory-note">Team vehicle: {escape(row["team_name"])}</span>')
        if row["shared_vehicle"]:
            notes.append('<span class="directory-note">Shared vehicle</span>')
        if row["registration_conflict"]:
            notes.append('<span class="directory-conflict">Both Yes and No entries; Yes takes priority</span>')
        body.append(f'<tr><td><strong>{escape(row["plate"])}</strong></td>'
                    f'<td title="{escape(TERMINOLOGY_HELP[row["status"]])}">{escape(STATUS_LABELS[row["status"]])}{"".join(notes)}</td><td>{_people(row)}</td></tr>')
    if current.total:
        first = (current.page - 1) * PAGE_SIZE + 1
        summary = f'Showing {first:,}–{first + len(current.rows) - 1:,} of {current.total:,} matching vehicles.'
    else:
        summary = "No vehicles match these filters." if current.query or current.status else "The vehicle directory is empty."
    linked_help = " ".join(f"{label}: {TERMINOLOGY_HELP[key]}" for key, label in
                           (("name", "Name"), ("psf", "PSF #"), ("authorised", "Authorised")))
    table = (f'<div class="directory-table"><table><thead><tr><th>Vehicle Registration {term_tip("directory-plate-heading", "plate")}</th>'
             f'<th>Site registration {help_tip("directory-site-heading", "Site registration", SITE_REGISTRATION_HELP)}</th>'
             f'<th>Linked cardholders {help_tip("directory-people-heading", "Linked cardholders", linked_help)}</th></tr></thead>'
             f'<tbody>{"".join(body)}</tbody></table></div>') if body else ""
    links = []
    for number, label in ((current.page - 1, "Previous"), (current.page + 1, "Next")):
        if 1 <= number <= current.pages:
            links.append(f'<a href="{escape(directory_url(current.query, current.status, number))}" '
                         f'data-directory-page="{number}">{label}</a>')
        else:
            links.append('<span></span>')
    pagination = (f'<nav class="pagination" aria-label="Current directory pages">{links[0]}'
                  f'<span>Page {current.page:,} of {current.pages:,}</span>{links[1]}</nav>') if current.pages > 1 else ""
    return f'''<section id="current-vehicle-directory"><h3>Current vehicle directory</h3>
        <p class="muted">Imported vehicles and their current site status. Team assignments make vehicles Site Registered, even when imported Authorised is No. Team-only vehicles are managed in Team vehicles. The next successful Replace import removes imported records absent from its file; Team assignments are kept.</p>
        <form method="get" action="/admin" data-directory-search>
            <input type="hidden" name="section" value="registered-vehicles"><input type="hidden" name="view" value="current">
            {search}{filtering}<button type="submit">Search directory</button>
            <a href="{escape(directory_url())}" data-directory-clear>Clear filters</a></form>
        <p data-directory-message role="status" aria-live="polite" hidden></p>
        <div data-directory-results data-query="{escape(current.query)}" data-status="{escape(current.status)}" data-page="{current.page}">
            <p>{current.counts['total']:,} vehicles · {current.counts['registered']:,} Site Registered · {current.counts['offboarded']:,} Offboarded User</p>
            <p>{summary}</p>{table}{pagination}</div></section>'''


CSS = """
#current-vehicle-directory [hidden] { display:none !important; }
#current-vehicle-directory form { align-items:flex-end; }
#current-vehicle-directory .field:first-of-type { flex:1 1 260px; }
#current-vehicle-directory .directory-table { overflow-x:auto; }
#current-vehicle-directory table { width:100%; border-collapse:collapse; }
#current-vehicle-directory th, #current-vehicle-directory td { padding:10px 12px; text-align:left; vertical-align:top; border-bottom:1px solid #d3dce5; }
#current-vehicle-directory th { background:#eef3f8; }
#current-vehicle-directory td:first-child { overflow-wrap:anywhere; }
#current-vehicle-directory .directory-note, #current-vehicle-directory .directory-conflict { display:block; margin-top:5px; font-size:13px; }
#current-vehicle-directory .directory-conflict { color:#92400e; }
#current-vehicle-directory .directory-people { list-style:none; margin:0; padding:0; }
#current-vehicle-directory .directory-people li { display:flex; flex-wrap:wrap; gap:3px 15px; overflow-wrap:anywhere; }
#current-vehicle-directory .directory-people li + li { margin-top:8px; padding-top:8px; border-top:1px solid #e7edf3; }
#current-vehicle-directory .directory-people strong { font-size:12px; color:#4b5d70; }
#current-vehicle-directory .pagination { display:flex; justify-content:space-between; gap:12px; margin-top:14px; }
#current-vehicle-directory [data-directory-results][aria-busy="true"] { opacity:.6; }
#current-vehicle-directory [data-directory-message].directory-error { color:#a11b1b; }
#current-vehicle-directory [data-directory-message].directory-searching::before { content:""; display:inline-block; width:12px; height:12px; margin-right:8px; border:2px solid #b5c4d2; border-top-color:#194b79; border-radius:50%; animation:directory-spin .8s linear infinite; }
@keyframes directory-spin { to { transform:rotate(360deg); } }
@media (prefers-reduced-motion:reduce) { #current-vehicle-directory [data-directory-message].directory-searching::before { animation:none; } }
@media (max-width:600px) { #current-vehicle-directory th, #current-vehicle-directory td { padding:8px; } #current-vehicle-directory form > .field { flex-basis:100%; } }
"""


JS = r"""
(() => {
    const region = document.querySelector('#current-vehicle-directory');
    if (!region) return;
    const form = region.querySelector('[data-directory-search]');
    const query = form.elements.directory_q;
    const status = form.elements.directory_status;
    const message = region.querySelector('[data-directory-message]');
    let timer, controller, sequence = 0;

    function cancel() {
        clearTimeout(timer);
        sequence += 1;
        if (controller) controller.abort();
    }

    async function search(page = 1) {
        cancel();
        const request = sequence;
        controller = new AbortController();
        const selectedQuery = query.value;
        const selectedStatus = status.value;
        const args = new URLSearchParams({q: selectedQuery, status: selectedStatus, page: String(page)});
        const results = region.querySelector('[data-directory-results]');
        results.setAttribute('aria-busy', 'true');
        message.hidden = false;
        message.className = 'directory-searching';
        message.textContent = 'Searching current directory…';
        try {
            const response = await fetch(`/admin/registered-directory?${args}`, {
                signal: controller.signal, credentials: 'same-origin', cache: 'no-store',
                headers: {'Accept': 'text/html'},
            });
            if (!response.ok) throw new Error(response.status === 403 ? 'Sign in as administrator again, then reload this page.' : 'The directory search failed. Try again.');
            const documentResult = new DOMParser().parseFromString(await response.text(), 'text/html');
            const replacement = documentResult.querySelector('#current-vehicle-directory [data-directory-results]');
            if (!replacement) throw new Error('Reload the Admin page and sign in again before searching.');
            if (request !== sequence) return;
            results.replaceWith(document.importNode(replacement, true));
            message.hidden = true;
            message.className = '';
            const location = new URL(window.location.href);
            location.searchParams.set('section', 'registered-vehicles');
            location.searchParams.set('view', 'current');
            const actualPage = replacement.dataset.page;
            for (const [key, value] of [['directory_q', selectedQuery], ['directory_status', selectedStatus], ['directory_page', actualPage === '1' ? '' : actualPage]]) {
                if (value) location.searchParams.set(key, value); else location.searchParams.delete(key);
            }
            window.history.replaceState(null, '', location.pathname + location.search + location.hash);
        } catch (error) {
            if (request !== sequence || error.name === 'AbortError') return;
            message.hidden = false;
            message.className = 'directory-error';
            message.textContent = error.message || 'The directory search failed. Try again.';
        } finally {
            if (request === sequence) region.querySelector('[data-directory-results]').removeAttribute('aria-busy');
        }
    }

    query.addEventListener('input', () => { cancel(); timer = setTimeout(() => search(1), 200); });
    status.addEventListener('change', () => search(1));
    form.addEventListener('submit', event => { event.preventDefault(); search(1); });
    region.addEventListener('click', event => {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        const clear = event.target.closest('[data-directory-clear]');
        const link = event.target.closest('[data-directory-page]');
        if (clear) { event.preventDefault(); query.value = ''; status.value = ''; search(1); }
        else if (link) { event.preventDefault(); search(Number(link.dataset.directoryPage)); }
    });
})();
"""
