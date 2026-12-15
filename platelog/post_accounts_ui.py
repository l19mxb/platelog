"""Admin presentation for shared operator accounts; no credential processing."""

from datetime import datetime, timezone
from html import escape
from urllib.parse import urlencode

from .admin_ui import field, help_tip
from .credentials import MIN_PASSWORD_LENGTH
from .display_time import format_datetime


ADMIN_URL = "/admin?section=post-accounts"
ACTION_LABELS = {
    "login": "Sign in", "sign_in": "Sign in", "logout": "Sign out", "sign_out": "Sign out",
    "search": "Search", "export": "Excel export", "login_failed": "Sign-in attempt",
}
OUTCOME_LABELS = {
    "success": "Success", "failed": "Failed", "denied": "Denied", "blocked": "Blocked",
    "accepted": "Accepted", "completed": "Completed", "cancelled": "Cancelled",
}


def _username(account: dict) -> str:
    return str(account.get("username", account.get("name", "")))


def _enabled(value) -> bool:
    return value in (True, 1, "yes", "true", "1")


def _hidden(csrf: str, account: dict | None = None) -> str:
    fields = f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
    if account:
        fields += (f'<input type="hidden" name="id" value="{escape(str(account["id"]))}">'
                   f'<input type="hidden" name="revision" value="{escape(str(account["revision"]))}">')
    return fields


def _password_fields(prefix: str) -> str:
    password = field(prefix + "-password", "Password",
        f'<input type="password" name="password" minlength="{MIN_PASSWORD_LENGTH}" maxlength="1024" autocomplete="new-password" required>',
        f"Use at least {MIN_PASSWORD_LENGTH} characters. This password is shared by the team using this user account.")
    confirmation = field(prefix + "-confirmation", "Confirm password",
        f'<input type="password" name="confirmation" minlength="{MIN_PASSWORD_LENGTH}" maxlength="1024" autocomplete="new-password" required>',
        "Enter the same password again. Passwords are never displayed after saving.")
    return password + confirmation


def _activity_rows(activity: list[dict], zone) -> str:
    rows = []
    for event in activity[:100]:
        try:
            stamp = datetime.fromtimestamp(int(event["at_ms"]) / 1000, zone)
            at = f'<time datetime="{escape(stamp.isoformat(timespec="seconds"))}">{format_datetime(stamp)}</time>'
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            at = escape(str(event.get("time", "—")))
        username = event.get("account_name", event.get("username", "Unknown account"))
        action = str(event.get("action", ""))
        outcome = str(event.get("outcome", ""))
        address = str(event.get("client_ip", event.get("ip", ""))) or "—"
        rows.append(f'''<tr><td>{at}</td><td>{escape(str(username))}</td>
            <td>{escape(ACTION_LABELS.get(action, action.replace("_", " ").capitalize()))}</td>
            <td>{escape(OUTCOME_LABELS.get(outcome, outcome.capitalize()))}</td><td><code>{escape(address)}</code></td></tr>''')
    return "".join(rows)


