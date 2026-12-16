"""Administrator review of skipped and duplicate registrations in retained imports."""

import csv
from datetime import datetime
from html import escape
from io import StringIO
from urllib.parse import urlencode

from .daily_csv import csv_text
from .display_time import format_datetime
from .admin_ui import field, term_tip
from .store import IMPORT_HISTORY_LIMIT, Store


def review_url(run_id: str | None, page: int = 1, view: str = "skipped") -> str:
    params = {"run": run_id, "page": page} if run_id else {}
    if view == "duplicates":
        params["view"] = view
    return "/admin/import-review" + ("?" + urlencode(params) if params else "")


def review_tabs(run_id: str | None, view: str) -> str:
    links = "".join(f'<a href="{escape(review_url(run_id, view=key))}"'
                    f'{" aria-current=page" if view == key else ""}>{label}</a>'
                    for key, label in (("skipped", "Skipped entries"), ("duplicates", "Duplicate registrations")))
    return f'<nav class="subtabs" aria-label="Import review views">{links}</nav>'


def review_content(store: Store, run_id: str | None, number: int, zone, view: str = "skipped") -> str:
    if view == "duplicates":
        return duplicate_review_content(store, run_id, number, zone)
    history = store.registration_import_history()
    intro = ('<div class="import-review"><p>Fix the source file and import it again. This view lists invalid or empty registrations from both Yes and No rows. '
             'Valid No rows are imported as Offboarded User. Older import runs retain the details available at that time.</p>')
    if not history:
        return review_tabs(None, "skipped") + intro + ('<p>No import history yet. Detailed records are saved for imports run after this update.</p></div>')
    run_id = run_id or history[0]["id"]
    intro = review_tabs(run_id, "skipped") + intro
    run, rows, number, pages = store.registration_import_page(run_id, number)

    def when(value):
        return format_datetime(datetime.fromtimestamp(value / 1000, zone))

    options = []
    for item in history:
        filename = item["source"].replace("\\", "/").rsplit("/", 1)[-1]
        count = item["summary"]["import_report"].get("skipped_entries", 0)
        label = f'{when(item["at_ms"])} · {filename[:80]} · {count:,} skipped'
        if item["error"]:
            label += " · Failed"
        options.append(f'<option value="{item["id"]}" {"selected" if item["id"] == run_id else ""}>{escape(label)}</option>')
    run_field = field("review-run", "Import run", f'<select name="run">{"".join(options)}</select>',
                      "Includes manual uploads and scheduled refreshes. The latest 30 import runs retain every skipped entry.", wide=True)
    selection = ('<form class="form-grid" method="get" action="/admin/import-review">'
                 f'{run_field}<div class="form-actions"><button type="submit">View import</button></div></form>')
    report = run["summary"]["import_report"]
    skipped = report.get("skipped_entries", 0)
    source_rows = report.get("skipped_rows", 0)
    kind = "Scheduled refresh" if run["kind"] == "scheduled" else "Manual upload"
    status = "Failed. The registered list was kept." if run["error"] else "Applied"
    details = (f'<section><h3>Import details</h3><dl><dt>Source</dt><dd>{escape(run["source"])}</dd>'
               f'<dt>Time</dt><dd>{when(run["at_ms"])} · {escape(str(zone))}</dd><dt>Type</dt><dd>{kind}</dd>'
               f'<dt>Result</dt><dd>{status}</dd></dl>'
               f'<p>{skipped:,} skipped entries across {source_rows:,} source rows.</p>')
    if run["error"]:
        details += f'<p class="notice">{escape(run["error"])}</p>'
    if not rows:
        details += '<p>No individual skipped entries were recorded for this import.</p>'
    else:
        details += (f'<p><a class="camera-add" href="/admin/import-review/{run_id}/skipped.csv">'
                    'Download skipped rows CSV</a></p>')
        body = []
        for row in rows:
            def text(value):
                return escape(value) if value.strip() else '<span class="muted">(blank)</span>'

            vehicle_ending = "…" if row["vehicle_shortened"] else ""
            entry_ending = "…" if row["entry_shortened"] else ""
            body.append(f'<tr><td>{row["source_row"]}</td><td>{row["entry_number"]}</td>'
                        f'<td class="review-value">{text(row["vehicle"])}{vehicle_ending}</td>'
                        f'<td class="review-value">{text(row["entry"])}{entry_ending}</td>'
                        f'<td>{escape(row["reason"])}</td></tr>')
        details += ('<div class="review-table"><table><thead><tr><th>Source row</th><th>Entry</th>'
                    '<th>Original Vehicle value</th><th>Skipped entry</th><th>Reason</th></tr></thead>'
                    f'<tbody>{"".join(body)}</tbody></table></div>')
        if any(row["vehicle_shortened"] or row["entry_shortened"] for row in rows):
            details += '<p>Long values are shortened to 240 characters here. The CSV contains the full values.</p>'
        previous = (f'<a href="{escape(review_url(run_id, number - 1))}">Previous</a>' if number > 1 else "")
        following = (f'<a href="{escape(review_url(run_id, number + 1))}">Next</a>' if number < pages else "")
        details += f'<nav class="pagination" aria-label="Skipped entries pages">{previous}<span>Page {number} of {pages}</span>{following}</nav>'
    return (intro + selection + details + '</section>'
            f'<p class="muted">The latest {IMPORT_HISTORY_LIMIT} import runs are retained. All skipped entries in those runs are available.</p></div>')


