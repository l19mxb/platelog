"""Exact-registration ignore validation and Admin presentation."""

import re
import unicodedata
from html import escape
from urllib.parse import urlencode

from .admin_ui import field, help_tip
from .axis import plate_key

MAX_ENTRIES = 1000
MAX_REASON = 240
ADMIN_URL = "/admin?section=ignored-vehicles"


class IgnoredChanged(ValueError):
    """A stale administrator form must not overwrite a newer entry."""


def validate_entry(plate: str, reason: str) -> tuple[str, str, str]:
    plate = "".join(unicodedata.normalize("NFKC", plate).split()).upper()
    if not re.fullmatch(r"[A-Z0-9]{1,32}", plate):
        raise ValueError("Enter one vehicle registration using 1–32 letters and numbers. Spaces are removed.")
    reason = reason.strip().replace("\r\n", "\n").replace("\r", "\n")
    if len(reason) > MAX_REASON or any(ord(char) < 32 and char not in "\n\t" for char in reason):
        raise ValueError(f"Use up to {MAX_REASON} characters for the reason.")
    return plate, plate_key(plate), reason


def admin_panel(csrf: str, entries: list[dict], *, selected: dict | None = None,
                draft: dict | None = None, removing: bool = False) -> str:
    token = escape(csrf)
    rows = []
    for entry in entries:
        identity, revision = escape(entry["id"]), escape(entry["revision"])
        plate = escape(entry["plate"])
        edit = ADMIN_URL + "&" + urlencode({"ignored_entry": entry["id"]})
        action = "disable" if entry["enabled"] else "enable"
        state = "Enabled" if entry["enabled"] else "Disabled"
        rows.append(f'''<tr><th scope="row">{plate}</th>
            <td class="ignored-reason">{escape(entry['reason']) or '—'}</td><td>{state}</td>
            <td><div class="ignored-actions"><a href="{escape(edit)}#ignored-editor" aria-label="Edit {plate}">Edit</a>
            <form method="post" action="/admin/ignored"><input type="hidden" name="csrf" value="{token}">
            <input type="hidden" name="id" value="{identity}"><input type="hidden" name="revision" value="{revision}">
            <button class="secondary" type="submit" name="action" value="{action}" aria-label="{action.title()} {plate}">{action.title()}</button></form>
            <a href="{escape(edit)}&amp;ignored_remove=true#ignored-editor" aria-label="Remove {plate}">Remove</a></div></td></tr>''')
    listing = (f'''<div class="scroll ignored-table"><table aria-label="Ignored vehicles">
        <thead><tr><th scope="col">Vehicle Registration</th><th scope="col">Reason</th>
        <th scope="col">Status</th><th scope="col">Actions</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>'''
        if rows else '<p class="muted">No ignored vehicles. Choose Add vehicle to create an entry.</p>')
    values = draft if draft is not None else selected or {}
    identity = str(values.get("id", ""))
    revision = str(values.get("revision", ""))
    if removing and selected:
        editor = f'''<section id="ignored-editor" class="danger-zone"><h3>Remove {escape(selected['plate'])}?</h3>
            <p>This removes its ignore entry and reason. Its retained vehicle passages, site registration and blacklist entry are unchanged.
            Future reads follow the normal display and alert settings. Earlier alerts are not replayed.</p>
            <form method="post" action="/admin/ignored"><input type="hidden" name="csrf" value="{token}">
            <input type="hidden" name="id" value="{escape(selected['id'])}">
            <input type="hidden" name="revision" value="{escape(selected['revision'])}">
            <label class="enable"><input type="checkbox" name="confirm" value="yes" required>Confirm removal of this ignore entry</label>
            <button class="danger" type="submit" name="action" value="remove">Remove vehicle</button>
            <a href="{ADMIN_URL}">Cancel</a></form></section>'''
    else:
        registration = field("ignored-plate", "Vehicle Registration",
            f'<input name="plate" value="{escape(str(values.get("plate", "")))}" maxlength="64" placeholder="e.g. ABC123" autocomplete="off" spellcheck="false" required>',
            "Enter one full registration. Spaces are removed and letters converted to uppercase. Matches the complete normalised registration across all cameras; partial matches are not used.")
        reason = field("ignored-reason", "Reason",
            f'<textarea name="reason" rows="3" maxlength="{MAX_REASON}">{escape(str(values.get("reason", "")))}</textarea>',
            "Explain why this vehicle is ignored so another administrator can review the entry. Avoid unnecessary personal information.", wide=True)
        enabled = values.get("enabled", True) in {True, "yes"}
        tip = help_tip("ignored-enabled", "Enabled", "Enabled entries hide matching passages from the viewer and suppress ordinary audible alerts, VAPIX actions and email actions. Data is retained under the normal retention settings. An enabled blacklist entry takes priority over Ignore.")
        heading = "Edit vehicle" if identity else "Add vehicle"
        editor = f'''<section id="ignored-editor" class="camera-editor"><h3>{heading}</h3>
            <form class="form-grid" method="post" action="/admin/ignored"><input type="hidden" name="csrf" value="{token}">
            <input type="hidden" name="id" value="{escape(identity)}"><input type="hidden" name="revision" value="{escape(revision)}">
            {registration}{reason}<div class="enable field-wide"><label class="enable"><input type="checkbox" name="enabled" value="yes"{' checked' if enabled else ''}>Enabled</label>{tip}</div>
            <div class="form-actions"><button type="submit" name="action" value="save">{'Save changes' if identity else 'Add vehicle'}</button>
            <a href="{ADMIN_URL}">Cancel</a></div></form></section>'''
    return (f'<section><p>{len(entries):,} of {MAX_ENTRIES:,} entries · Applies to all cameras. CSV imports do not change this list.</p>'
            '<p>Ignored passages are retained and always included in manual Excel exports, with Ignore and reason columns. Scheduled CSV reports have a separate Admin setting. '
            'An enabled blacklist entry overrides Ignore. Changing this list does not replay earlier alerts.</p>'
            f'{listing}</section>{editor}')


CSS = """
.ignored-reason { white-space:pre-wrap; overflow-wrap:anywhere; }
.ignored-table table { min-width:600px; }
.ignored-table th { white-space:nowrap; }
.ignored-table .ignored-reason { max-width:50ch; }
.ignored-actions { display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
.admin-content .ignored-actions form { display:inline-flex; margin:0; gap:0; }
.admin-content .ignored-actions button { padding:5px 9px; }
"""
