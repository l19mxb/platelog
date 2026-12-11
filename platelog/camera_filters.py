"""Camera selections shared by Live, searches, exports and browser alerts."""

import json


NO_CAMERAS = "~none"
MAX_SELECTION_LENGTH = 8192
MAX_CAMERAS = 128

# The column expression is internal SQL. Camera identifiers are always bound
# values, including legacy single-camera URLs and an explicitly empty selection.
CAMERA_MATCH_SQL = "(? OR p.camera IN (SELECT value FROM json_each(?)))"


def camera_ids(value: str) -> tuple[str, ...] | None:
    """Return None for All cameras, or the explicitly selected camera IDs.

    An unknown or removed camera remains selected; it must never silently widen
    the view to All cameras. Camera IDs configured in Admin cannot contain commas.
    """
    if not isinstance(value, str) or len(value) > MAX_SELECTION_LENGTH:
        raise ValueError("Choose a valid camera selection.")
    selected = value.strip()
    if not selected:
        return None
    if selected == NO_CAMERAS:
        return ()
    result = tuple(dict.fromkeys(part.strip() for part in selected.split(",") if part.strip()))
    if len(result) > MAX_CAMERAS or any(len(item) > 128 or item == NO_CAMERAS for item in result):
        raise ValueError("Choose a valid camera selection.")
    return result


def camera_match_args(value: str) -> tuple[bool, str]:
    """Arguments for CAMERA_MATCH_SQL; keep selection out of SQL source text."""
    selected = camera_ids(value)
    return selected is None, json.dumps(selected or (), separators=(",", ":"))