def panel(csrf: str, accounts: list[dict], activity: list[dict], *, selected: dict | None = None,
          draft: dict | None = None, zone=timezone.utc, activity_controls: str = "", activity_pagination: str = "") -> str:
    """Render operator-only management forms; never echo supplied credential fields."""
    rows = []
    for account in accounts:
        name = escape(_username(account))
        link = ADMIN_URL + "&" + urlencode({"account": account["id"]}) + "#post-account-editor"
        enabled = _enabled(account.get("enabled", False))
        rows.append(f'''<tr><th scope="row">{name}</th><td><span class="post-account-status{' disabled' if not enabled else ''}">{'Enabled' if enabled else 'Disabled'}</span></td>
            <td><a href="{escape(link)}" aria-label="Manage {name}">Manage</a></td></tr>''')
    listing = (f'''<div class="scroll post-account-table"><table aria-label="User accounts">
        <thead><tr><th scope="col">Username</th><th scope="col">Status</th><th scope="col">Actions</th></tr></thead>
        <tbody>{''.join(rows)}</tbody></table></div>''' if rows else
        '<p class="muted">No user accounts yet. Add an account below.</p>')
    enabled_count = sum(_enabled(account.get("enabled", False)) for account in accounts)
    introduction = (f'<section><p>User accounts have the Operator role. Teams can share a named account such as Main Gate or Reception. They can use Live, Search and exports; administrator access remains separate.</p>'
                    f'<p class="muted">{len(accounts):,} accounts · {enabled_count:,} enabled</p>{listing}</section>')
    values = {**(selected or {}), **(draft or {})}
    if selected:
        name = escape(_username(selected))
        is_enabled = _enabled(selected.get("enabled", False))
        access_label = "Disable account" if is_enabled else "Enable account"
        access_value = "no" if is_enabled else "yes"
        access_confirmation = ('<label class="enable"><input type="checkbox" name="confirm" value="yes" required>'
                               'Confirm disabling this account and signing out its sessions</label>' if is_enabled else '')
        access_help = help_tip("post-account-enabled", "Account access",
            "Disabling prevents sign-in and ends this account's active sessions. Enabling allows sign-in with its current password.")
        revoke_help = help_tip("post-account-revoke", "Sign out all sessions",
            "Ends every browser session using this user account. The password stays the same, so the team can sign in again.")
        editor = f'''<section id="post-account-editor" class="camera-editor"><div class="post-account-editor-heading"><h3>Manage {name}</h3>
            <a href="{ADMIN_URL}#post-account-editor">Add another account</a></div>
            <p class="muted">Operator account · {'Enabled' if is_enabled else 'Disabled'}</p>
            <h4>Reset password</h4><p class="form-note">A new password signs out this account's active sessions.</p>
            <form class="form-grid" method="post" action="/admin/post-accounts">{_hidden(csrf, selected)}
            {_password_fields('post-account-reset')}<div class="form-actions"><button type="submit" name="action" value="password">Reset password</button></div></form>
            <div class="post-account-access"><h4>Account access {access_help}</h4>
            <form method="post" action="/admin/post-accounts">{_hidden(csrf, selected)}
            <input type="hidden" name="enabled" value="{access_value}">{access_confirmation}
            <button class="secondary" type="submit" name="action" value="enabled">{access_label}</button></form>
            <h4>Active sessions {revoke_help}</h4>
            <form method="post" action="/admin/post-accounts">{_hidden(csrf, selected)}
            <label class="enable"><input type="checkbox" name="confirm" value="yes" required>Confirm signing out all sessions for {name}</label>
            <button class="secondary" type="submit" name="action" value="revoke">Sign out all sessions</button></form></div>
            <p><a href="{ADMIN_URL}">Back to user accounts</a></p></section>'''
    else:
        username = field("post-account-name", "Username",
            f'<input name="name" value="{escape(str(values.get("name", values.get("username", ""))))}" maxlength="64" placeholder="e.g. Main Gate" autocomplete="off" spellcheck="false" required>',
            "Use a username or team name, such as Main Gate or Reception. Spaces are allowed and sign-in is not case-sensitive.", wide=True)
        enabled = _enabled(values.get("enabled", True))
        enabled_help = help_tip("post-account-create-enabled", "Enabled",
            "Leave enabled so the team can sign in immediately. A disabled account cannot sign in.")
        editor = f'''<section id="post-account-editor" class="camera-editor"><h3>Add user account</h3>
            <form class="form-grid" method="post" action="/admin/post-accounts">{_hidden(csrf)}
            {username}{_password_fields('post-account-create')}
            <div class="enable field-wide"><label class="enable"><input type="checkbox" name="enabled" value="yes"{' checked' if enabled else ''}>Enabled</label>{enabled_help}</div>
            <div class="form-actions"><button type="submit" name="action" value="create">Create account</button></div></form></section>'''
    audit_help = help_tip("post-account-activity", "Account activity",
        "Records the named user account used, the time, client IP address and outcome. A shared account does not identify the individual operator's Windows account.")
    audit_rows = _activity_rows(activity, zone)
    count_note = '' if activity_pagination else f'<p class="muted">Latest {min(len(activity), 100):,} entries</p>'
    audit = (f'''<section><h3>Recent account activity {audit_help}</h3>{activity_controls}{count_note}
        <div class="scroll post-account-activity"><table aria-label="Recent account activity"><thead><tr>
        <th scope="col">Time</th><th scope="col">Username</th><th scope="col">Action</th><th scope="col">Outcome</th><th scope="col">Client IP</th></tr></thead>
        <tbody>{audit_rows}</tbody></table></div>{activity_pagination}</section>''' if audit_rows else
        f'<section><h3>Recent account activity {audit_help}</h3>{activity_controls}<p class="muted">No account activity recorded yet.</p>{activity_pagination}</section>')
    return introduction + editor + audit


CSS = """
.post-account-table table { width:100%; }
.post-account-table :is(th,td) { padding:11px 12px; }
.post-account-table th[scope="row"] { overflow-wrap:anywhere; }
.post-account-table td:last-child { width:1%; white-space:nowrap; }
.post-account-status { color:#194b79; font-weight:600; }
.post-account-status.disabled { color:#4b5d70; font-weight:400; }
.post-account-editor-heading { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
.post-account-editor-heading h3 { margin:0; }
.post-account-access { border-top:1px solid #d3dce5; margin-top:24px; padding-top:4px; }
.post-account-access form { gap:12px; }
.post-account-access form label.enable { flex:1 1 100%; }
.post-account-activity table { min-width:650px; }
.post-account-activity :is(th,td) { font-size:14px; }
.post-account-activity code { white-space:nowrap; }
@media(max-width:600px) { .post-account-table :is(th,td) { padding:10px 8px; } }
"""