def duplicate_review_content(store: Store, run_id: str | None, number: int, zone) -> str:
    history = store.registration_import_history()
    run_id = run_id or (history[0]["id"] if history else None)
    intro = (review_tabs(run_id, "duplicates") + '<div class="import-review duplicate-review"><p>Shared vehicles are valid. '
             'This view shows every occurrence of a repeated registration in the selected file, including its first row. '
             'Review the linked names and correct the source records when needed. Vehicle status continues to use Yes and No.</p>')
    if not history:
        return intro + '<p>No import history yet. Import a CSV or XLSX to review duplicate registrations.</p></div>'
    run, rows, number, pages, count, groups = store.registration_duplicate_page(run_id, number)

    def when(value):
        return format_datetime(datetime.fromtimestamp(value / 1000, zone))

    options = []
    for item in history:
        filename = item["source"].replace("\\", "/").rsplit("/", 1)[-1]
        repeated = item["summary"]["import_report"].get("duplicates", 0)
        label = f'{when(item["at_ms"])} · {filename[:80]} · {repeated:,} repeated entries'
        if item["error"]:
            label += " · Failed"
        options.append(f'<option value="{item["id"]}" {"selected" if item["id"] == run_id else ""}>{escape(label)}</option>')
    run_field = field("review-run", "Import run", f'<select name="run">{"".join(options)}</select>',
                      "Manual uploads and scheduled refreshes. Duplicate details are retained for the latest 30 runs.", wide=True)
    selection = ('<form class="form-grid" method="get" action="/admin/import-review">'
                 f'<input type="hidden" name="view" value="duplicates">{run_field}'
                 '<div class="form-actions"><button type="submit">View import</button></div></form>')
    kind = "Scheduled refresh" if run["kind"] == "scheduled" else "Manual upload"
    status = "Failed. The vehicle directory was kept." if run["error"] else "Applied"
    details = (f'<section><h3>Import details</h3><dl><dt>Source</dt><dd>{escape(run["source"])}</dd>'
               f'<dt>Time</dt><dd>{when(run["at_ms"])} · {escape(str(zone))}</dd><dt>Type</dt><dd>{kind}</dd>'
               f'<dt>Result</dt><dd>{status}</dd></dl>')
    if run["error"]:
        details += f'<p class="notice">{escape(run["error"])}</p>'
    if not run["summary"]["import_report"].get("duplicate_details_available"):
        details += '<p>Duplicate row details were not recorded for this import. Run a new import to capture the registrations and names.</p>'
    elif not rows:
        details += '<p>No duplicate registrations were found in this import.</p>'
    else:
        first = (number - 1) * 50 + 1
        details += f'<p>{groups:,} duplicated registrations · showing {first:,}–{first + len(rows) - 1:,} of {count:,} source entries.</p>'
        body = []
        for row in rows:
            name = escape(row["name"]) or '<span class="muted">Not provided</span>'
            psf = escape(row["psf"]) or "—"
            authorised = "Yes" if row["authorised"] == 1 else "No" if row["authorised"] == 0 else "Not provided"
            body.append(f'<tr><td><strong>{escape(row["plate"])}</strong></td><td class="review-value">{name}</td>'
                        f'<td class="review-value">{psf}</td><td>{authorised}</td><td>{row["source_row"]}</td><td>{row["entry_number"]}</td></tr>')
        details += (f'<div class="review-table"><table><thead><tr><th>Vehicle Registration {term_tip("duplicate-plate-heading", "plate")}</th>'
                    f'<th>Name {term_tip("duplicate-name-heading", "name")}</th>'
                    f'<th>PSF # {term_tip("duplicate-psf-heading", "psf", "PSF #")}</th>'
                    f'<th>Cardholder Authorised {term_tip("duplicate-authorised-heading", "authorised", "Cardholder Authorised")}</th>'
                    '<th>Source row</th><th>Entry</th></tr></thead>'
                    f'<tbody>{"".join(body)}</tbody></table></div>')
        previous = (f'<a href="{escape(review_url(run_id, number - 1, "duplicates"))}">Previous</a>' if number > 1 else "")
        following = (f'<a href="{escape(review_url(run_id, number + 1, "duplicates"))}">Next</a>' if number < pages else "")
        details += f'<nav class="pagination" aria-label="Duplicate registrations pages">{previous}<span>Page {number} of {pages}</span>{following}</nav>'
        details += '<p class="muted">Identical repeated rows are listed here, but do not create additional cardholders. Plate log shows Shared vehicle for multiple linked Name/PSF records; vehicle details keep the full list.</p>'
    return intro + selection + details + f'</section><p class="muted">Duplicate and skipped details share the latest {IMPORT_HISTORY_LIMIT} retained import runs.</p></div>'


def skipped_csv(store: Store, run_id: str) -> bytes:
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("Source row", "Original Vehicle value", "Skipped entries", "Reasons"))
    for row in store.registration_skipped_rows(run_id):
        writer.writerow((row["source_row"], csv_text(row["vehicle"]), csv_text(row["entries"]), csv_text(row["reasons"])))
    return output.getvalue().encode("utf-8-sig")
