"""Bounded Admin activity browsing and CSV exports; never changes decisions."""

from __future__ import annotations

import csv
import io
import json
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from html import escape
from typing import Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit

from .display_time import format_timestamp, resolve_zone
from .time_ranges import OPTIONS, TimeWindow, resolve_window

PAGE_SIZE = 25
RECENT_LIMIT = 100
EXPORT_LIMIT = 10_000
KINDS = frozenset({"admin", "accounts", "deliveries"})

# Site-status results are written only by the nonmatching-trigger branch of
# Store.claim_alarm. A matched Log-only rule becomes "logged"; live delivery
# becomes "dispatching", then its delivery outcome. Routine source/rule
# suppression is not a delivery fault. All other held results remain visible.
ROUTINE_HELD_DETAILS = (
    "Commissioning Tester is disabled.",
    "Tester is not included in this alarm rule.",
    "Alarm rule or source camera is disabled or changed.",
    "Alarm rule changed.",
    "Alarm rule source changed.",
    "Source camera removed.",
)
NONMATCH_RESULTS = ("registered", "unregistered", "offboarded", "blacklisted", "ignored", "pending")
DELIVERY_VISIBLE_SQL = (
    "((a.result NOT IN (" + ",".join("?" for _ in NONMATCH_RESULTS) + ") "
    "AND NOT (a.result='held' AND a.detail IN (" + ",".join("?" for _ in ROUTINE_HELD_DETAILS) + "))) "
    "OR trim(a.deliveries) NOT IN ('','{}','null'))"
)


class ActivityExportLimit(ValueError):
    """The requested CSV must be narrowed before it can be exported."""


@dataclass(frozen=True)
class ActivityPage:
    kind: str
    rows: list[dict]
    total: int
    page: int
    window: TimeWindow | None = None
    size: int = PAGE_SIZE

    @property
    def pages(self) -> int:
        return max(1, (self.total + self.size - 1) // self.size)


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise ValueError("Choose admin, account or delivery activity.")
    return kind


def resolve_activity_window(query: Mapping, zone, *, now_ms: int | None = None) -> TimeWindow:
    """Resolve the same relative/custom semantics as Historic Search."""
    anchor = query.get("activity_as_of", "")
    try:
        as_of = int(anchor) if anchor else None
    except (TypeError, ValueError):
        raise ValueError("Apply the activity search again; its time snapshot is invalid.") from None
    now = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    window = resolve_window(
        query.get("activity_range", "all"), query.get("activity_start", ""), query.get("activity_end", ""),
        query.get("activity_duration", "24"), query.get("activity_unit", "hours"), as_of,
        now, zone,
    )
    if window.period == "all":
        # Freeze even the default latest-100 list while paging. A busy sender
        # must not move rows between pages just because new decisions arrive.
        anchor = now if as_of is None else as_of
        if not 0 <= anchor < 253402300799999 or anchor > now + 60_000:
            raise ValueError("Apply the activity search again; its time snapshot is invalid.")
        return TimeWindow("all", "All available activity", None, anchor + 1, anchor)
    return window


def activity_page_number(query: Mapping) -> int:
    raw = query.get("activity_page", "1")
    try:
        number = int(raw)
    except (TypeError, ValueError):
        raise ValueError("Choose a valid activity page.") from None
    if str(number) != str(raw) or not 1 <= number <= 1_000_000:
        raise ValueError("Choose a valid activity page.")
    return number


def _query(kind: str, window: TimeWindow | None) -> tuple[str, list]:
    _kind(kind)
    if kind == "admin":
        columns, source, stamp, order = "id,at_ms,activity", "admin_audit", "at_ms", "at_ms DESC,id DESC"
    elif kind == "accounts":
        columns = "id,at_ms,account_name,action,outcome,client_ip"
        source, stamp, order = "account_activity", "at_ms", "at_ms DESC,id DESC"
    else:
        columns = "a.passage_id,p.camera,a.camera AS rule_camera,a.plate,a.result,a.result_ms,a.detail,a.deliveries"
        source = "alarm_runs a JOIN passages p ON p.id=a.passage_id"
        stamp, order = "a.result_ms", "a.result_ms DESC,a.rowid DESC"
    conditions, params = [], []
    if kind == "deliveries":
        conditions.extend(("a.result_ms IS NOT NULL", DELIVERY_VISIBLE_SQL))
        params.extend((*NONMATCH_RESULTS, *ROUTINE_HELD_DETAILS))
    if window is not None:
        if window.lower is not None:
            conditions.append(f"{stamp}>=?")
            params.append(window.lower)
        if window.upper is not None:
            conditions.append(f"{stamp}<?")
            params.append(window.upper)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    return f"SELECT {columns} FROM {source}{where} ORDER BY {order}", params


def activity_page(store, kind: str, page: int = 1, window: TimeWindow | None = None) -> ActivityPage:
    if type(page) is not int or page < 1:
        raise ValueError("Choose a valid activity page.")
    query, params = _query(kind, window)
    # Filter before LIMIT, including nonmatches: an active Tester cannot push
    # the latest qualifying delivery off the page with routine decisions.
    with closing(store.connect()) as db:
        rows = [dict(row) for row in db.execute(query + " LIMIT ?", (*params, RECENT_LIMIT))]
    number = min(page, max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE))
    offset = (number - 1) * PAGE_SIZE
    return ActivityPage(kind, rows[offset:offset + PAGE_SIZE], len(rows), number, window)


