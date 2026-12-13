"""Human-readable dates for the UI; stored and exported timestamps stay unchanged."""

import re
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo


MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


def format_date(value: datetime) -> str:
    """Render the caller's date without relying on the server's OS locale."""
    return f"{value.day} {MONTHS[value.month - 1]} {value.year}"


def format_time(value: datetime) -> str:
    """Render a 24-hour clock to the minute, without changing its time zone."""
    return f"{value.hour:02d}:{value.minute:02d}"


def format_datetime(value: datetime) -> str:
    return f"{format_date(value)} {format_time(value)}"


def resolve_zone(zone: tzinfo | str) -> tzinfo:
    if not isinstance(zone, str):
        return zone
    fixed = re.fullmatch(r"UTC([+-])(\d{2}):(\d{2})", zone)
    if fixed:
        hours, minutes = int(fixed[2]), int(fixed[3])
        if hours > 23 or minutes > 59:
            raise ValueError("Invalid fixed display offset")
        return timezone(timedelta(minutes=(hours * 60 + minutes) * (1 if fixed[1] == "+" else -1)))
    return ZoneInfo(zone)


def format_timestamp(value: int | float | str | datetime | None, zone: tzinfo | str = timezone.utc,
                     *, fallback: str = "—") -> str:
    """Display epoch milliseconds or an aware ISO timestamp in the site zone.

    An ISO timestamp without an offset is not interpreted in the host's local
    time zone. Invalid or missing stored values render the supplied fallback.
    """
    try:
        zone = resolve_zone(zone)
        if isinstance(value, bool) or value is None:
            return fallback
        if isinstance(value, (int, float)):
            local = datetime.fromtimestamp(value / 1000, zone)
        else:
            local = datetime.fromisoformat(value) if isinstance(value, str) else value
            if not isinstance(local, datetime) or local.tzinfo is None or local.utcoffset() is None:
                return fallback
            local = local.astimezone(zone)
        return format_datetime(local)
    except (TypeError, ValueError, OverflowError, OSError, KeyError):
        return fallback


DISPLAY_TIME_JS = r"""
function formatPlateLogDateTime(value, zone) {
    if (value === null || value === undefined || value === '' || typeof value === 'boolean' ||
        typeof zone !== 'string' || !zone) return '—';
    const date = new Date(value);
    if (!Number.isFinite(date.getTime())) return '—';
    try {
        const parts = new Intl.DateTimeFormat('en-GB', {
            timeZone: zone, day: 'numeric', month: 'long', year: 'numeric',
            hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
        }).formatToParts(date);
        const part = type => parts.find(item => item.type === type)?.value ?? '';
        return `${part('day')} ${part('month')} ${part('year')} ${part('hour')}:${part('minute')}`;
    } catch {
        return '—';
    }
}
"""
