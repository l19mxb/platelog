"""Format report identity from the report's existing directory/Team snapshot."""


def team_report_identity(row: dict) -> tuple[str, str]:
    """Use a Team name and blank PSF without replacing imported person fields.

    Store report readers supply ``team_name`` from their SQLite read snapshot.
    This formatter performs no lookups, so later Team edits cannot change a
    workbook part or a later row of the same scheduled report.
    """
    team_name = row.get("team_name")
    if team_name:
        return "Team vehicle: " + team_name, ""
    return row.get("cardholder_name") or "", row.get("psf_number") or ""