def delivery_is_visible(item: Mapping) -> bool:
    """Presentation fallback for legacy callers; SQL applies this before LIMIT."""
    deliveries = str(item["deliveries"] or "").strip()
    if deliveries not in {"", "{}", "null"}:
        return True
    result = item["result"]
    return result not in NONMATCH_RESULTS and not (
        result == "held" and item["detail"] in ROUTINE_HELD_DETAILS
    )


def delivery_details(value) -> dict:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return {key: item for key, item in parsed.items() if key in {"vapix", "smtp"} and isinstance(item, dict)} if isinstance(parsed, dict) else {}


def _cell(value) -> str:
    text = "" if value is None else str(value)
    if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + text
    return text


def _csv_time(value, zone) -> str:
    """Retain seconds and the UTC offset for cross-system event correlation."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    try:
        return datetime.fromtimestamp(value / 1000, resolve_zone(zone)).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError, KeyError):
        return "—"


def activity_csv(store, kind: str, window: TimeWindow | None, zone) -> bytes:
    query, params = _query(kind, window)
    with closing(store.connect()) as db:
        rows = [dict(row) for row in db.execute(query + " LIMIT ?", (*params, EXPORT_LIMIT + 1))]
    if len(rows) > EXPORT_LIMIT:
        raise ActivityExportLimit(f"Activity exports are limited to {EXPORT_LIMIT:,} events. Choose a shorter time period and export again.")
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    headers = {
        "admin": ("Time", "Activity", "Event ID"),
        "accounts": ("Time", "Username", "Action", "Outcome", "Client IP", "Event ID"),
        "deliveries": ("Time", "Camera", "Rule camera", "Vehicle Registration", "Result", "Details", "VAPIX result", "VAPIX details", "Email result", "Email details", "Log scope", "Passage ID"),
    }
    writer.writerow(headers[kind])
    for row in rows:
        if kind == "admin":
            values = (_csv_time(row["at_ms"], zone), row["activity"], row["id"])
        elif kind == "accounts":
            values = (_csv_time(row["at_ms"], zone), row["account_name"], row["action"], row["outcome"], row["client_ip"], row["id"])
        else:
            deliveries = delivery_details(row["deliveries"])
            vapix, smtp = deliveries.get("vapix", {}), deliveries.get("smtp", {})
            values = (_csv_time(row["result_ms"], zone), row["camera"], row["rule_camera"], row["plate"], row["result"], row["detail"],
                      vapix.get("result", ""), vapix.get("detail", ""), smtp.get("result", ""), smtp.get("detail", ""),
                      "Live delivery log; archived activity excluded", row["passage_id"])
        writer.writerow([_cell(value) for value in values])
    return stream.getvalue().encode("utf-8-sig")


_FILTER_KEYS = ("activity_range", "activity_duration", "activity_unit", "activity_start", "activity_end", "activity_as_of")


def _parameters(page: ActivityPage, base_url: str, query: Mapping | None) -> dict:
    params = dict(parse_qsl(urlsplit(base_url).query))
    if query:
        params.update((key, str(query[key])) for key in _FILTER_KEYS if query.get(key) not in (None, ""))
    if page.window is not None:
        params["activity_range"] = page.window.period
        if page.window.anchor is not None:
            params["activity_as_of"] = str(page.window.anchor)
    return params


def activity_controls(page: ActivityPage, base_url: str, *, query: Mapping | None = None) -> str:
    params = _parameters(page, base_url, query)
    period = params.get("activity_range", "all")
    # Relative amounts stay visible and only apply to Last…; no JavaScript is
    # needed to submit a valid form or use the controls on an offline server.
    options = "".join(f'<option value="{key}"{" selected" if period == key else ""}>{escape("All available activity" if key == "all" else label)}</option>'
                      for key, label in OPTIONS if key != "custom")
    units = "".join(f'<option value="{unit}"{" selected" if params.get("activity_unit", "hours") == unit else ""}>{unit}</option>'
                    for unit in ("minutes", "hours", "days"))
    fixed = dict(parse_qsl(urlsplit(base_url).query))
    hidden = "".join(f'<input type="hidden" name="{escape(key)}" value="{escape(value)}">' for key, value in fixed.items())
    download = "/admin/activity/export?" + urlencode({"kind": page.kind, **{key: value for key, value in params.items() if key in _FILTER_KEYS}})
    scope = ('<p class="muted">Delivery activity uses the live log. Archived delivery logs are not included.</p>'
             if page.kind == "deliveries" else "")
    return f'''<form class="activity-search form-grid" method="get" action="{escape(urlsplit(base_url).path)}">{hidden}
        <fieldset><legend>Activity search</legend><label>Period <select name="activity_range">{options}</select></label>
        <label>Last <input type="number" name="activity_duration" min="1" max="3650" value="{escape(params.get('activity_duration', '24'))}" title="Amount used when Last… is selected."></label>
        <label>Unit <select name="activity_unit">{units}</select></label>
        <button type="submit">Search activity</button> <a href="{escape(base_url)}">Clear</a>
        <a href="{escape(download)}">Export activity CSV</a>
        <p class="muted">Browse the latest 100 matching events. CSV includes available matching activity in the selected period, up to 10,000.</p>{scope}
        </fieldset></form>'''


def activity_pagination(page: ActivityPage, base_url: str, *, query: Mapping | None = None) -> str:
    if not page.total:
        return '<p class="muted">No matching activity.</p>'
    start, end = (page.page - 1) * page.size + 1, min(page.page * page.size, page.total)
    label = page.window.label if page.window is not None and page.window.period != "all" else "All available activity"
    params, links = _parameters(page, base_url, query), []
    for number in range(1, page.pages + 1):
        if number == page.page:
            links.append(f'<strong aria-current="page">{number}</strong>')
        else:
            url = urlsplit(base_url).path + "?" + urlencode({**params, "activity_page": number})
            links.append(f'<a href="{escape(url)}" aria-label="Activity page {number}">{number}</a>')
    return f'<nav class="activity-pagination" aria-label="Activity pages"><span>Showing {start}–{end} of {page.total} · {escape(label)}</span> {" ".join(links)}</nav>'


def admin_activity_list(rows: list[dict], zone) -> str:
    if not rows:
        return '<p class="muted">No admin activity yet.</p>'
    entries = "".join(f'<li>{escape(str(row["activity"]))}<time>{format_timestamp(row["at_ms"], zone)}</time></li>' for row in rows)
    return f'<ul class="activity-list">{entries}</ul>'


CSS = """
.activity-search { margin:12px 0; }
.activity-search fieldset { display:flex; flex-wrap:wrap; align-items:end; gap:10px 14px; border:1px solid #d3dce5; border-radius:6px; padding:12px; min-width:0; width:100%; }
.activity-search legend { font-weight:600; padding:0 6px; }
.activity-search label { display:flex; flex-direction:column; gap:4px; min-width:100px; }
.activity-search input[type=number] { max-width:100px; }
.activity-search p { flex-basis:100%; margin:0; }
.activity-pagination { display:flex; align-items:center; flex-wrap:wrap; gap:10px; margin:12px 0; }
.activity-pagination span { margin-right:auto; }
.activity-pagination a,.activity-pagination strong { padding:5px 9px; }
"""
