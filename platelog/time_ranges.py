"""Server-clock relative windows and an accessible custom time selector."""
import re
import time as system_time
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from html import escape

from fastapi import HTTPException

OPTIONS = (('all', 'All retained data'), ('15m', 'Last 15 minutes'), ('1h', 'Last hour'),
           ('6h', 'Last 6 hours'), ('24h', 'Last 24 hours'), ('7d', 'Last 7 days'),
           ('30d', 'Last 30 days'), ('today', 'Today'), ('yesterday', 'Yesterday'),
           ('relative', 'Last… (choose amount)'), ('custom', 'Custom dates'))
PRESETS = {'15m': 900_000, '1h': 3_600_000, '6h': 21_600_000, '24h': 86_400_000,
           '7d': 7 * 86_400_000, '30d': 30 * 86_400_000}
UNITS = {'minutes': 60_000, 'hours': 3_600_000, 'days': 86_400_000}


@dataclass(frozen=True)
class TimeWindow:
    period: str
    label: str
    lower: int | None
    upper: int | None
    anchor: int | None = None


def time_bound(text, zone, *, end=False):
    if not text:
        return None
    try:
        if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d', text):
            raise ValueError
        local = datetime.fromisoformat(text)
        utc_times = {local.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc) for fold in (0, 1)}
        valid = [value for value in utc_times if value.astimezone(zone).replace(tzinfo=None) == local]
        selected = max(valid) if end else min(valid)
        return int(selected.timestamp() * 1000) + (60_000 if end else 0)
    except (ValueError, OverflowError):
        raise HTTPException(400, f"Enter a valid {'To' if end else 'From'} date and time in {zone}.") from None


def resolve_window(period, start, end, duration, unit, as_of, now_ms, zone):
    period = period or ('custom' if start or end else 'all')
    if period not in dict(OPTIONS):
        raise HTTPException(400, 'Choose a valid Timed search period.')
    if period == 'custom':
        lower, upper = time_bound(start, zone), time_bound(end, zone, end=True)
        if lower is not None and upper is not None and (start > end or lower >= upper):
            raise HTTPException(400, 'To must be the same minute as From or later.')
        return TimeWindow(period, 'Custom dates', lower, upper)
    if start or end:
        raise HTTPException(400, 'Choose Custom dates to use From and To.')
    if period == 'all':
        return TimeWindow(period, 'All retained data', None, None)
    anchor = now_ms if as_of is None else as_of
    if not 0 <= anchor < 253402300799999 or anchor > now_ms + 60_000:
        raise HTTPException(400, 'The time-range snapshot is invalid. Apply the search again.')
    if period == 'relative':
        if unit not in UNITS or not re.fullmatch(r'[0-9]{1,4}', duration) or not 1 <= int(duration) <= 3650:
            raise HTTPException(400, 'Enter a relative amount from 1 to 3650 and choose minutes, hours or days.')
        span = int(duration) * UNITS[unit]
        label = f'Last {int(duration)} {unit if int(duration) != 1 else unit[:-1]}'
    elif period in PRESETS:
        span, label = PRESETS[period], dict(OPTIONS)[period]
    else:
        local = datetime.fromtimestamp(anchor / 1000, zone)
        midnight = datetime.combine(local.date(), time.min, tzinfo=zone)
        lower = midnight if period == 'today' else midnight - timedelta(days=1)
        return TimeWindow(period, dict(OPTIONS)[period], int(lower.timestamp() * 1000),
                          anchor + 1 if period == 'today' else int(midnight.timestamp() * 1000), anchor)
    return TimeWindow(period, label, max(0, anchor - span), anchor + 1, anchor)


def form_controls(filters, *, now_ms=None):
    reference = filters.as_of if filters.as_of is not None else (
        system_time.time_ns() // 1_000_000 if now_ms is None else now_ms)
    midnight = datetime.fromtimestamp(reference / 1000, filters.zone).strftime('%Y-%m-%dT00:00')
    ordered = (('relative', dict(OPTIONS)['relative']), *(item for item in OPTIONS if item[0] != 'relative'))
    options = ''.join(f'<option value="{key}"{" selected" if filters.period == key else ""}>{label}</option>'
                      for key, label in ordered)
    units = ''.join(f'<option value="{key}"{" selected" if filters.unit == key else ""}>{key}</option>' for key in UNITS)
    custom, relative = filters.period == 'custom', filters.period == 'relative'
    fixed = filters.period in {'all', 'custom'}
    # A submitted blank Custom bound is intentional and stays open-ended. Hidden
    # fields can suggest midnight without changing the currently applied filter.
    start = filters.start if custom else filters.start or midnight
    end = filters.end if custom else filters.end or midnight
    return f'''<fieldset id="timed-search" class="time-filter" data-default-midnight="{midnight}">
        <legend>Timed search <span data-timed-search-selection>· {escape(filters.time_label)}</span></legend>
        <div class="time-filter-fields">
        <label for="time-range">Period<select id="time-range" name="range" aria-label="Timed search period" aria-describedby="time-range-help"
            title="Choose Last and an amount, or Custom dates for exact dates and times. Press Search to apply.">{options}</select></label>
        <div class="relative-fields" data-relative-fields {"" if relative else "hidden"}>
        <label for="relative-amount">Last<input id="relative-amount" name="duration" type="number" min="1" max="3650"
            value="{escape(filters.duration)}" title="Enter 1–3650 in the selected unit. A day is a rolling 24 hours." required {"" if relative else "disabled"}></label>
        <label for="relative-unit">Unit<select id="relative-unit" name="unit" {"" if relative else "disabled"}>{units}</select></label></div>
        <div class="custom-fields" data-custom-fields {"" if custom else "hidden"}>
        <label for="range-start">From<input id="range-start" type="datetime-local" name="start" data-default-midnight="{midnight}" title="Start of the selected minute in {escape(str(filters.zone))}. Clear this bound for an open-ended search." value="{escape(start)}" {"" if custom else "disabled"}></label>
        <label for="range-end">To<input id="range-end" type="datetime-local" name="end" data-default-midnight="{midnight}" title="Includes the full selected minute in {escape(str(filters.zone))}, not the whole day. Clear this bound for an open-ended search." value="{escape(end)}" {"" if custom else "disabled"}></label></div>
        <input type="hidden" name="as_of" value="{filters.as_of if filters.as_of is not None else ''}" {"disabled" if fixed else ""}>
        <button type="submit" name="apply" value="now">Search</button><a href="/search" data-clear-search>Reset search</a>
        <p class="time-help" id="time-range-help">Uses the PlateLog server clock and <strong>{escape(str(filters.zone))}</strong>.
        Press Search to apply or update the time window. Results stay fixed while you review them; the underlying records can still change.
        Custom includes the full To minute, not the whole day. Clear either Custom bound for an open-ended search.</p></div></fieldset>'''
