"""Manual blacklist validation and Admin presentation; no device actions."""

import re
import unicodedata
from html import escape
from urllib.parse import urlencode

from .admin_ui import field, help_tip, term_tip, TERMINOLOGY_HELP
from .axis import plate_key

MAX_ENTRIES = 1000
MAX_REASON = 240
ADMIN_URL = "/admin?section=blacklisted-vehicles"


class BlacklistChanged(ValueError):
    """A stale administrator form must not overwrite a newer entry."""


def validate_entry(plate: str, reason: str) -> tuple[str, str, str]:
    plate = "".join(unicodedata.normalize("NFKC", plate).split()).upper()
    if not re.fullmatch(r"[A-Z0-9]{1,32}", plate):
        raise ValueError("Enter one vehicle registration using 1–32 letters and numbers. Spaces are removed.")
    reason = reason.strip().replace("\r\n", "\n").replace("\r", "\n")
    if len(reason) > MAX_REASON or any(ord(char) < 32 and char not in "\n\t" for char in reason):
        raise ValueError(f"Use up to {MAX_REASON} characters for the reason and operator instructions.")
    return plate, plate_key(plate), reason


def admin_panel(csrf: str, entries: list[dict], *, selected: dict | None = None,
                draft: dict | None = None, removing: bool = False) -> str:
    token = escape(csrf)
    rows = []
    for entry in entries:
        identity, revision = escape(entry["id"]), escape(entry["revision"])
        plate = escape(entry["plate"])
        edit = ADMIN_URL + "&" + urlencode({"blacklist_entry": entry["id"]})
        action = "disable" if entry["enabled"] else "enable"
        state = "Active" if entry["enabled"] else "Disabled"
        rows.append(f'''<tr><th scope="row">{plate}</th>
            <td class="blacklist-reason">{escape(entry['reason']) or '—'}</td><td>{state}</td>
            <td><div class="blacklist-actions"><a href="{escape(edit)}#blacklist-editor" aria-label="Edit {plate}">Edit</a>
            <form method="post" action="/admin/blacklist"><input type="hidden" name="csrf" value="{token}">
            <input type="hidden" name="id" value="{identity}"><input type="hidden" name="revision" value="{revision}">
            <button class="secondary" type="submit" name="action" value="{action}" aria-label="{action.title()} {plate}">{action.title()}</button></form>
            <a href="{escape(edit)}&amp;blacklist_remove=true#blacklist-editor" aria-label="Remove {plate}">Remove</a></div></td></tr>''')
    listing = (f'''<div class="scroll blacklist-table"><table aria-label="Blacklisted vehicles">
        <thead><tr><th scope="col">Vehicle Registration {term_tip('blacklist-registration-heading', 'plate')}</th><th scope="col">Reason / operator instructions</th>
        <th scope="col">Status</th><th scope="col">Actions</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>'''
        if rows else '<p class="muted">No blacklisted vehicles. Choose Add vehicle to create an entry.</p>')
    values = draft if draft is not None else selected or {}
    identity = str(values.get("id", ""))
    revision = str(values.get("revision", ""))
    if removing and selected:
        editor = f'''<section id="blacklist-editor" class="danger-zone"><h3>Remove {escape(selected['plate'])}?</h3>
            <p>This removes its blacklist flag and reason. Its vehicle passages and site registration are retained.</p>
            <form method="post" action="/admin/blacklist"><input type="hidden" name="csrf" value="{token}">
            <input type="hidden" name="id" value="{escape(selected['id'])}">
            <input type="hidden" name="revision" value="{escape(selected['revision'])}">
            <label class="enable"><input type="checkbox" name="confirm" value="yes" required>Confirm removal of this blacklist entry</label>
            <button class="danger" type="submit" name="action" value="remove">Remove vehicle</button>
            <a href="{ADMIN_URL}">Cancel</a></form></section>'''
    else:
        registration = field("blacklist-plate", "Vehicle Registration",
            f'<input name="plate" value="{escape(str(values.get("plate", "")))}" maxlength="64" placeholder="e.g. ABC123" autocomplete="off" spellcheck="false" required>',
            TERMINOLOGY_HELP["plate"] + " Enter one full registration here. Matching uses the same normalisation as camera reads.")
        reason = field("blacklist-reason", "Reason / operator instructions",
            f'<textarea name="reason" rows="3" maxlength="{MAX_REASON}">{escape(str(values.get("reason", "")))}</textarea>',
            "Visible to everyone who can view vehicle details in Plate log. Explain the reason and what the operator should do. Avoid unnecessary personal information.", wide=True)
        enabled = values.get("enabled", True) in {True, "yes"}
        tip = help_tip("blacklist-enabled", "Enabled", TERMINOLOGY_HELP["blacklisted"] + " Registration CSV imports do not change this list.")
        heading = "Edit vehicle" if identity else "Add vehicle"
        editor = f'''<section id="blacklist-editor" class="camera-editor"><h3>{heading}</h3>
            <form class="form-grid" method="post" action="/admin/blacklist"><input type="hidden" name="csrf" value="{token}">
            <input type="hidden" name="id" value="{escape(identity)}"><input type="hidden" name="revision" value="{escape(revision)}">
            {registration}{reason}<div class="enable field-wide"><label class="enable"><input type="checkbox" name="enabled" value="yes"{' checked' if enabled else ''}>Enabled</label>{tip}</div>
            <div class="form-actions"><button type="submit" name="action" value="save">{'Save changes' if identity else 'Add vehicle'}</button>
            <a href="{ADMIN_URL}">Cancel</a></div></form></section>'''
    return (f'<section><p>{len(entries):,} of {MAX_ENTRIES:,} entries · CSV imports do not change this list.</p>'
            f'{listing}</section>{editor}')


CSS = """
.registration .blacklist-badge, .blacklist-badge { display:inline-block; color:#8b211b; background:#ffe5e1;
    border:1px solid #b64239; border-radius:4px; padding:2px 6px; font-size:.75rem; font-weight:650; }
tr[data-blacklisted="true"] { background:#fff0ed; }
tr[data-blacklisted="true"] > :first-child { box-shadow:inset 3px 0 #a32c2c; }
.blacklist-alert { margin:20px 0; padding:16px 20px; border-left:4px solid #a32c2c; background:#fff0ed; }
.blacklist-alert h2 { color:#8b211b; font-size:1.15rem; margin-bottom:8px; }
.blacklist-reason { white-space:pre-wrap; overflow-wrap:anywhere; }
.blacklist-table table { min-width:600px; }
.blacklist-table th { white-space:nowrap; }
.blacklist-table .blacklist-reason { max-width:50ch; }
.blacklist-actions { display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
.admin-content .blacklist-actions form { display:inline-flex; margin:0; gap:0; }
.admin-content .blacklist-actions button { padding:5px 9px; }
"""
