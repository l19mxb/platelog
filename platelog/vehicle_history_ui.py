"""Paginated history of a single canonical registration."""
from datetime import datetime
from .display_time import format_date, format_time, format_datetime
from html import escape
from urllib.parse import urlencode

from .admin_ui import help_tip
from .directory import STATUS_LABELS


def history_url(passage_id: str, history: dict, page: int = 1, *, all_history: bool | None = None,
                fragment: bool = True) -> str:
    params = {'history_page': page, 'history_anchor': history['anchor']}
    expanded = history['all_history'] if all_history is None else all_history
    if expanded:
        params['all_history'] = 'true'
    return '/passages/' + passage_id + '?' + urlencode(params) + ('#vehicle-history' if fragment else '')


def render_history(passage_id: str, history: dict, zone, camera_names: dict) -> str:
    def link(page: int, label: str, *, current: bool = False, accessible: str = '') -> str:
        attrs = ' aria-current="page"' if current else ''
        if accessible:
            attrs += f' aria-label="{escape(accessible)}"'
        return f'<a href="{escape(history_url(passage_id, history, page))}"{attrs}>{label}</a>'

    def pagination(position: str):
        if history['pages'] < 2:
            return ''
        page = history['page']
        first = ((page - 1) // 10) * 10 + 1
        pages = [link(page - 1, 'Previous')] if page > 1 else []
        pages += [link(number, str(number), current=number == page, accessible=f'History page {number}')
                  for number in range(first, min(first + 10, history['pages'] + 1))]
        if page < history['pages']:
            pages.append(link(page + 1, 'Next'))
        return f'<nav class="register-pages" aria-label="Vehicle history pages ({position})">{"".join(pages)}</nav>'

    all_mode = history['all_history']
    toggle_label = 'Show latest 100' if all_mode else 'View all history'
    toggle = f'<a href="{escape(history_url(passage_id, history, all_history=not all_mode))}">{toggle_label}</a>'
    scope = 'All retained passages' if all_mode else 'Latest 100 passages'
    total, available = history['total'], history['available']
    first = (history['page'] - 1) * 25 + 1 if total else 0
    last = min(history['page'] * 25, total)
    help_text = help_tip('vehicle-history', 'Vehicle history',
        'Matches the complete normalised registration using each passage’s latest plate read, across all cameras. '
        'Ignored reads are hidden; an enabled blacklist entry takes priority. Status at read is the recorded historical status, '
        'which later CSV imports do not rewrite. Newly arriving passages appear when you refresh the history.')
    notice = '<p class="notice" role="status">History changed after retention cleanup. Showing the first page of the current history.</p>' if history.get('anchor_reset') else ''
    outside = ('<p class="muted">The selected passage is older than the latest 100. Choose View all history to browse older visits.</p>'
               if not all_mode and not history.get('selected_in_history') and available > 100 else '')
    rows = []
    for row in history['rows']:
        url = escape(history_url(row['id'], history, history['page'], fragment=False))
        label = 'Image expired' if row.get('photo_expired') else 'No image'
        photo = f'<span class="vehicle-history-thumb no-photo muted">{label}</span>'
        if row['photo_id']:
            photo = (f'<a href="{url}" aria-label="Open passage captured {format_datetime(datetime.fromtimestamp(row["capture_ms"]/1000, zone))}">'
                     f'<img class="vehicle-history-thumb" src="/images/{row["photo_id"]}/thumbnail" alt="Vehicle image for {escape(row["plate"])}" loading="lazy" decoding="async"></a>')
        capture = datetime.fromtimestamp(row['capture_ms'] / 1000, zone)
        status = STATUS_LABELS.get(row.get('site_status_at_read'), 'Unknown')
        selected = bool(row.get('selected'))
        tag = '<span class="selected-pass">Selected pass</span>' if selected else f'<a href="{url}">Open passage</a>'
        rows.append(f'''<tr{' class="history-selected"' if selected else ''} data-history-id="{row['id']}">
            <td>{photo}</td><td><a href="{url}">{escape(row['plate'])}</a></td><td>{format_date(capture)}</td>
            <td><a href="{url}"><time datetime="{capture.isoformat(timespec='seconds')}" title="{escape(capture.strftime('%Z %z'))}">{format_time(capture)}</time></a></td>
            <td>{escape(camera_names.get(row['camera'], row['camera']))}</td><td>{escape(status)}</td><td>{tag}</td></tr>''')
    table = (f'''<div class="scroll vehicle-history-table"><table aria-label="Vehicle history for {escape(history['plate'])}">
        <thead><tr><th scope="col">Image</th><th scope="col">Vehicle Registration</th><th scope="col">Capture date</th><th scope="col">Capture time</th>
        <th scope="col">Camera</th><th scope="col">Site status at read</th><th scope="col">Passage</th></tr></thead>
        <tbody>{''.join(rows)}</tbody></table></div>''' if rows else '<p>No matching visible passages remain.</p>')
    return f'''<section id="vehicle-history"><div class="vehicle-history-heading"><h2>Vehicle history {help_text}</h2>{toggle}</div>
        <p class="muted">{scope} · Showing {first:,}–{last:,} of {total:,} · {available:,} retained matches · {escape(str(zone))}</p>
        {notice}{outside}{pagination('top')}{table}{pagination('bottom')}</section>'''


CSS = '''
.vehicle-history-heading { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
.vehicle-history-heading h2 { display:flex; align-items:center; gap:8px; }
.vehicle-history-table table { min-width:650px; }
.vehicle-history-thumb { width:108px; height:72px; display:flex; align-items:center; justify-content:center;
    object-fit:contain; background:#e3ebf4; border-radius:4px; font-size:.8rem; }
.history-selected { background:#edf4fa; }
.selected-pass { font-weight:650; color:#194b79; }
#vehicle-history { scroll-margin-top:16px; }
'''
