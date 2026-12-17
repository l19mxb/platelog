"""Manual Team vehicles, independent of CSV imports."""

from html import escape
from urllib.parse import urlencode

from .admin_ui import field, help_tip

ADMIN_URL = "/admin?section=team-vehicles"


def team_url(identity: str = "", *, removing: bool = False, page: int = 1) -> str:
    args = {"section": "team-vehicles"}
    if identity:
        args["team"] = identity
    if removing:
        args["team_remove"] = "true"
    if page > 1:
        args["team_page"] = str(page)
    return "/admin?" + urlencode(args)


def panel(csrf: str, teams: list[dict], *, selected: dict | None = None,
          draft: dict | None = None, removing: bool = False, page: int = 1) -> str:
    token = escape(csrf)
    pages = max(1, (len(teams) + 24) // 25)
    page = min(max(1, page), pages)
    rows = []
    for team in teams[(page - 1) * 25:page * 25]:
        plates = team["preview_plates"]
        sample = ", ".join(escape(plate) for plate in plates) or "No registrations"
        remaining = team["plate_count"] - len(plates)
        if remaining:
            sample += f" (+{remaining:,} more)"
        rows.append(f'''<tr><th scope="row"><a href="{escape(team_url(team['id']))}#team-editor">{escape(team['name'])}</a></th>
            <td>{team['plate_count']:,}</td><td class="team-registrations">{sample}</td>
            <td><a href="{escape(team_url(team['id']))}#team-editor" aria-label="Edit {escape(team['name'])}">Edit</a>
            <a href="{escape(team_url(team['id'], removing=True))}#team-editor" aria-label="Remove {escape(team['name'])}">Remove</a></td></tr>''')
    listing = (f'''<div class="scroll"><table aria-label="Team vehicles"><thead><tr><th>Team Name</th>
        <th>Vehicles</th><th>Vehicle Registrations</th><th>Actions</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>'''
        if rows else '<p class="muted">No teams have been added. Add a team and its registrations below.</p>')
    links = []
    for number, label in ((page - 1, "Previous"), (page + 1, "Next")):
        links.append(f'<a href="{escape(team_url(page=number))}">{label}</a>' if 1 <= number <= pages else '<span></span>')
    pagination = f'<nav class="team-pagination" aria-label="Team pages">{links[0]}<span>Page {page} of {pages}</span>{links[1]}</nav>' if pages > 1 else ""
    values = draft if draft is not None else selected or {}
    identity, revision = str(values.get("id", "")), str(values.get("revision", ""))
    hidden = (f'<input type="hidden" name="csrf" value="{token}">'
              f'<input type="hidden" name="id" value="{escape(identity)}">'
              f'<input type="hidden" name="revision" value="{escape(revision)}">')
    if removing and selected:
        editor = f'''<section id="team-editor" class="danger-zone"><h3>Remove {escape(selected['name'])}?</h3>
            <p>This removes the team name and its registration assignments. Current site registration will follow the imported authorisation records. Imported cardholders and vehicle history are kept.</p>
            <form method="post" action="/admin/team-vehicles">{hidden}
            <label class="enable"><input type="checkbox" name="confirm" value="yes" required>Confirm removal of this team</label>
            <button class="danger" name="action" value="delete" type="submit">Remove team</button><a href="{ADMIN_URL}">Cancel</a></form></section>'''
    else:
        name = field("team-name", "Team Name",
            f'<input name="name" value="{escape(str(values.get("name", "")))}" maxlength="100" required autocomplete="off">',
            "The Name column and reports show Team vehicle: followed by this name, with a blank PSF. Assigned vehicles are Site Registered even when imported Authorised is No. Blacklisting still takes priority. The team label does not identify the driver.")
        plate_value = values.get("plates", "")
        if isinstance(plate_value, list):
            plate_value = "\n".join(plate_value)
        plates = field("team-plates", "Vehicle Registrations",
            f'<textarea name="plates" rows="7" maxlength="200000" required spellcheck="false" autocomplete="off">{escape(str(plate_value))}</textarea>',
            "Enter one registration per line, or separate registrations with commas. Spaces are removed and matching ignores case. A registration can belong to only one team. To remove a vehicle, delete it from this box and save changes. Keep at least one registration, or remove the whole team.", wide=True)
        editor = f'''<section id="team-editor"><h3>{'Edit team' if identity else 'Add team'}</h3>
            <form class="form-grid" method="post" action="/admin/team-vehicles">{hidden}{name}{plates}
            <div class="form-actions"><button type="submit" name="action" value="save">{'Save changes' if identity else 'Add team'}</button>
            <a href="{ADMIN_URL}">Cancel</a></div></form></section>'''
    policy = help_tip("team-import-policy", "Team vehicles and CSV imports",
        "Teams are managed manually and remain saved after every CSV import, including Replace entire list. Assigned vehicles are Site Registered even if the CSV says Authorised = No. Blacklisting still takes priority. Imported cardholders and PSF numbers remain visible in vehicle details. The Name column and reports show the team with a blank PSF. Previous status-at-read records are kept.")
    return f'''<section id="team-vehicles"><h3>Teams and their vehicles {policy}</h3>
        <p>Team names override the operator Name display. CSV imports do not add, remove or change teams.</p>
        <p class="form-note">Assigned vehicles are Site Registered, including when the CSV says Authorised = No. Blacklisting still takes priority.</p>
        <p>{len(teams):,} {'team' if len(teams) == 1 else 'teams'}</p>{listing}{pagination}</section>{editor}'''


CSS = """
#team-vehicles table { width:100%; border-collapse:collapse; }
#team-vehicles th, #team-vehicles td { padding:10px 12px; text-align:left; vertical-align:top; border-bottom:1px solid #d3dce5; }
#team-vehicles th { background:#eef3f8; }
#team-vehicles td:last-child { white-space:nowrap; }
#team-vehicles td:last-child a + a { margin-left:12px; }
.team-registrations { overflow-wrap:anywhere; max-width:48ch; }
.team-pagination { display:flex; justify-content:space-between; gap:12px; margin-top:14px; }
#team-editor input[name="name"], #team-editor textarea { box-sizing:border-box; width:100%; }
#team-editor textarea { padding:10px; font:14px/1.5 ui-monospace,Consolas,monospace; border:1px solid #8da3b6; border-radius:4px; }
.team-vehicle { font-weight:600; }
"""
