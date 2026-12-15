"""Time zone choices for the Admin display and daily schedule setting."""

from functools import lru_cache
from html import escape
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from .display_time import resolve_zone


TIMEZONE_HELP = (
    "Choose a region and city, such as Australia/Sydney. This sets displayed times and daily schedules, "
    "including daylight saving. It does not set the server or camera clock."
)

COMMON_TIMEZONES = (
    "UTC",
    "Australia/Sydney", "Australia/Brisbane", "Australia/Adelaide", "Australia/Darwin",
    "Australia/Perth", "Australia/Hobart", "Pacific/Auckland",
    "Europe/London", "America/New_York", "America/Los_Angeles", "Asia/Singapore", "Asia/Tokyo",
)


@lru_cache(maxsize=1)
def _zone_names() -> tuple[str, ...]:
    # The offline runtime includes tzdata. No network or host clock lookup is needed.
    return tuple(sorted(available_timezones()))


def _valid_iana_zone(name: str) -> bool:
    if not isinstance(name, str) or not name or len(name) > 128 or name != name.strip():
        return False
    try:
        ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError, OSError):
        return False
    return True


def _placeholder(selected: str) -> str:
    # A command-line runtime can use a fixed offset, but saved Admin settings
    # require an IANA zone. Show that current display without offering an
    # unsupported value for submission or silently selecting another zone.
    if isinstance(selected, str) and re.fullmatch(r"UTC[+-]\d{2}:\d{2}", selected):
        try:
            resolve_zone(selected)
        except ValueError:
            pass
        else:
            return f"Current runtime offset: {selected} — choose a time zone"
    return "Choose a time zone"


def timezone_select(selected: str) -> str:
    """Render a required IANA selector while preserving a valid saved key.

    Saved aliases such as US/Eastern remain selectable even if the runtime's
    available-zone catalogue omits them. Unsupported runtime offsets need an
    explicit regional choice before the existing Admin form can be saved.
    """
    names = set(_zone_names())
    valid_current = _valid_iana_zone(selected)
    if valid_current:
        names.add(selected)
    selected_key = selected if valid_current else None

    def option(name: str) -> str:
        current = " selected" if name == selected_key else ""
        return f'<option value="{escape(name)}"{current}>{escape(name.replace("_", " "))}</option>'

    choices = []
    if not valid_current:
        choices.append(f'<option value="" selected disabled>{escape(_placeholder(selected))}</option>')
    common = [name for name in COMMON_TIMEZONES if name in names]
    if common:
        choices.append('<optgroup label="Common time zones">' + "".join(map(option, common)) + '</optgroup>')
    remaining = sorted(names.difference(common))
    groups: dict[str, list[str]] = {}
    for name in remaining:
        region = name.split("/", 1)[0] if "/" in name else "Other time zones"
        groups.setdefault(region, []).append(name)
    for region, group in groups.items():
        choices.append(f'<optgroup label="{escape(region)}">' + "".join(map(option, group)) + '</optgroup>')
    return '<select name="timezone" required>' + "".join(choices) + '</select>'
