"""Browser view of the data written by the simulator."""

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import time
from collections import Counter
from contextlib import asynccontextmanager, closing, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from io import BytesIO
from pathlib import Path
from sqlite3 import Row
from tempfile import NamedTemporaryFile
from threading import Event, Lock
from typing import Annotated, Callable
from urllib.parse import parse_qs, urlencode, urlsplit
from xml.sax.saxutils import escape as xml_escape
from zipfile import ZIP_DEFLATED, ZipFile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import contextmanager_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from PIL import Image
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from .admin_ui import CSS as ADMIN_CSS, JS as ADMIN_JS, SECTIONS, UNREGISTERED_HISTORY_HELP, admin_shell, field, help_tip, term_tip, TERMINOLOGY_HELP, SITE_REGISTRATION_HELP
from .timezone_ui import TIMEZONE_HELP, timezone_select
from .alarm_admin import alarm_activity, alarm_table, smtp_form
from .alarms import SECRET_PREFIX, parse_rule, run_due_alarms
from .archives import (ArchiveUnavailable, archive_due, archive_schedule, archive_status,
                       check_archive_folder, save_archive_schedule)
from .backups import (backup_due, backup_schedule, backup_status, check_backup_folder,
                      recovery_available, request_backup, save_backup_schedule)
from .audible import JS as AUDIBLE_JS, REGISTER_CONTROL, settings_form as audible_settings_form
from .camera_filters import camera_ids
from .monitoring import CSS as MONITORING_CSS, JS as MONITORING_JS, controls as monitoring_controls, selection_label
from .blacklist import ADMIN_URL as BLACKLIST_URL, CSS as BLACKLIST_CSS, BlacklistChanged, admin_panel as blacklist_panel
from .ignored import ADMIN_URL as IGNORED_URL, CSS as IGNORED_CSS, IgnoredChanged, admin_panel as ignored_panel
from .credentials import (
    INITIAL_ADMIN_PREFIX,
    MIN_PASSWORD_LENGTH,
    initial_admin_verifier,
    password_matches,
    password_verifier,
)
from .daily_csv import check_report_folder, export_due_report, report_folder, report_schedule, report_warning, save_report_schedule
from .diagnostics import DOWNLOAD_LOCK, RANGES as DIAGNOSTIC_RANGES, build_support_bundle, record_event, route_category
from .email_alerts import DEFAULT_SMTP, SMTP_SECRET_PREFIX, parse_smtp_settings, test_smtp_connection
from .import_review import review_content, review_url, skipped_csv
from .http_limits import read_limited_body
from .receiver import CAMERA_ID_PATTERN, CAMERAS, ID_PATTERN
from .tester import TESTER_CAMERA, TESTER_NAME, build_tester_bundle, tester_uri
from .register_stats import render_stats
from .registered_refresh import refresh_due_registrations, refresh_schedule, refresh_status, save_refresh_schedule
from .recovery import RecoveryError, RecoveryProfile
from . import camera_health, operational_warnings, restore_inbox, update_admin
from .updates import application_identity
from .store import CameraChangedError, RegistrationChanged, Store
from .vapix_credentials import validate_vapix_password
from .time_ranges import form_controls as time_range_controls, resolve_window, time_bound
from .vehicle_import import IMPORT_BYTES, parse_plate_import
from .directory import STATUS_LABELS, REGISTRATION_FILTER_LABELS, REGISTRATION_FILTER_ERROR
from .report_identity import team_report_identity
from .display_time import DISPLAY_TIME_JS, format_time, format_datetime, format_timestamp, resolve_zone
from .export_media import export_thumbnail, prepare_photos, PhotoPreparationCancelled
from .export_bundle import build_export, ExportLimitError
from .vehicle_history_ui import CSS as VEHICLE_HISTORY_CSS, render_history
from . import post_accounts
from . import directory_admin
from . import team_vehicles, team_vehicles_ui
from .axis import plate_key
from .post_accounts_ui import CSS as POST_ACCOUNTS_CSS, panel as post_accounts_panel
from . import admin_activity, regstat

CSS = """
:root { font: 16px/1.5 system-ui, sans-serif; color: #172638; background: #f4f7fa; }
body { margin: 0; }
main { padding: 24px clamp(12px, 2vw, 32px) 40px; }
.recovery-hold { margin:12px; padding:12px 16px; border:2px solid #9a5d00; background:#fff5d6; color:#553400; }
.backup-file-reference { overflow-wrap:anywhere; word-break:break-word; white-space:normal; }
.directory-tabs { display:flex; flex-wrap:wrap; gap:6px; margin:16px 0; }
.directory-tabs a { padding:8px 12px; border:1px solid #b9cbd9; border-radius:6px; text-decoration:none; }
.directory-tabs a[aria-current="page"] { background:#194f78; color:#fff; border-color:#194f78; }
#vehicle-import textarea { box-sizing:border-box; width:100%; min-height:180px; padding:10px; border:1px solid #8da3b6; border-radius:4px; font:14px/1.5 ui-monospace,Consolas,monospace; }
#vehicle-import input[name="manual_plate"] { text-transform:uppercase; }
h1, h2, p { margin: 0; } h1 { font-size: 2.2rem; letter-spacing: -.045em; }
.platelog-brand { display:inline-flex; align-items:center; gap:10px; }
.brand-logo { width:44px; height:44px; object-fit:contain; flex:none; }
.admin-page .brand-logo { width:36px; height:36px; filter:brightness(0) invert(1); }
.signin-brand .brand-logo { width:56px; height:56px; }
.archive-explainer { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; list-style:none; padding:0; margin:18px 0; }
.archive-explainer li { padding:14px; background:#f4f7fa; border:1px solid #d3dce5; border-radius:8px; }
.archive-explainer strong, .archive-explainer span { display:block; }
.archive-explainer strong { margin-bottom:6px; color:#194b79; }
@media(max-width:800px) { .archive-explainer { grid-template-columns:1fr; } }
header { margin-bottom: 28px; } header p, .muted, caption { color: #4b5d70; }
.header-top { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px 24px; }
.register-clock { display: grid; gap: 2px; margin: 0; font-size: .875rem; }
.register-clock div { display: grid; grid-template-columns: 8.5em auto; gap: 8px; }
.register-clock dt { color: #4b5d70; }
.register-clock dd { margin: 0; font-variant-numeric: tabular-nums; }
.tabs { display: flex; gap: 18px; margin: 14px 0 0; border-bottom: 1px solid #d3dce5; }
.tabs a { padding: 6px 2px; text-decoration: none; }
.tabs a[aria-current] { border-bottom: 2px solid #194b79; font-weight: 650; }
.admin { max-width: 48rem; } .admin p { margin: 6px 0 12px; }
.admin form { margin-top: 12px; } .admin form label { gap: 4px; }
.admin .enable { display: flex; align-items: center; width: 100%; }
.admin input[type="number"] { width: 8rem; }
.admin dl { display: grid; grid-template-columns: max-content auto; gap: 4px 18px; }
.admin dd { margin: 0; } .admin ul { padding-inline-start: 1.4rem; }
.admin .notice { border-inline-start: 4px solid #194b79; padding-inline-start: 10px; }
.alarm-admin { max-width: 70rem; }
.alarm-admin .alarm-rule-form { display: block; }
.alarm-rule-form textarea { box-sizing: border-box; width: 100%; min-width: 20rem; padding: 6px 8px;
    border: 1px solid #8190a0; border-radius: 5px; font: inherit; resize: vertical; overflow-wrap: anywhere; }
.alarm-rule-form code { overflow-wrap: anywhere; }
.alarm-credentials { display: grid; gap: 4px; min-width: 13rem; }
.alarm-credentials input { box-sizing: border-box; width: 100%; }
.alarm-actions { display: flex; gap: 8px; align-items: center; white-space: nowrap; }
.sound-tests { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin: 8px 0; }
.register-audio { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 8px 12px; margin: 12px 0; }
.audio-channel { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px;
    background: white; border: 1px solid #b4c1ce; border-radius: 6px; }
.audio-channel > div { min-width: 0; }
.audio-channel strong { display: block; font-size: .875rem; }
.audio-channel [data-audio-kind-status] { display: block; font-size: .85rem; font-weight: 650; color: #4b5d70; }
.audio-channel button { flex-shrink: 0; min-width: 76px; }
.audio-channel[data-state="on"] { border-color: #37815a; background: #f3faf5; }
.audio-channel[data-state="on"] [data-audio-kind-status] { color: #17613a; }
.audio-channel[data-state="paused"] [data-audio-kind-status] { color: #805400; }
.audio-blacklist { grid-column:1/-1; }
.audio-blacklist[data-state="on"] { border-color:#b64239; background:#fff0ed; }
.audio-blacklist[data-state="on"] [data-audio-kind-status] { color:#8b211b; }
.audio-admin-only { color:#4b5d70; font-size:.8125rem; text-align:right; }
.audio-note, .audio-feedback { grid-column: 1/-1; margin: 0; font-size: .8125rem; color: #4b5d70; }
.audio-resume { grid-column: 1/-1; justify-self: start; }
.audio-resume[hidden] { display: none; }
@media (max-width: 600px) { .register-audio { grid-template-columns: minmax(0,1fr); } }
.camera-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.camera-heading h3, .camera-editor h4 { margin: 0; }
.camera-add { padding: 5px 10px; border-radius: 5px; background: #194b79; color: white; text-decoration: none; }
.camera-table { border: 1px solid #d3dce5; border-radius: 6px; }
.camera-table > table { min-width: 59rem; }
.camera-table th, .camera-table td { padding: 8px 10px; font-size: .875rem; }
.camera-table tbody th { font-weight: 650; }
.camera-table tbody tr:last-child > * { border-bottom: 0; }
.camera-table .camera-post-path { min-width: 12ch; }
.camera-table .camera-regstat { white-space: nowrap; }
.camera-table .camera-tester-actions { min-width: 10rem; white-space: normal; }
.camera-tester-actions > form { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.camera-tester-actions label { display: flex; align-items: start; gap: 4px; white-space: normal; }
.camera-table tr[data-selected] > * { background: #edf4fa; }
.camera-scroll-hint { display: none; }
@media (max-width: 74rem) { .camera-scroll-hint { display: block; font-size: .875rem; } }
.camera-editor { padding: 12px 14px; margin-top: 12px; background: #fff; border: 1px solid #d3dce5; border-radius: 6px; }
.camera-editor code { overflow-wrap: anywhere; }
.admin .camera-form { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr)); }
.camera-form input, .camera-form select { box-sizing: border-box; width: 100%; min-width: 0; }
.camera-form .camera-auth-fields { display: contents; }
.camera-form:has(select option:checked:not([value="basic"])) .camera-auth-fields { display: none; }
.camera-password { display: grid; gap: 4px; }
.camera-password label { font-weight: 600; }
.camera-password [aria-invalid="true"] { border-color: #912323; }
.camera-password-error { color: #912323; font-weight: 600; }
.camera-form .camera-actions { display: flex; align-items: center; gap: 12px; grid-column: 1 / -1; }
#csv-reports .destination { flex: 1 1 18rem; max-width: 100%; min-width: 0; }
#csv-reports code { overflow-wrap: anywhere; }
#csv-reports .folder-result { padding-inline-start: 8px; border-inline-start: 3px solid #194b79; overflow-wrap: anywhere; }
#registered-vehicles .import-file { min-width: 0; }
#registered-vehicles [hidden] { display: none; }
#registered-vehicles [data-import-message]:empty { display: none; }
#registered-vehicles [data-import-preview] { padding: 12px; margin-top: 12px; border: 1px solid #d3dce5; background: white; }
#registered-refresh .source-path { flex: 1 1 20rem; min-width: 0; }
.import-samples { display: flex; flex-wrap: wrap; gap: 10px 28px; }
.import-samples ul { margin-block: 4px; max-height: 10rem; overflow-y: auto; }
.import-review { max-width: 70rem; }
.import-review .review-table { overflow-x: auto; }
.import-review table { min-width: 48rem; table-layout: fixed; }
.import-review :is(th, td) { white-space: normal; overflow-wrap: anywhere; }
.import-review th:nth-child(1) { width: 5rem; }
.import-review th:nth-child(2) { width: 3rem; }
.import-review th:nth-child(3) { width: 22%; }
.import-review th:nth-child(4) { width: 18%; }
.import-review .review-value { max-width: 24rem; white-space: pre-wrap; overflow-wrap: anywhere; }
.duplicate-review th:nth-child(1) { width: 18%; }
.duplicate-review th:nth-child(2) { width: 24%; }
.duplicate-review th:nth-child(3) { width: 16%; }
.duplicate-review th:nth-child(4) { width: 18%; }
.import-review form label { flex: 1 1 22rem; min-width: 0; max-width: 100%; }
.import-review select { box-sizing: border-box; width: 100%; min-width: 0; }
.import-review dl { grid-template-columns: max-content minmax(0, 1fr); }
.import-review dd { overflow-wrap: anywhere; }
.import-review .pagination { display: flex; align-items: center; gap: 16px; margin-block: 12px; }
.register-stats { margin: 0 0 14px; padding: 8px 12px; border: 1px solid #d3dce5; border-radius: 6px; background: white; }
.register-stats > summary { font-size: 1rem; font-weight: 650; cursor: pointer; }
.register-stats > summary:focus-visible { outline: 2px solid #194b79; outline-offset: 3px; }
.register-stats > summary::marker { color: #194b79; }
.stats-metrics { display: flex; flex-wrap: wrap; gap: 6px clamp(24px, 5vw, 72px); margin: 5px 0 8px; }
.stats-metrics dt { font-size: .78rem; color: #4b5d70; }
.stats-metrics dd { margin: 0; font-weight: 700; line-height: 1.22; font-variant-numeric: tabular-nums; }
.stats-chart { display: grid; grid-template-columns: max-content minmax(0, 1fr); column-gap: 8px; }
.stats-chart svg { display: block; width: 100%; height: 56px; }
.stats-grid { stroke: #d3dce5; fill: none; }
.stats-line { stroke: #194b79; stroke-width: 2; stroke-linejoin: round; fill: none; }
.stats-x, .stats-y { display: flex; justify-content: space-between; color: #4b5d70; font-size: .72rem; line-height: 1.15; }
.stats-x { grid-column: 2; padding-top: 3px; }
.stats-y { flex-direction: column; align-items: end; }
.toolbar { display: flex; justify-content: space-between; gap: 14px; flex-wrap: wrap; align-items: end; margin-bottom: 16px; }
form { display: flex; flex-wrap: wrap; gap: 10px; align-items: end; }
form label { display: grid; gap: 4px; font-weight: 600; } input, select, button { font: inherit; padding: 6px 8px; }
input[name="plate"] { width: 8.5em; }
input[type="datetime-local"] { font-size: .9rem; }
#register-search { flex: 1 1 100%; }
#register-search > label { flex: 1 1 12rem; min-width: 0; }
#register-search > label input, #register-search > label select { box-sizing: border-box; width: 100%; min-width: 0; min-height: 44px; }
#register-search input[name="plate"] { width: 100%; }
#register-search .time-filter { flex: 1 1 100%; background: white; border: 1px solid #b4c1ce;
    border-radius: 5px; min-width: 0; }
#register-search .time-filter > summary { padding: 12px 14px; cursor: pointer; font-size: 1rem;
    font-weight: 650; overflow-wrap: anywhere; }
#register-search .time-filter > summary span { color: #4b5d70; font-size: .9rem; font-weight: 400; }
#register-search .time-filter[open] > summary { border-bottom: 1px solid #d3dce5; }
#register-search .time-filter-fields { display: flex; align-items: end; flex-wrap: wrap;
    gap: 12px 18px; padding: 12px 14px; min-width: 0; }
#register-search .time-filter label { display: grid; white-space: normal; gap: 5px; font-size: 1rem; }
#register-search .time-filter select, #register-search .time-filter input { min-height: 46px; box-sizing: border-box; font-size: 1rem; padding: 9px 12px; }
#register-search #time-range { min-width: 15rem; }
#register-search .custom-fields, #register-search .relative-fields { display: flex; gap: 12px; flex-wrap: wrap; min-width: 0; }
#register-search .custom-fields input { width: 17rem; min-width: 0; }
#register-search #relative-amount { width: 6rem; }
#register-search #relative-unit { min-width: 8rem; }
#register-search [hidden] { display: none; }
#register-search .time-help { flex: 1 1 100%; margin: 2px 0 0; font-size: .8125rem; font-weight: 400; color: #4b5d70; }
#register-search fieldset.time-filter { display: block; padding: 4px 0 0; margin: 0; min-inline-size: 0; }
#register-search .time-filter legend { padding: 0 8px; margin-left: 6px; font-weight: 650; color: #172638; }
#register-search .time-filter legend span { font-weight: 400; color: #4b5d70; }
#register-search .time-filter-fields > button, #register-search .time-filter-fields > a { min-height: 44px; box-sizing: border-box; }
#register-search .time-filter-fields > a { display: inline-flex; align-items: center; }
.view-description { margin: 0 0 12px; font-size: .875rem; color: #4b5d70; }
.time-window-summary { margin: 0 0 10px; padding: 8px 10px; border-left: 3px solid #7b9dbb; font-size: .875rem; color: #4b5d70; background: #edf3f9; overflow-wrap: anywhere; }
.export-choice { flex: 1 1 100%; padding: 8px 0; }
.export-choice label { display: flex; align-items: center; gap: 8px; }
.export-help { display: block; font-size: .8125rem; color: #4b5d70; margin-top: 4px; }
.export-progress { margin: 8px 0 16px; }
.export-progress progress { display: block; width: min(100%, 32rem); margin-top: 6px; }
.export-progress [hidden] { display: none; }
.search-progress { display:flex; align-items:center; gap:8px; margin:8px 0; color:#194b79; font-weight:600; }
.search-progress[hidden] { display:none; }
.search-spinner { width:1em; height:1em; border:3px solid #c9d8e5; border-top-color:#194b79; border-radius:50%; animation:search-spin .8s linear infinite; }
@keyframes search-spin { to { transform:rotate(360deg); } }
@media(prefers-reduced-motion:reduce) { .search-spinner { animation:none; } }
.plate-log-page main { padding-top: 16px; }
.plate-log-page header { display: grid; grid-template-columns: auto minmax(0,1fr) auto auto; gap: 12px 24px; align-items: center; margin-bottom: 12px; }
.plate-log-page .header-top { display: contents; }
.plate-log-page .header-top > div:first-child { grid-column: 1; grid-row: 1; }
.plate-log-page h1 { font-size: 1.65rem; }
.plate-log-page header p { font-size: .75rem; }
.plate-log-page .tabs { grid-column: 2; grid-row: 1; margin: 0; border: 0; justify-self: start; }
.plate-log-page .tabs .creator-tooltip { left: auto; right: 0; }
.plate-log-page .clock-and-warnings { grid-column: 3; grid-row: 1; }
.plate-log-page .register-clock { font-size: .75rem; }
.plate-log-page .register-signout { grid-column: 4; grid-row: 1; margin: 0; }
.plate-log-page .register-audio { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; margin: 0 0 12px; }
.plate-log-page .audio-channel { flex: 1 1 15rem; padding: 6px 10px; gap: 8px; min-width: 0; min-height: 44px; }
.plate-log-page .audio-channel strong { font-size: .8125rem; }
.plate-log-page .audio-channel [data-audio-kind-status] { font-size: .75rem; }
.plate-log-page .audio-channel button { min-width: 64px; min-height: 44px; padding: 6px 10px; }
.plate-log-page .audio-admin-only { font-size: .75rem; }
.plate-log-page .audio-resume { min-height: 44px; }
.plate-log-page .audio-feedback, .plate-log-page .audio-note { flex: 1 1 100%; font-size: .75rem; }
.plate-log-page .register-audio [hidden] { display: none; }
.plate-log-page .register-stats { margin-bottom: 12px; padding: 8px 12px; }
.plate-log-page .register-stats > summary { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px; list-style: none; font-size: .875rem; }
.plate-log-page .register-stats > summary::-webkit-details-marker { display: none; }
.plate-log-page .register-stats > summary::before { content: '\\25b8'; color: #194b79; }
.plate-log-page .register-stats[open] > summary::before { content: '\\25be'; }
.activity-totals { display: inline-flex; flex-wrap: wrap; gap: 6px 8px; margin-left: auto; font-size: .8125rem; font-weight: 400; color: #4b5d70; }
.activity-count { display: inline-flex; align-items: center; gap: 6px; padding: 3px 8px; border: 1px solid #d3dce5; border-radius: 4px; background: #f4f7fa; white-space: nowrap; }
.activity-registered { background: #f3faf5; border-color: #bdd7c7; }
.activity-unregistered { background: #fff3f2; border-color: #e8c4c1; }
.activity-offboarded { background: #fff8e8; border-color: #e5d4a8; }
.activity-blacklisted { background: #ffedeb; border-color: #d99d97; }
.activity-totals b { color: #172638; font-variant-numeric: tabular-nums; }
.plate-log-page .stats-metrics { display: none; }
.plate-log-page .stats-chart { margin-top: 10px; }
.plate-log-page .toolbar { display: block; margin-bottom: 6px; }
.plate-log-page #register-search { display: grid; grid-template-columns: minmax(12rem,1fr) repeat(2,minmax(10rem,1fr)) auto auto; gap: 8px 12px; align-items: end; margin: 0 0 10px; }
.plate-log-page #register-search > label { font-size: .8125rem; }
.plate-log-page #register-search > button, .plate-log-page #register-search > a { min-height: 44px; box-sizing: border-box; }
.plate-log-page #register-search > button { grid-column: 4; grid-row: 1; }
.plate-log-page #register-search > a { grid-column: 5; grid-row: 1; }
.plate-log-page #register-search > a { display: inline-flex; align-items: center; }
.plate-log-page #register-search .time-filter { grid-column: 1 / -1; grid-row: 2; }
.plate-log-page #register-search .time-filter > summary { padding: 7px 12px; font-size: .875rem; }
.plate-log-page #register-search .time-filter > summary span { font-size: .8125rem; }
.table-toolbar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px; }
.table-toolbar fieldset { min-width: 0; }
.export-menu { position: relative; margin-left: auto; }
.export-menu > summary { list-style: none; padding: 10px 14px; border: 1px solid #194b79; border-radius: 5px; background: #194b79; color: white; cursor: pointer; min-height: 44px; box-sizing: border-box; font-size: .875rem; font-weight: 600; }
.export-menu > summary::-webkit-details-marker { display: none; }
.export-menu > summary::after { content: ' \\25be'; padding-left: 10px; }
.export-menu > summary:focus-visible { outline: 3px solid #ac5d00; outline-offset: 2px; }
.export-menu[open] > summary { background: #123b60; }
.export-panel { position: absolute; right: 0; top: calc(100% + 6px); width: 21rem; max-width: calc(100vw - 32px); box-sizing: border-box; padding: 16px; z-index: 8; background: white; border: 1px solid #a2b2c2; border-radius: 6px; box-shadow: 0 6px 18px #17263826; }
.export-panel h3 { margin: 0 0 4px; font-size: 1rem; }
.export-panel .export-scope { font-size: .8125rem; color: #4b5d70; margin-bottom: 12px; }
.export-panel label { display: flex; align-items: center; gap: 8px; font-size: .875rem; font-weight: 600; }
.export-panel .export-help { margin: 6px 0 14px; }
.export-panel .export-limits { display: flex; gap: 8px; align-items: center; margin: 0 0 14px; font-size: .8125rem; color: #4b5d70; }
.export-panel .help-tip { left: auto; right: 0; transform: none; max-width: min(18rem,calc(100vw - 64px)); }
.export-panel button[data-export] { min-height: 44px; width: 100%; }
.export-progress:has(#export-status:empty):not(:has(progress:not([hidden]))) { display: none; }
.export-progress:has(#export-status:not(:empty)) { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; padding: 10px 12px; background: #edf3f9; border-radius: 5px; margin: 8px 0; }
.export-progress #export-status { flex: 1 1 20rem; font-size: .875rem; }
.export-progress progress { flex: 1 1 100%; max-width: 32rem; }
.export-progress [data-cancel-export] { min-height: 44px; }
.export-progress [data-cancel-export][aria-disabled="true"] { opacity: .65; cursor: wait; }
#search-status:empty { display: none; }
@media(max-width: 800px) {
    .plate-log-page header { grid-template-columns: 1fr auto; gap: 6px 12px; }
    .plate-log-page .tabs { grid-column: 2; }
    .plate-log-page .clock-and-warnings { grid-column: 1 / -1; grid-row: 2; }
    .plate-log-page .register-signout { grid-column: 2; grid-row: 2; justify-self: end; }
    .plate-log-page header:has(.register-signout) .clock-and-warnings { grid-column: 1; min-width: 0; }
    .plate-log-page header:has(.register-signout) .register-clock div { grid-template-columns: max-content minmax(0,1fr); }
    .plate-log-page #register-search { grid-template-columns: repeat(2,minmax(0,1fr)); }
    .plate-log-page #register-search > label:first-child { grid-column: 1 / -1; }
    .plate-log-page #register-search .time-filter { grid-row: auto; }
    .plate-log-page #register-search > button, .plate-log-page #register-search > a { justify-self: start; grid-column: auto; grid-row: auto; }
    .activity-totals { margin-left: 0; flex: 1 1 100%; padding-left: 20px; gap: 6px 8px; }
}
@media(max-width: 600px) {
    #register-search .time-filter-fields > label, #register-search .custom-fields, #register-search .custom-fields label { width: 100%; }
    #register-search #time-range, #register-search .custom-fields input { width: 100%; min-width: 0; }
}
input, select { border: 1px solid #8190a0; background: white; border-radius: 5px; max-width: 100%; }
button { color: white; background: #194b79; border: 1px solid #194b79; border-radius: 5px; }
a { color: #134d80; text-underline-offset: 3px; } a:focus-visible, button:focus-visible { outline: 3px solid #ac5d00; }
fieldset { display: flex; flex-wrap: wrap; gap: 4px 12px; padding: 4px 10px 8px; margin: 0; border: 1px solid #a2b2c2; border-radius: 5px; }
legend { color: #4b5d70; padding-inline: 4px; font-size: .875rem; }
fieldset label { display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; font-size: .875rem; }
fieldset input { margin: 0; accent-color: #194b79; }
.scroll { overflow-x: auto; } table { width: 100%; border-collapse: collapse; background: white; }
caption { text-align: left; margin-bottom: 5px; }
.register-page-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 18px; margin-block: 8px; }
.register-pages { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.register-pages a { display: grid; min-width: 1.9rem; min-height: 2rem; place-items: center; padding-inline: 4px;
    border: 1px solid #d3dce5; border-radius: 4px; background: white; text-decoration: none; }
.register-pages a[aria-current="page"] { background: #194b79; border-color: #194b79; color: white; font-weight: 650; }
.register-live { font-size: .875rem; }
#register-summary { margin-bottom: 5px; }
th, td { text-align: left; padding: 7px clamp(6px, 1vw, 14px); border-bottom: 1px solid #d3dce5; white-space: nowrap; }
thead { background: #e3ebf4; } .registration { font-weight: 650; } section { margin-top: 26px; }
.photo { width: clamp(74px, 14vw, 212px); aspect-ratio: 3 / 2; display: block; object-fit: contain; border-radius: 4px; background: #e3ebf4; }
.no-photo { display: grid; place-items: center; font-size: .78rem; }
tr[data-registered] { --registration-color: #161616; }
tr[data-registered="false"] { --registration-color: #a21b25; }
tr[data-site-status="offboarded"] { --registration-color: #915800; background: #fff8e9; }
.directory-conflict { display: block; font-size: .75rem; color: #805400; font-weight: 650; }
.directory-person { display: block; max-width: 16rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
tr[data-registered] .photo { box-sizing: border-box; border: 2px solid var(--registration-color); }
tr[data-registered] .registration a, .registration-status { color: var(--registration-color); }
.registration-status { display: block; font-size: .75rem; }
.archive-badge { display:inline-block; margin-left:6px; padding:1px 5px; border:1px solid #7e91a5;
    border-radius:4px; color:#40576d; background:#edf3f9; font-size:.75rem; font-weight:600; }
.history-heading { white-space: normal; min-width: 7.5rem; }
.history-heading .history-label { display: inline-block; vertical-align: middle; line-height: 1.3; }
.history-heading .history-window { display: block; font-weight: 400; font-size: .75rem; }
.passage-history { font-variant-numeric: tabular-nums; }
.passage-history strong { font-size: 1.05rem; }
.history-unknown { display: block; color: #4b5d70; font-size: .75rem; }
.creator-hover { position: relative; }
.creator-tooltip { position: absolute; top: calc(100% + 6px); left: 0; z-index: 30;
    padding: 6px 10px; border-radius: 4px; color: white; background: #172638;
    box-shadow: 0 3px 10px #0003; font: normal .8rem/1.4 system-ui, sans-serif;
    letter-spacing: normal; white-space: nowrap; pointer-events: none;
    opacity: 0; visibility: hidden; transition: opacity 0s, visibility 0s; }
.creator-hover:hover > .creator-tooltip { opacity: 1; visibility: visible; transition-delay: 20s; }
td[data-column] { white-space: normal; overflow-wrap: anywhere; }
td[data-column="make"], td[data-column="colour"] { white-space: nowrap; overflow-wrap: normal; }
figure { margin: 12px 0; } figure img { display: block; width: auto; max-width: min(100%, 640px); height: auto; border-radius: 5px; }
main:has(#show-history:not(:checked)) [data-column="history"],
main:has(#show-name:not(:checked)) [data-column="name"],
main:has(#show-psf:not(:checked)) [data-column="psf"],
main:has(#show-camera:not(:checked)) [data-column="camera"],
main:has(#show-direction:not(:checked)) [data-column="direction"],
main:has(#show-view:not(:checked)) [data-column="view"],
main:has(#show-make:not(:checked)) [data-column="make"],
main:has(#show-model:not(:checked)) [data-column="model"],
main:has(#show-colour:not(:checked)) [data-column="colour"] { display: none; }
.signin-page main { min-height: 100vh; min-height: 100dvh; box-sizing: border-box;
    display: grid; place-items: center; padding: 32px 20px; }
.signin-card { box-sizing: border-box; width: min(100%, 26rem); margin: 0; padding: 40px 36px;
    border: 1px solid #dce4ed; border-radius: 16px; background: #fff;
    box-shadow: 0 16px 48px #1726380c; }
.signin-card .signin-brand { display: flex; width: fit-content; margin: 0 auto; color: #172638;
    font-size: 2.2rem; line-height: 1.15; letter-spacing: -.045em; }
.signin-card .signin-heading { margin-top: 12px; text-align: center;
    color: #4b5d70; font-size: 1rem; line-height: 1.5; font-weight: 500; }
.signin-card form { display: grid; gap: 20px; margin-top: 28px; }
.signin-card label { display: grid; gap: 8px; font-size: .875rem; font-weight: 600; }
.signin-card input { box-sizing: border-box; width: 100%; min-width: 0; min-height: 48px;
    padding: 11px 12px; border: 1px solid #b6c5d5; border-radius: 7px;
    background: #fff; color: #172638; font: 400 1rem/1.5 system-ui, sans-serif; }
.signin-card button[type="submit"] { width: 100%; min-height: 48px; padding: 11px 16px;
    border: 1px solid #194b79; border-radius: 7px; color: #fff; background: #194b79;
    font: 600 1rem/1.5 system-ui, sans-serif; cursor: pointer; }
.signin-card button[type="submit"]:hover { background: #123e66; }
.signin-card :is(input, button, a):focus-visible { outline: 3px solid #598bb9; outline-offset: 3px; }
.signin-card p { margin-top: 24px; color: #4b5d70; font-size: .875rem; }
.signin-card .signin-notice { padding: 12px 14px; border: 1px solid #e7b7b6;
    border-radius: 7px; background: #fff5f4; color: #8b211b; overflow-wrap: anywhere; }
.signin-card .recovery-hold { margin: 20px 0 0; padding: 12px; font-size: .875rem; }
.signin-card h3 { font-size: 1rem; }
.account-menu { position: relative; margin-left: auto; align-self: center; font-size: .875rem; }
.account-menu > summary { cursor: pointer; max-width: 14rem; overflow-wrap: anywhere; color: #194b79; }
.account-menu form { position: absolute; top: calc(100% + 8px); right: 0; z-index: 40;
    display: block; margin: 0; padding: 8px; min-width: 8rem; background: #fff;
    border: 1px solid #d3dce5; border-radius: 7px; box-shadow: 0 5px 18px #17263818; }
.account-menu button { width: 100%; font-size: .875rem; }
@media (max-width: 420px) { .signin-card { padding: 32px 24px; } }
"""
JS = DISPLAY_TIME_JS + operational_warnings.JS + """
for (const checkbox of document.querySelectorAll('[data-column-toggle]')) {
    const key = `platelog.column.${checkbox.dataset.columnToggle}`;
    try { checkbox.checked = localStorage.getItem(key) !== 'hidden'; } catch {}
    checkbox.addEventListener('change', () => {
        try { localStorage.setItem(key, checkbox.checked ? 'shown' : 'hidden'); } catch {}
    });
}

const clock = document.querySelector('#register-clock');
if (clock) {
    const systemTime = clock.querySelector('[data-system-time]');
    const lastRead = clock.querySelector('[data-last-read]');
    const noReads = clock.querySelector('[data-no-reads]');
    let serverMs = Number(clock.dataset.serverMs);
    let syncedAt = performance.now();
    let zone = clock.dataset.zone;
    let syncing = false;

    function showTime(element, value) {
        const date = new Date(value);
        element.dateTime = date.toISOString();
        element.textContent = formatPlateLogDateTime(value, zone);
    }

    function tick() {
        if (performance.now() - syncedAt < 15000) {
            showTime(systemTime, serverMs + performance.now() - syncedAt);
        }
    }

    async function syncClock() {
        if (syncing || document.hidden) return;
        syncing = true;
        try {
            const response = await fetch('/register/status', {signal: AbortSignal.timeout(4500)});
            if (!response.ok) throw Error('Clock unavailable');
            const status = await response.json();
            serverMs = status.server_ms;
            syncedAt = performance.now();
            if (zone !== status.zone) {
                zone = status.zone;
                clock.title = zone;
            }
            lastRead.hidden = status.last_read_ms === null;
            noReads.hidden = !lastRead.hidden;
            if (!lastRead.hidden) {
                showTime(lastRead, status.last_read_ms);
            }
            updateLiveWarnings('clock');
            tick();
        } catch {
            updateLiveWarnings('clock', 'Connection lost. The displayed time and last read may be out of date.');
        } finally {
            syncing = false;
        }
    }

    tick();
    window.setInterval(tick, 1000);
    window.setInterval(syncClock, 5000);
    document.addEventListener('visibilitychange', syncClock);
}

const form = document.querySelector('#register-search');
if (form) {
    const plate = form.elements.plate;
    const camera = form.elements.camera;
    const registration = form.elements.registration;
    const period = form.elements.range;
    const snapshot = form.elements.as_of;
    const liveMode = form.dataset.view !== 'search';
    let monitor;
    const pagePath = form.dataset.pagePath;
    const timedSearch = form.querySelector('#timed-search');
    const timeSelection = timedSearch?.querySelector('[data-timed-search-selection]');
    const results = document.querySelector('#register-results');
    const stats = document.querySelector('#register-stats-content');
    const activity = document.querySelector('#register-activity');
    const status = document.querySelector('#search-status');
    const searchProgress = document.querySelector('#search-progress');
    let pending;
    let statsPending;
    let rendered = results.innerHTML;
    let renderedStats = stats?.innerHTML;
    let filtersApplied = true;
    let timeDirty = false;
    let timeEditRevision = 0;
    let customVisited = period.value === 'custom';
    let appliedParams;

    function syncStatsSummary() {
        if (!stats || !activity) return;
        for (const kind of ['total', 'registered', 'unregistered', 'offboarded', 'blacklisted']) {
            const value = stats.querySelector(`[data-${kind}]`);
            const summary = activity.querySelector(`[data-summary-${kind}]`);
            if (value && summary) summary.textContent = value.textContent;
        }
    }
    syncStatsSummary();

    function syncTimeInputs() {
        if (!timedSearch) { snapshot.disabled = true; return; }
        const custom = period.value === 'custom';
        const relative = period.value === 'relative';
        form.querySelector('[data-custom-fields]').hidden = !custom;
        form.querySelector('[data-relative-fields]').hidden = !relative;
        for (const name of ['start', 'end']) form.elements[name].disabled = !custom;
        for (const name of ['duration', 'unit']) form.elements[name].disabled = !relative;
        snapshot.disabled = ['all', 'custom'].includes(period.value);
    }
    function syncSnapshot() {
        snapshot.value = results.firstElementChild.dataset.timeAnchor ?? '';
        if (timeSelection) timeSelection.textContent = `· ${results.firstElementChild.dataset.timeLabel}`;
        syncTimeInputs();
    }
    syncSnapshot();
    appliedParams = new URLSearchParams(new FormData(form));
    for (const [key, value] of [...appliedParams]) if (!value.trim()) appliedParams.delete(key);
    if (currentPage() > 1) appliedParams.set('page', String(currentPage()));
    if (!liveMode) history.replaceState(history.state, '', `${pagePath}?${appliedParams}`);

    try {
        if (activity && localStorage.getItem('platelog.vehicle-activity.v1') === 'closed') activity.open = false;
    } catch {}
    activity?.addEventListener('toggle', () => {
        try { localStorage.setItem('platelog.vehicle-activity.v1', activity.open ? 'open' : 'closed'); } catch {}
        if (activity.open) updateStats();
    });

    function currentPage() {
        return Number(results.firstElementChild.dataset.registerPage);
    }

    function canRefresh() {
        return liveMode && filtersApplied && currentPage() === 1 && !document.hidden;
    }

    async function update(page, { automatic = false, pager, newSearch = false } = {}) {
        if (automatic && (pending || !canRefresh())) return;
        pending?.abort();
        const request = new AbortController();
        pending = request;
        const submittedTimeRevision = timeEditRevision;
        const keepSearch = !liveMode && !newSearch;
        const params = new URLSearchParams(keepSearch ? appliedParams : automatic ? window.location.search : '');
        if (keepSearch && !pager) {
            for (const input of [plate, camera, registration]) {
                if (input.value.trim()) params.set(input.name, input.value.trim());
                else params.delete(input.name);
            }
        } else if (!automatic && !keepSearch) {
            for (const [key, value] of new FormData(form)) {
                if (value.trim()) params.set(key, value.trim());
            }
        }
        if (page > 1) params.set('page', String(page));
        else params.delete('page');
        if (page === 1 && (liveMode || newSearch)) params.delete('as_of');
        if (liveMode && params.get('range') === 'all') params.delete('range');
        params.delete('photos');
        params.delete('include_ignored');
        params.delete('export_id');
        const query = params.size ? `?${params}` : '';
        const requestedCamera = params.get('camera') || '';
        if (!automatic) {
            filtersApplied = false;
            status.textContent = '';
        }
        if (searchProgress) searchProgress.hidden = automatic;
        results.setAttribute('aria-busy', 'true');
        try {
            const signal = automatic ? AbortSignal.any([request.signal, AbortSignal.timeout(15000)]) : request.signal;
            const response = await fetch(`/register/results${query}`, {signal});
            if (response.status === 401 && request === pending) {
                window.location.assign(`/login?${new URLSearchParams({ next: `${pagePath}${query}` })}`);
                return;
            }
            if (response.status === 400) throw new Error((await response.json()).detail);
            if (response.status === 503) throw new Error('Required archived data is unavailable. Search was not updated; ask an administrator to check Archives.');
            if (!response.ok) throw new Error('Could not update results. Try Search again.');
            const html = await response.text();
            if (request !== pending || request.signal.aborted || (automatic && !canRefresh())) return;
            if (html !== rendered) {
                const scroll = results.querySelector('.scroll')?.scrollLeft;
                const active = document.activeElement;
                const focused = automatic && results.contains(active) && active.matches('a') ? active : null;
                const focusedPager = focused?.closest('[data-pager]')?.dataset.pager;
                results.innerHTML = html;
                rendered = html;
                const table = results.querySelector('.scroll');
                if (scroll && table) table.scrollLeft = scroll;
                if (focused) {
                    const region = focusedPager ? results.querySelector(`[data-pager="${focusedPager}"]`) : table;
                    Array.from(region?.querySelectorAll('a') ?? []).find(link =>
                        link.href === focused.href && link.textContent === focused.textContent)?.focus({ preventScroll: true });
                }
            }
            syncSnapshot();
            monitor?.applied(requestedCamera, 'results');
            updateLiveWarnings('rows');
            if (!automatic) {
                filtersApplied = true;
                if (!liveMode && snapshot.value) params.set('as_of', snapshot.value);
                if (newSearch && submittedTimeRevision === timeEditRevision) timeDirty = false;
                appliedParams = new URLSearchParams(params);
                status.textContent = timeDirty ? 'Time changes not applied. Click Search to use them.' : '';
                const actualPage = currentPage();
                if (actualPage > 1) params.set('page', String(actualPage));
                else params.delete('page');
                history.replaceState(history.state, '', params.size ? `${pagePath}?${params}` : pagePath);
                if (pager) {
                    results.querySelector('[data-pager="top"] [aria-current="page"]')?.focus({ preventScroll: true });
                    if (pager === 'bottom') results.scrollIntoView({ block: 'start' });
                }
            }
        } catch (error) {
            if (automatic && request === pending && error.name !== 'AbortError') {
                updateLiveWarnings('rows', 'Live rows could not refresh. Showing the last available results.');
            }
            if (!automatic && request === pending && error.name !== 'AbortError') {
                status.textContent = error.message;
                monitor?.failed(requestedCamera);
            }
        } finally {
            if (request === pending) {
                pending = undefined;
                results.setAttribute('aria-busy', 'false');
                if (searchProgress) searchProgress.hidden = true;
            }
        }
    }

    async function updateStats() {
        if (!stats || !activity || document.hidden) return;
        const selected = camera.value;
        if (statsPending?.camera === selected) return;
        statsPending?.request.abort();
        const request = new AbortController();
        statsPending = { request, camera: selected };
        try {
            const query = new URLSearchParams({ camera: selected });
            const response = await fetch(`/register/stats?${query}`, { signal: request.signal });
            if (!response.ok) { monitor?.failed(selected); return; }
            const html = await response.text();
            if (!request.signal.aborted && selected === camera.value && html !== renderedStats) {
                stats.innerHTML = html;
                renderedStats = html;
                syncStatsSummary();
            }
            if (!request.signal.aborted && selected === camera.value) monitor?.applied(selected, 'stats');
        } catch { if (!request.signal.aborted) monitor?.failed(selected); } finally {
            if (statsPending?.request === request) statsPending = undefined;
        }
    }

    const filter = (newSearch = false) => {
        if ((!newSearch && !liveMode) || form.checkValidity()) update(1, { newSearch });
        else filtersApplied = false;
    };
    const refresh = () => update(1, { automatic: true });
    if (liveMode) {
        window.setInterval(refresh, 5000);
        window.setInterval(updateStats, 5000);
        document.addEventListener('visibilitychange', refresh);
        document.addEventListener('visibilitychange', updateStats);
    }
    results.addEventListener('click', event => {
        const link = event.target.closest('a[data-page]');
        if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        update(Number(link.dataset.page), { pager: link.closest('[data-pager]')?.dataset.pager ?? 'top' });
    });

    plate.addEventListener('input', () => filter());
    const markTimeDraft = () => {
        timeEditRevision += 1;
        timeDirty = true;
        status.textContent = 'Time changes not applied. Click Search to use them.';
        syncTimeInputs();
    };
    period.addEventListener('change', () => {
        if (period.value === 'custom' && !customVisited) {
            for (const name of ['start', 'end']) if (!form.elements[name].value) form.elements[name].value = timedSearch.dataset.defaultMidnight;
            customVisited = true;
        }
        syncTimeInputs();
        markTimeDraft();
    });
    form.elements.duration.addEventListener('input', markTimeDraft);
    form.elements.unit.addEventListener('change', markTimeDraft);
    for (const name of ['start', 'end']) form.elements[name].addEventListener('change', markTimeDraft);
    const exportPanel = document.querySelector('#register-export');
    const exportButton = exportPanel.querySelector('[data-export]');
    const exportStatus = document.querySelector('#export-status');
    const exportProgress = document.querySelector('#export-progress');
    const cancelExport = document.querySelector('[data-cancel-export]');
    document.addEventListener('click', event => {
        if (!exportPanel.contains(event.target)) exportPanel.open = false;
    });
    exportPanel.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
            exportPanel.open = false;
            exportPanel.querySelector('summary').focus();
        }
    });
    let exporting;
    let activeExportId;
    let cancellationConfirmed;
    let cancelling = false;
    cancelExport.addEventListener('click', async () => {
        const request = exporting;
        if (!request || cancelling) return;
        cancelling = true;
        cancelExport.setAttribute('aria-disabled', 'true');
        try {
            const response = await fetch(`/register/export/cancel/${activeExportId}`, { method: 'POST' });
            if (exporting === request) cancellationConfirmed = response.ok || response.status === 404;
        } catch {}
        finally {
            if (exporting === request) { cancelling = false; cancelExport.removeAttribute('aria-disabled'); }
            request.abort();
        }
    });
    window.addEventListener('pagehide', () => {
        if (exporting && activeExportId) navigator.sendBeacon(`/register/export/cancel/${activeExportId}`, '');
    });
    async function exportExcel() {
        if (exporting) return;
        if (monitor?.pending()) { status.textContent = 'Wait for the camera selection to apply. Click Filter to retry if needed.'; return; }
        if (liveMode && !form.reportValidity()) return;
        const id = [...crypto.getRandomValues(new Uint8Array(16))].map(value => value.toString(16).padStart(2, '0')).join('');
        const request = new AbortController();
        exporting = request;
        activeExportId = id;
        cancellationConfirmed = false;
        cancelling = false;
        cancelExport.removeAttribute('aria-disabled');
        const params = new URLSearchParams(liveMode ? new FormData(form) : appliedParams);
        if (document.querySelector('input[name="photos"]').checked) params.set('photos', 'true');
        else params.delete('photos');
        for (const [key, value] of [...params]) if (!value.trim()) params.delete(key);
        if (liveMode && (!filtersApplied || pending)) params.delete('as_of');
        params.set('export_id', id);
        exportPanel.open = false;
        exportButton.disabled = true;
        cancelExport.hidden = false;
        exportProgress.hidden = false;
        exportProgress.removeAttribute('value');
        const started = performance.now();
        let preparing = true;
        let checking = false;
        exportStatus.textContent = 'Preparing export…';
        cancelExport.focus({ preventScroll: true });
        const poll = async () => {
            if (checking || !preparing || request.signal.aborted) return;
            checking = true;
            try {
                const response = await fetch(`/register/export/status/${id}`, { signal: request.signal });
                if (!response.ok || !preparing) return;
                const state = await response.json();
                const elapsed = Math.floor((performance.now() - started) / 1000);
                exportStatus.textContent = `${state.stage}${state.total ? ` · ${state.completed.toLocaleString()} / ${state.total.toLocaleString()} passages prepared` : ''} · ${elapsed}s elapsed`;
                if (state.total) { exportProgress.max = state.total; exportProgress.value = state.completed; }
            } catch {} finally { checking = false; }
        };
        const timer = setInterval(poll, 750);
        try {
            const response = await fetch(`/register/export?${params}`, { signal: request.signal });
            preparing = false;
            clearInterval(timer);
            if (response.status === 401) { window.location.assign(`/login?${new URLSearchParams({ next: window.location.pathname + window.location.search })}`); return; }
            if (!response.ok) {
                const text = await response.text();
                const content = new DOMParser().parseFromString(text, 'text/html');
                throw new Error(content.querySelector('section p')?.textContent ?? 'Export could not be prepared. Narrow the search and try again.');
            }
            const contentType = response.headers.get('content-type') ?? '';
            const zip = contentType.startsWith('application/zip');
            if (!zip && !contentType.startsWith('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'))
                throw new Error('The server returned a page instead of an Excel export. Check sign-in and try again.');
            const length = Number(response.headers.get('content-length'));
            const reader = response.body.getReader();
            const chunks = []; let bytes = 0;
            exportProgress.removeAttribute('value');
            while (true) {
                const { value, done } = await reader.read();
                if (done) break;
                bytes += value.byteLength;
                if (bytes > 256 * 1024 * 1024) { request.abort(); throw new Error('Export exceeds the download limit. Choose a shorter time period.'); }
                chunks.push(value);
                exportStatus.textContent = `Downloading export · ${(bytes / 1048576).toFixed(1)} MB`;
                if (length) { exportProgress.max = length; exportProgress.value = bytes; }
            }
            const url = URL.createObjectURL(new Blob(chunks, { type: zip ? 'application/zip' : 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }));
            const link = document.createElement('a'); link.href = url;
            link.download = zip ? 'platelog-report.zip' : 'platelog-report.xlsx';
            document.body.append(link); link.click(); link.remove();
            setTimeout(() => URL.revokeObjectURL(url), 60000);
            exportStatus.textContent = zip ? 'Export ready: ZIP containing the Excel workbooks.' : 'Excel export ready.';
        } catch (error) {
            exportStatus.textContent = error.name === 'AbortError'
                ? (cancellationConfirmed ? 'Export cancelled.' : 'Download cancelled; server cancellation could not be confirmed.') : error.message;
        } finally {
            preparing = false; clearInterval(timer); exporting = undefined; activeExportId = undefined;
            const restoreExportFocus = document.activeElement === cancelExport;
            cancelling = false; cancelExport.removeAttribute('aria-disabled');
            exportButton.disabled = false; cancelExport.hidden = true; exportProgress.hidden = true;
            if (restoreExportFocus) exportPanel.querySelector('summary').focus({ preventScroll: true });
        }
    }
    for (const input of [camera, registration]) input.addEventListener('change', () => filter());
    camera.addEventListener('change', updateStats);
    form.addEventListener('submit', event => {
        if (event.submitter?.hasAttribute('data-export')) {
            event.preventDefault();
            exportExcel();
            return;
        }
        event.preventDefault();
        filter(true);
    });
    form.querySelector('[data-clear-search]').addEventListener('click', event => {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        form.reset();
        plate.value = '';
        camera.value = '';
        registration.value = '';
        form.elements.start.value = '';
        form.elements.end.value = '';
        period.value = liveMode ? 'all' : 'relative';
        form.elements.duration.value = '10';
        form.elements.unit.value = 'minutes';
        customVisited = false;
        snapshot.value = '';
        syncTimeInputs();
        if (monitor) monitor.reset();
        else { filter(true); updateStats(); }
        plate.focus();
    });
    if (liveMode) monitor = window.createPlateLogMonitoring({
        root:document.querySelector('#camera-monitoring'), camera,
        status:document.querySelector('#monitoring-status'), results, activity
    });
}

const vehicleImport = document.querySelector('#vehicle-import');
if (vehicleImport) {
    const manual = vehicleImport.dataset.inputSource === 'manual';
    const fileInput = vehicleImport.elements.plate_file;
    const sourceInput = vehicleImport.elements.input_source;
    const textInput = vehicleImport.elements.csv_text;
    const modeInput = vehicleImport.elements.import_mode;
    const region = document.querySelector('#registered-vehicles');
    const message = region.querySelector('[data-import-message]');
    const preview = region.querySelector('[data-import-preview]');
    const confirmation = region.querySelector('[data-import-confirm]');
    const replaceCheck = confirmation.elements.confirm_replace;
    let reviewed;

    function syncSource() {
        if (manual) return;
        const paste = sourceInput.value === 'paste';
        for (const panel of vehicleImport.querySelectorAll('[data-input-panel]')) {
            panel.hidden = panel.dataset.inputPanel !== (paste ? 'paste' : 'file');
        }
        fileInput.disabled = paste; fileInput.required = !paste;
        textInput.disabled = !paste; textInput.required = paste;
    }

    function resetPreview() {
        reviewed = undefined;
        preview.hidden = true;
        replaceCheck.checked = false;
    }

    for (const field of vehicleImport.querySelectorAll('input,select,textarea')) {
        for (const eventName of ['input', 'change']) field.addEventListener(eventName, () => {
            resetPreview();
            message.textContent = '';
            syncSource();
        });
    }
    syncSource();

    function selection() {
        let file;
        const inputSource = manual ? 'manual' : sourceInput.value;
        if (manual) {
            const values = ['manual_name', 'manual_psf', 'manual_plate', 'manual_status'].map(name => vehicleImport.elements[name].value);
            const row = values.map(value => '"' + value.replaceAll('"', '""') + '"').join(',');
            const csv = ['Cardholder Name,PSF #,Vehicle,Cardholder Authorised', row, ''].join(String.fromCharCode(13, 10));
            file = new File([csv], 'manual-entry.csv', {type:'text/csv'});
        } else if (inputSource === 'paste') {
            if (!textInput.value.trim()) throw new Error('Paste CSV text including its header row.');
            file = new File([textInput.value], 'pasted-vehicles.csv', {type:'text/csv'});
        } else {
            file = fileInput.files[0];
            if (!file) throw new Error('Choose a CSV or .xlsx file.');
        }
        const format = file.name.split('.').pop().toLowerCase();
        if (!['csv', 'xlsx'].includes(format)) throw new Error('Choose a CSV or .xlsx file.');
        if (file.size > 4 * 1024 * 1024) throw new Error('Plate lists can be up to 4 MiB.');
        return {file, mode:manual ? 'add' : modeInput.value, format, inputSource};
    }

    async function upload(action, selection) {
        const { file, mode, format, receipt, inputSource } = selection;
        const query = new URLSearchParams({ mode, format, filename: file.name, input_source:inputSource });
        const headers = { 'X-CSRF-Token': vehicleImport.dataset.csrf };
        if (receipt) headers['X-Import-Receipt'] = receipt;
        if (replaceCheck.checked) headers['X-Confirm-Replace'] = 'yes';
        const response = await fetch(`/admin/registered-vehicles/${action}?${query}`, {
            method: 'POST', headers, body: file,
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail);
        return result;
    }

    async function withUpload(action) {
        const apply = confirmation.querySelector('button');
        const fields = [...vehicleImport.querySelectorAll('input,select,textarea,button'), apply, replaceCheck];
        for (const field of fields) field.disabled = true;
        try {
            await action();
        } catch (error) {
            resetPreview();
            message.textContent = error.message || 'The upload failed. Try again.';
        } finally {
            for (const field of fields) field.disabled = false;
            syncSource();
        }
    }

    function showSample(selector, texts) {
        const list = preview.querySelector(selector);
        list.replaceChildren(...texts.map(text => {
            const item = document.createElement('li');
            item.textContent = text;
            return item;
        }));
        list.parentElement.hidden = texts.length === 0;
    }

    vehicleImport.addEventListener('submit', event => {
        event.preventDefault();
        resetPreview();
        let selected;
        try { selected = selection(); }
        catch (error) { message.textContent = error.message; return; }
        const { mode } = selected;
        message.textContent = 'Reading plate list…';
        withUpload(async () => {
            const result = await upload('preview', selected);
            reviewed = { ...selected, receipt: result.receipt };
            preview.querySelector('[data-import-summary]').textContent =
                `${result.added.toLocaleString()} added · ${result.existing.toLocaleString()} already present · ` +
                `${result.removed.toLocaleString()} removed · ${result.duplicates.toLocaleString()} duplicate registrations merged · ` +
                `${result.updated.toLocaleString()} updated · ${result.total.toLocaleString()} plates after import ` +
                `(${result.registered.toLocaleString()} Site Registered / ${result.offboarded.toLocaleString()} Offboarded User)`;
            const report = result.import_report;
            preview.querySelector('[data-import-notes]').textContent = report.format === 'cardholders'
                ? `${report.unauthorised_rows.toLocaleString()} No rows included · ` +
                  `${report.skipped_entries.toLocaleString()} invalid or empty entries skipped · ` +
                  `${report.spaces_removed.toLocaleString()} entries had spaces removed. ` +
                  'Check that commas separate different registrations. ' +
                  (report.shared_plates ? `${report.shared_plates.toLocaleString()} plates appear under both Yes and No; an authorised Yes entry takes priority.` : '')
                : '';
            showSample('[data-import-sample]', result.sample.map(row => {
                const people = (row.cardholders || []).map(person => `${person.name || 'No name'}${person.psf ? ' · PSF ' + person.psf : ''} · ${person.authorised ? 'Yes' : 'No'}`).join('; ');
                return `${row.action}: ${row.plate} · ${row.status}${people ? ' · ' + people : ''}`;
            }));
            showSample('[data-import-removals]', result.removed_sample);
            showSample('[data-import-warnings]', report.warnings);
            replaceCheck.required = mode === 'replace';
            replaceCheck.parentElement.hidden = mode !== 'replace';
            preview.hidden = false;
            message.textContent = 'Preview ready. Review the changes before applying.' +
                (result.updated ? ' Updates replace the linked names, PSFs and authorisation for those registrations.' : '');
        });
    });

    confirmation.addEventListener('submit', event => {
        event.preventDefault();
        if (!reviewed) return;
        message.textContent = 'Importing plates…';
        withUpload(async () => {
            const result = await upload('apply', reviewed);
            region.querySelector('[data-registered-count]').textContent = result.total.toLocaleString();
            region.querySelector('[data-directory-status-counts]').textContent = `${result.registered.toLocaleString()} Site Registered · ${result.offboarded.toLocaleString()} Offboarded User`;
            message.textContent = `Import complete. ${result.added.toLocaleString()} added, ${result.removed.toLocaleString()} removed.` +
                (result.import_report.skipped_entries ? ` ${result.import_report.skipped_entries.toLocaleString()} invalid or empty entries were skipped. Open Skipped entries for the full details.` : '');
            vehicleImport.reset();
            resetPreview();
        });
    });
}
"""
CAMERA_NAMES = {"demo-entry": "Demo entry", "demo-exit": "Demo exit"}
CAMERA_AUTH_LABELS = {"disabled": "Disabled", "basic": "HTTP Basic", "none": "No credentials"}
VEHICLE_COLUMNS = ("make", "model", "colour")
REPORT_LIMIT = 10_000
PHOTO_LIMIT = 5_000
REGISTER_PAGE_SIZE = 50
REGISTER_PAGE_LINKS = 10
SESSION_SECONDS = 8 * 60 * 60
ADMIN_COOKIE = "platelog_admin"
STAFF_COOKIE = "platelog_staff"
LOG = logging.getLogger(__name__)
PHOTO_BUDGET = 32 * 1024 * 1024
_excel_export_lock = Lock()
OOXML = "http://schemas.openxmlformats.org/"
RELATIONSHIPS = OOXML + "package/2006/relationships"
OFFICE_REL = OOXML + "officeDocument/2006/relationships"
DRAWING = OOXML + "drawingml/2006/spreadsheetDrawing"
DRAWING_MAIN = OOXML + "drawingml/2006/main"


@dataclass(frozen=True)
class RegisterFilters:
    plate: str
    camera: str
    start: str
    end: str
    start_ms: int | None
    end_ms: int | None
    zone: timezone | ZoneInfo
    registration: str = ""
    period: str = "all"
    duration: str = "24"
    unit: str = "hours"
    as_of: int | None = None
    time_label: str = "All retained data"
    view: str = "live"


def worksheet(rows, image_rows: set[int] | None = None):
    content = []
    for number, row in enumerate(rows, 1):
        cells = []
        for index, value in enumerate(row):
            key = f"{chr(65 + index)}{number}"
            if type(value) is int:
                cells.append(f'<c r="{key}"><v>{value}</v></c>')
            else:
                # Inline strings stay literal even when camera metadata resembles a formula.
                safe = re.sub(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", str(value or ""))
                cells.append(f'<c r="{key}" t="inlineStr"><is><t xml:space="preserve">{xml_escape(safe)}</t></is></c>')
        height = ' ht="78" customHeight="1"' if image_rows and number in image_rows else ""
        content.append(f'<row r="{number}"{height}>{"".join(cells)}</row>')
    columns = ('<col min="1" max="1" width="24" customWidth="1"/>'
               '<col min="2" max="2" width="18" customWidth="1"/><col min="3" max="4" width="29" customWidth="1"/>'
               '<col min="5" max="17" width="20" customWidth="1"/>' if image_rows is not None else
               '<col min="1" max="2" width="22" customWidth="1"/>')
    drawing = '<drawing r:id="rId1"/>' if image_rows else ""
    return (f'<worksheet xmlns="{OOXML}spreadsheetml/2006/main" xmlns:r="{OFFICE_REL}">'
            f'<cols>{columns}</cols><sheetData>{"".join(content)}</sheetData>{drawing}</worksheet>')


def drawing_anchor(row: int, width: int, height: int) -> str:
    # Both corners lie inside the same cell so the picture moves and resizes with it.
    offset_x, offset_y = (156 - width) // 2, (104 - height) // 2

    def marker(name: str, x: int, y: int) -> str:
        return (f'<xdr:{name}><xdr:col>0</xdr:col><xdr:colOff>{x * 9525}</xdr:colOff>'
                f'<xdr:row>{row - 1}</xdr:row><xdr:rowOff>{y * 9525}</xdr:rowOff></xdr:{name}>')

    return (f'<xdr:twoCellAnchor editAs="twoCell">{marker("from", offset_x, offset_y)}'
            f'{marker("to", offset_x + width, offset_y + height)}<xdr:pic>'
            f'<xdr:nvPicPr><xdr:cNvPr id="{row}" name="Vehicle photo, row {row}"/>'
            '<xdr:cNvPicPr><a:picLocks noChangeAspect="1"/></xdr:cNvPicPr></xdr:nvPicPr>'
            f'<xdr:blipFill><a:blip r:embed="rId{row}"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill>'
            '<xdr:spPr><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr>'
            '</xdr:pic><xdr:clientData/></xdr:twoCellAnchor>')


class ReportTooLarge(ValueError):
    pass


def excel_report(rows: list[dict], filters: RegisterFilters, zone: timezone | ZoneInfo,
                 photo_path: Callable[[str], Path | None], *, include_photos: bool = True,
                 prepared_photos: dict | None = None, part_info: tuple | None = None,
                 include_ignored: bool = False) -> bytes:
    available = sum(bool(prepared_photos.get(row["photo_id"])) if prepared_photos is not None else bool(row["photo_id"]) for row in rows)
    if include_photos and available > PHOTO_LIMIT:
        raise ReportTooLarge(f"The selection has photos for more than {PHOTO_LIMIT:,} passages.")
    counts = Counter(row["camera"] for row in rows)
    lower = datetime.fromtimestamp(filters.start_ms / 1000, zone).isoformat(timespec="seconds") if filters.as_of is not None else filters.start or "Any time"
    upper = datetime.fromtimestamp(filters.end_ms / 1000, zone).isoformat(timespec="seconds") if filters.as_of is not None else filters.end or "Any time"
    summary = [("Filter", "Value"), ("Timed search", filters.time_label), ("From (inclusive)", lower),
               ("To (exclusive)" if filters.as_of is not None else "To (inclusive minute)", upper), ("Time zone", str(zone)),
               ("Vehicle Registration", filters.plate or "All registrations"),
               ("Site registration", REGISTRATION_FILTER_LABELS[filters.registration]),
               ("Camera", selection_label(filters.camera, CAMERA_NAMES)),
               ("Passages", len(rows)), ("Embedded photos", "Included" if include_photos else "Omitted"),
               ("Ignored reads", "Included" if include_ignored else "Excluded"),
               ("Archive scope", "Live and matching quarterly archives"),
               ("Device capture time", "Earliest device capture in this passage; search uses this time."),
               ("Server received time", "First packet stored by PlateLog for this passage; not network arrival time."),
               (), ("Camera", "Passages"),
               *((CAMERA_NAMES.get(camera, camera), count) for camera, count in sorted(counts.items()))]
    if part_info:
        index, count, total_rows = part_info
        summary[1:1] = [("Workbook part", f"{index} of {count}"), ("Passages across all parts", total_rows)]
    passages = [("Image", "Vehicle Registration", "Device capture time", "Server received time", "Camera", "Direction", "Make", "Model", "Colour", "Photos", "Site status", "Status at read", "Name", "PSF #", "Ignored", "Ignore reason", "View")]
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        anchors = []
        image_links = []
        image_rows = set()
        image_bytes = 0
        for number, row in enumerate(rows, 2):
            capture = datetime.fromtimestamp(row["capture_ms"] / 1000, zone)
            received = row.get("server_received_ms")
            received = datetime.fromtimestamp(received / 1000, zone).isoformat(timespec="seconds") if received is not None else ""
            image_label = "Image expired" if row.get("photo_expired") else "No image"
            if not include_photos:
                image_label = ""
            elif row["photo_id"]:
                if prepared_photos is not None:
                    photo = prepared_photos.get(row["photo_id"])
                else:
                    path = photo_path(row["photo_id"])
                    try:
                        photo = export_thumbnail(path) if path else None
                    except (OSError, Image.DecompressionBombError):
                        photo = None
                image_label = "Image unavailable"
                if photo:
                    data, width, height = photo
                    image_bytes += len(data)
                    if image_bytes > PHOTO_BUDGET:
                        raise ReportTooLarge(f"The combined thumbnails exceed {PHOTO_BUDGET // (1024 * 1024)} MiB.")
                    archive.writestr(f"xl/media/vehicle-{number}.jpg", data)
                    anchors.append(drawing_anchor(number, width, height))
                    image_links.append(f'<Relationship Id="rId{number}" Type="{OFFICE_REL}/image" Target="../media/vehicle-{number}.jpg"/>')
                    image_rows.add(number)
                    image_label = ""
            passages.append((image_label, row["plate"], capture.isoformat(timespec="seconds"), received,
                             CAMERA_NAMES.get(row["camera"], row["camera"]), row["direction"].title(),
                             row["make"], row["model"], row["colour"], row["images"],
                             STATUS_LABELS.get(row.get("site_status"), "Site Unregistered"),
                             STATUS_LABELS.get(row.get("site_status_at_read"), "Unknown"),
                             *team_report_identity(row),
                             "Yes" if row.get("ignored") else "No", row.get("ignored_reason", ""),
                             (row.get("vehicle_view") or "unknown").title()))

        types = ['<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>']
        if anchors:
            types.extend(('<Default Extension="jpg" ContentType="image/jpeg"/>',
                          '<Override PartName="/xl/drawings/drawing1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>'))
            archive.writestr("xl/worksheets/_rels/sheet2.xml.rels",
                             f'<Relationships xmlns="{RELATIONSHIPS}"><Relationship Id="rId1" Type="{OFFICE_REL}/drawing" Target="../drawings/drawing1.xml"/></Relationships>')
            archive.writestr("xl/drawings/_rels/drawing1.xml.rels", f'<Relationships xmlns="{RELATIONSHIPS}">{"".join(image_links)}</Relationships>')
            archive.writestr("xl/drawings/drawing1.xml", f'<xdr:wsDr xmlns:xdr="{DRAWING}" xmlns:a="{DRAWING_MAIN}" xmlns:r="{OFFICE_REL}">{"".join(anchors)}</xdr:wsDr>')
        entries = []
        links = []
        for index, (name, data) in enumerate((("Summary", summary), ("Passages", passages)), 1):
            path = f"worksheets/sheet{index}.xml"
            types.append(f'<Override PartName="/xl/{path}" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
            entries.append(f'<sheet name="{name}" sheetId="{index}" r:id="rId{index}"/>')
            links.append(f'<Relationship Id="rId{index}" Type="{OFFICE_REL}/worksheet" Target="{path}"/>')
            archive.writestr(f"xl/{path}", worksheet(data, image_rows if index == 2 else None))
        archive.writestr("[Content_Types].xml", f'<Types xmlns="{OOXML}package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>{"".join(types)}</Types>')
        archive.writestr("_rels/.rels", f'<Relationships xmlns="{RELATIONSHIPS}"><Relationship Id="rId1" Type="{OFFICE_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        archive.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{RELATIONSHIPS}">{"".join(links)}</Relationships>')
        archive.writestr("xl/workbook.xml", f'<workbook xmlns="{OOXML}spreadsheetml/2006/main" xmlns:r="{OFFICE_REL}"><sheets>{"".join(entries)}</sheets></workbook>')
    return output.getvalue()


def timestamp(value: int, zone=timezone.utc) -> str:
    return format_timestamp(value, zone)


def page(title: str, content: str, *, show_admin: bool = True, header_extra: str = "", recovery_hold: bool = False,
         account_menu: str = "") -> str:
    if recovery_hold:
        content = ('<section class="recovery-hold" role="alert"><strong>Recovery hold is active.</strong> '
                   'Camera intake and automated actions are held for recovery checks. IT must explicitly resume normal operation.</section>' + content)
    tab = "admin" if title in {"Admin", "Alarm rules", "Skipped entries", "Duplicate registrations"} else "search" if title == "Search" else "register"
    register_current = ' aria-current="page"' if tab == "register" else ""
    search_current = ' aria-current="page"' if tab == "search" else ""
    admin_current = ' aria-current="page"' if tab == "admin" else ""
    admin_link = f'<a href="/admin"{admin_current}>Admin</a>' if show_admin else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{escape(title)} | PlateLog</title><link rel="icon" type="image/png" href="/brand-mark.png"><link rel="stylesheet" href="/app.css"><script defer src="/app.js"></script>
    <script defer src="/audible.js"></script><script defer src="/admin.js"></script></head>
    <body{' class="admin-page"' if tab == 'admin' else ' class="plate-log-page"' if title in {'Plate log', 'Live', 'Search'} else ''}><main><header><div class="header-top"><div><h1 class="platelog-brand creator-hover"><img class="brand-logo" src="/brand-mark.png" width="44" height="44" alt="">PlateLog<span class="creator-tooltip" aria-hidden="true">🧠 by Liam.</span></h1><p>Vehicle passage log</p></div>{header_extra}</div>
    <nav class="tabs" aria-label="PlateLog"><a href="/" class="creator-hover"{register_current}>Live<span class="creator-tooltip" aria-hidden="true">🧠 by Liam.</span></a>
    <a href="/search"{search_current}>Historic Search</a>
    {admin_link}{account_menu}</nav></header>{content}</main></body></html>"""


def register_page(request: Request, title: str, content: str, *, header_extra: str = "") -> str:
    csrf = getattr(request.state, "staff_register_csrf", None)
    account_menu = ""
    if csrf:
        name = escape(getattr(request.state, "staff_account", {}).get("username", "Staff"))
        account_menu = f'''<details class="account-menu"><summary aria-label="Account: {name}">{name}</summary>
            <form method="post" action="/logout"><input type="hidden" name="csrf" value="{escape(csrf)}">
            <button type="submit">Sign out</button></form></details>'''
    return page(title, content, show_admin=not getattr(request.state, "staff_register_csrf", None),
                header_extra=header_extra, recovery_hold=getattr(request.app.state, "recovery_hold", False), account_menu=account_menu)


def signin_page(title: str, content: str, *, heading: str = "Sign in", recovery_hold: bool = False) -> str:
    if recovery_hold:
        content = ('<section class="recovery-hold" role="alert"><strong>Recovery hold is active.</strong> '
                   'Camera intake and automated actions are held for recovery checks. IT must explicitly resume normal operation.</section>' + content)
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>{escape(title)} | PlateLog</title><link rel="icon" type="image/png" href="/brand-mark.png"><link rel="stylesheet" href="/app.css"><script defer src="/admin.js"></script></head>
        <body class="signin-page"><main><section class="signin-card" aria-labelledby="signin-heading">
        <h1 class="signin-brand platelog-brand creator-hover"><img class="brand-logo" src="/brand-mark.png" width="56" height="56" alt="">PlateLog<span class="creator-tooltip" aria-hidden="true">🧠 by Liam.</span></h1>
        <h2 class="signin-heading" id="signin-heading">{escape(heading)}</h2>{content}</section></main></body></html>'''


def record_post_activity(store: Store, request: Request, action: str, outcome: str) -> None:
    account = getattr(request.state, "staff_account", {})
    if account.get("id"):
        post_accounts.record_activity(store, account, action, outcome,
                                      request.client.host if request.client else "")


def set_admin_password(store: Store, password: str) -> None:
    store.set_setting("admin_password", password_verifier(password), "Administrator password set")


def require_form_origin(request: Request) -> None:
    expected = f"{request.url.scheme}://{request.headers.get('host')}"
    if request.headers.get("origin") != expected:
        raise HTTPException(403, "Submit the form from the PlateLog Admin page.")


async def admin_form(request: Request, limit: int = 4096, *, max_fields: int = 8) -> dict[str, str]:
    require_form_origin(request)
    if request.headers.get("content-type", "").partition(";")[0] != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Expected a form submission.")
    try:
        body = await read_limited_body(request, limit)
    except HTTPException as error:
        if error.status_code == 413:
            raise HTTPException(413, "Admin form is too large.") from error
        raise
    try:
        fields = parse_qs(body.decode("ascii"), keep_blank_values=True, max_num_fields=max_fields, errors="strict")
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "Invalid form submission.") from exc
    if any(len(values) != 1 for values in fields.values()):
        raise HTTPException(400, "Duplicate form field.")
    return {name: values[0] for name, values in fields.items()}


@dataclass(frozen=True)
class CameraFormError:
    camera_id: str
    mode: str
    username: str
    message: str
    password_invalid: bool = False


def camera_table(rows: list[Row], selected: str | None, csrf: str = "", *, tester_available: bool = False,
                 production: bool = False, kiosk_settings: dict | None = None,
                 health: dict | None = None, zone: timezone | ZoneInfo = timezone.utc) -> str:
    if not rows:
        return '<p class="muted">No cameras have been added.</p>'
    entries = []
    for row in rows:
        camera_id = escape(row["id"])
        kiosk = (kiosk_settings or {}).get(row["id"], {})
        kiosk_setup = '/admin?' + urlencode({'section': 'axis-cameras', 'camera': row['id']}) + '#regstat-settings'
        kiosk_link = (f'<a href="{regstat.screen_url(row["id"])}" target="_blank" rel="noopener">Open screen</a>'
                      if kiosk.get("enabled") and row["mode"] != "disabled" else '<span class="muted">Off</span>')
        kiosk_cell = f'<td class="camera-regstat">{kiosk_link} · <a href="{escape(kiosk_setup)}" aria-label="REGSTAT settings for {camera_id}">Set up</a></td>'
        if row["id"] == TESTER_CAMERA:
            enabled = row["mode"] != "disabled"
            action = (f'<form method="post" action="/admin/tester/download"><input type="hidden" name="csrf" value="{escape(csrf)}">'
                      '<button type="submit">Download Tester</button></form>') if tester_available and enabled else (
                      '<span class="muted">Enable the commissioning Tester to download</span>' if not enabled else
                      '<span class="muted">HTTPS camera listener required</span>')
            tip = help_tip("commissioning-tester", "Commissioning Tester",
                "Enable only for controlled commissioning. Disabled rejects Tester packets and holds pending Tester alarms; existing passages remain. "
                "Explicitly included Tester events can operate live relay or email rules. Disabling does not undo an action already dispatched.")
            control = (f'<form method="post" action="/admin/tester-settings"><input type="hidden" name="csrf" value="{escape(csrf)}">'
                       f'<label><input type="checkbox" name="enabled" value="yes" {"checked" if enabled else ""}>Enable commissioning Tester</label> {tip}'
                       '<button class="secondary" type="submit">Save Tester setting</button></form>')
            entries.append(f'''<tr><th scope="row">{TESTER_NAME}</th><td class="camera-post-path"><code>/api/axis/{TESTER_CAMERA}/events</code></td>
                <td>{'Enabled' if enabled else 'Disabled'} · commissioning only</td><td>Paired automatically</td>
                <td class="muted">Commissioning only</td>{kiosk_cell}<td class="camera-tester-actions">{control}{action}</td></tr>''')
            continue
        camera_url = urlencode({"section": "axis-cameras", "camera": row["id"]})
        mode = row["mode"]
        username = escape(row["username"]) if mode == "basic" and row["username"] else "—"
        active = " data-selected" if row["id"] == selected else ""
        authentication = "No credentials · not permitted" if production and mode == "none" else CAMERA_AUTH_LABELS[mode]
        camera_state = (health or {}).get(row["id"], {})
        contact = format_timestamp(camera_state.get("contact_ms"), zone, fallback="None recorded")
        passage = format_timestamp(camera_state.get("passage_ms"), zone, fallback="None recorded")
        health_class = "camera-health-warning" if camera_state.get("overdue") else "muted"
        entries.append(f'''<tr{active}><th scope="row">{camera_id}</th>
            <td class="camera-post-path"><code>/api/axis/{camera_id}/events</code></td><td>{authentication}</td>
            <td>{username}</td><td><div class="camera-health-date">Last contact: {escape(contact)}</div>
            <div class="camera-health-date">Last passage: {escape(passage)}</div>
            <small class="{health_class}">{escape(camera_state.get("status", ""))}</small></td>
            {kiosk_cell}<td><a href="/admin?{camera_url}#camera-editor" aria-label="Edit {camera_id}">Edit</a>
            <a class="camera-remove" href="/admin/cameras/remove?{urlencode({'camera': row['id']})}" aria-label="Remove {camera_id}">Remove</a></td></tr>''')
    return f'''<p class="camera-scroll-hint muted">Scroll sideways to see all columns.</p>
        <div class="scroll camera-table" role="region" aria-label="Saved Axis cameras" tabindex="0">
        <table aria-label="Axis cameras"><thead><tr><th scope="col">Camera</th><th scope="col">POST path</th>
        <th scope="col">Authentication</th><th scope="col">Username</th><th scope="col">Camera activity</th>
        <th scope="col">REGSTAT</th><th scope="col">Actions</th></tr></thead>
        <tbody>{"".join(entries)}</tbody></table></div>'''


def camera_form(csrf: str, camera_id: str = "", mode: str = "disabled", username: str = "", *,
                error: CameraFormError | None = None, production: bool = False, silence_minutes: int = 0) -> str:
    if camera_id == TESTER_CAMERA:
        return '<section id="camera-editor"><h4>Commissioning Tester</h4><p>This built-in camera cannot be deleted or reconfigured as a physical camera. Use its commissioning toggle to enable or disable it. Explicitly included Tester events can operate live relay or email rules.</p></section>'
    if error:
        mode, username = error.mode, error.username
    options = "".join(f'<option value="{value}"{" selected" if value == mode else ""}>{label}</option>'
                      for value, label in CAMERA_AUTH_LABELS.items() if not production or value != "none")
    safe_id = escape(camera_id)
    draft_id = escape(error.camera_id) if error else ""
    identity = (f'<input type="hidden" name="camera_id" value="{safe_id}">' if camera_id else
                field("camera-id", "Camera ID", f'<input name="camera_id" value="{draft_id}" maxlength="64" placeholder="entry" required>',
                      "A unique name for this source camera. Use lowercase letters, digits, dashes or underscores. The ID forms part of its POST path."))
    password_id = f"camera-password-saved-{safe_id}" if camera_id else "camera-password-new"
    hint_id = f"{password_id}-hint"
    password_invalid = error is not None and error.password_invalid
    if password_invalid:
        hint = f'<small id="{hint_id}" class="camera-password-error" role="alert">{escape(error.message)}</small>'
    else:
        keep = " Leave blank to keep it for the same username." if camera_id and username else ""
        hint = f'<small id="{hint_id}" class="muted">At least {MIN_PASSWORD_LENGTH} characters.{keep}</small>'
    invalid = ' aria-invalid="true" autofocus' if password_invalid else ""
    alert = f'<p class="camera-password-error" role="alert">{escape(error.message)}</p>' if error and not password_invalid else ""
    title = f"Edit {safe_id}" if camera_id else "Add a camera"
    path = f'<p>POST path <code>/api/axis/{safe_id}/events</code></p>' if camera_id else ""
    auth_help = "Disabled rejects camera events. HTTP Basic requires the camera to send a matching username and password."
    if not production:
        auth_help += " No authentication accepts events from any client that can reach this endpoint."
    auth = field("camera-auth", "POST authentication", f'<select name="mode">{options}</select>', auth_help)
    user = field("camera-user", "Username", f'<input name="username" maxlength="128" autocomplete="off" value="{escape(username)}">',
                 "Enter the same username in the camera's push event settings. Do not use spaces or colons.")
    password_tip = help_tip("camera-password", "Password", "Use at least 14 characters. Set the same password on the source camera. Leave blank to retain the saved password for the same username.")
    silence = field("camera-silence", "Warn after no events (minutes)",
                    f'<input type="number" name="silence_minutes" min="0" max="{camera_health.MAX_SILENCE_MINUTES}" value="{silence_minutes}" required>',
                    "Use 0 to turn off this warning. Set a threshold longer than normal quiet periods. Axis sends vehicle events, so a quiet road can also trigger this warning.")
    return f'''<div id="camera-editor" class="camera-editor"><h4>{title}</h4>{path}{alert}
    <form class="camera-form" method="post" action="/admin/cameras#camera-editor"><input type="hidden" name="csrf" value="{csrf}">
        {identity}{auth}
        <div class="camera-auth-fields">
            {user}<div class="camera-password field"><div class="field-label"><label for="{password_id}">Password</label>{password_tip}</div>
            <input id="{password_id}" type="password" name="password" autocomplete="new-password"
                minlength="{MIN_PASSWORD_LENGTH}" aria-describedby="{hint_id}"{invalid}>
            {hint}</div>
        </div>
        {silence}
        <div class="camera-actions"><button type="submit">{'Save camera' if camera_id else 'Add camera'}</button>
        <a href="/admin?section=axis-cameras">Cancel</a></div></form></div>'''


def csv_schedule_form(store: Store, csrf: str, zone: str, *, draft: dict | None = None,
                      folder_result: str = "") -> str:
    schedule = draft if draft is not None else report_schedule(store)
    stored_status = store.setting("daily_csv_status")
    last = json.loads(stored_status) if stored_status else None
    result = "<p>No export has run yet.</p>"
    if last:
        label = "Last export failed" if last["result"] == "error" else "Last successful export"
        result = (f'<p>{label} on {escape(format_timestamp(last["attempted_at"], zone))}. {escape(last["message"])}</p>'
                  f'<p><code>{escape(last["file"])}</code></p>')
    if warning := report_warning(report_schedule(store), last or {}, resolve_zone(zone), datetime.now(timezone.utc)):
        result += f'<p class="folder-result" role="status">{escape(warning)}</p>'
    folder_notice = f'<p class="folder-result" role="status">{escape(folder_result)}</p>' if folder_result else ""
    run_time = field("csv-run", "Run time", f'<input type="time" name="run_time" value="{escape(schedule["run_time"])}" required>',
                     f"The daily export runs in {zone} time and covers the previous local calendar day.")
    folder = field("csv-folder", "Destination folder", f'<input name="folder" value="{escape(schedule["folder"])}" maxlength="1024" spellcheck="false">',
                   "Use a full server path or Windows UNC share. The PlateLog service account needs write access. Test folder writes, reads and removes a temporary file without changing the schedule.", wide=True)
    return f'''<section id="csv-reports"><h3>Scheduled day report</h3>
        <p>Exports the previous calendar day in {escape(zone)}, with a header row and one row per passage.</p>
        <form class="form-grid" method="post" action="/admin/csv-schedule"><input type="hidden" name="csrf" value="{csrf}">
        <label class="enable field-wide"><input type="checkbox" name="enabled" value="yes" {'checked' if schedule['enabled'] else ''}> Enable daily CSV export</label>
        {run_time}{folder}
        <label class="enable field-wide"><input type="checkbox" name="include_ignored" value="yes" {'checked' if schedule.get('include_ignored', False) else ''}>Include ignored reads</label>
        <p class="form-note">Includes device capture and server received times, to seconds with UTC offsets. Ignored reads are excluded unless selected. Files are named <code>platelog-YYYY-MM-DD.csv</code>.</p>
        <div class="form-actions"><button type="submit">Save CSV schedule</button>
        <button class="secondary" type="submit" name="test_folder" value="yes" formaction="/admin/csv-schedule#csv-reports" formnovalidate>Test folder</button></div>
        </form>{folder_notice}{result}</section>'''


def archive_status_view(status: dict, zone: str, *, recovery_hold: bool = False) -> dict:
    """Public job counters only; progress totals describe the current phase."""
    status = status if isinstance(status, dict) else {}
    result = status.get("result", "never")
    result = result if isinstance(result, str) and result in {"never", "running", "written", "error"} else "never"
    success = status.get("last_success")
    if isinstance(success, dict):
        success = success.get("completed_at") or success.get("attempted_at")
    counts = {}
    for key in ("passages", "packets", "photos", "files"):
        value = status.get(key, 0)
        counts[key] = f"{value:,}" if type(value) is int and value >= 0 else "Unavailable"
    progress = status.get("progress") if isinstance(status.get("progress"), dict) else {}
    phase_labels = {"preparing": "Preparing archive job", "recovering": "Checking interrupted archive work",
                    "verifying": "Verifying archived files", "archiving": "Archiving older passages",
                    "complete": "Archive job complete", "error": "Archive job stopped"}
    phase = progress.get("phase")
    phase = phase if isinstance(phase, str) and phase in phase_labels else ("verifying" if result == "running" else "complete" if result == "written" else "error" if result == "error" else "preparing")
    done, total, unit = progress.get("completed"), progress.get("total"), progress.get("unit")
    known = (type(done) is int and done >= 0 and type(total) is int and total > 0 and done <= total
             and isinstance(unit, str) and unit in {"steps", "files", "bytes", "passages"})
    label = phase_labels[phase]
    if known and unit == "bytes":
        detail = f"{done / 1_000_000_000:,.2f} GB of {total / 1_000_000_000:,.2f} GB checked"
    elif known and unit != "steps":
        detail = f"{done:,} of {total:,} {unit}"
    else:
        detail = "Working…" if result == "running" else ""
    message = str(status.get("message") or "No archive has run yet.")
    if recovery_hold and result == "running":
        message = "Recovery hold is active. Archive jobs are paused."
    return {"result": result, "message": message,
            "attempted_at": format_timestamp(status.get("attempted_at"), zone, fallback="None yet"),
            "last_success": format_timestamp(success, zone, fallback="None yet"), "counters": counts,
            "busy": result == "running" and not recovery_hold,
            "progress_visible": not recovery_hold and (result == "running" or bool(progress)),
            "progress": {"phase": phase, "label": label, "detail": detail,
                         "completed": done if known else 0, "total": total if known else None,
                         "show_meter": result == "running" or known,
                         "percent": round(done * 100 / total, 1) if known else None}}


def archive_schedule_form(store: Store, csrf: str, zone: str, *, draft: dict | None = None,
                          folder_result: str = "", recovery_hold: bool = False) -> str:
    schedule = draft if draft is not None else archive_schedule(store)
    status = archive_status(store)
    view = archive_status_view(status, zone, recovery_hold=recovery_hold)
    default_folder = str(store.database.parent / "archives")
    folder_value = schedule.get("folder") or default_folder
    live_days = field("archive-live-days", "Live data window (days)",
        f'<input type="number" name="live_days" min="1" max="3650" value="{escape(str(schedule["live_days"]))}" required>',
        "Default: 90 days. Keep recent passages in Live. Each daily run moves eligible older passages into archive files. Search, vehicle history and exports include those archives automatically. Photo retention is configured separately.")
    run_time = field("archive-run", "Daily archive time",
        f'<input type="time" name="run_time" value="{escape(schedule["run_time"])}" required>',
        f"Default: 02:00 in {zone}. The background worker checks every 30 seconds and can catch up after startup. Moving a passage does not create another vehicle read, sound or alarm.")
    folder = field("archive-folder", "Archive folder",
        f'<input name="folder" value="{escape(folder_value)}" maxlength="1024" spellcheck="false">',
        f"Use a local server folder; UNC/network shares are not supported. Default: {default_folder}. The service account needs read/write access. Changing this destination affects NEW quarters only. Existing quarters, including the current quarter, stay and are appended at their original locations; files are not moved.", wide=True)
    counters = []
    for key, label in (("passages", "Passages"), ("packets", "Packets"), ("photos", "Photo references"),
                       ("files", "Archived files")):
        counters.append(f'<div data-archive-counter="{key}"><dt>{label}</dt><dd>{view["counters"][key]}</dd></div>')
    success = escape(view['last_success'])
    notice = f'<p class="folder-result" role="status">{escape(folder_result)}</p>' if folder_result else ""
    message = escape(view['message'])
    failure = view['result'] == "error"
    saved = archive_schedule(store)
    paused = '<p class="notice" role="status">Archiving is paused. Existing archives remain searchable.</p>' if not saved['enabled'] else ''
    return f'''<section id="archive-settings"><h3>Automatic archiving</h3>
        <p>When enabled, the job runs daily. Calendar quarters determine which archive file stores each older read.</p>{paused}
        <ol class="archive-explainer" aria-label="How archiving works">
        <li><strong>Keep recent reads live</strong><span>The most recent {saved['live_days']} days stay in Live.</span></li>
        <li><strong>Move older reads daily</strong><span>When enabled, at {escape(saved['run_time'])} in {escape(zone)}, move eligible reads older than {saved['live_days']} days.</span></li>
        <li><strong>Search all retained reads</strong><span>Older reads are grouped into Q1–Q4 files. Search, vehicle history and exports include them automatically.</span></li></ol>
        <p>Archives are retained indefinitely. Photos have their own expiry setting in <a href="/admin?section=retention">Data &amp; retention</a>.</p>
        <form class="form-grid" method="post" action="/admin/archives"><input type="hidden" name="csrf" value="{escape(csrf)}">
        <label class="enable field-wide"><input type="checkbox" name="enabled" value="yes" {'checked' if schedule['enabled'] else ''}>Enable automatic archiving</label>
        {live_days}{run_time}{folder}<p class="form-note">The summary above shows the saved settings. Archived files are grouped by UTC calendar quarter: January–March, April–June, July–September and October–December. Disabling archiving pauses moves; it does not delete passages or hide existing archives. Photo expiry remains independent.</p>
        <div class="form-actions"><button type="submit">Save archive settings</button>
        <button class="secondary" type="submit" name="test_folder" value="yes" formnovalidate>Test folder</button></div></form>{notice}</section>
        <section data-archive-status data-result="{escape(view['result'])}"><h3>Archive status {help_tip('archive-progress', 'Archive progress', 'Progress shows the current phase: checking existing archived files, then moving older passages. Counts may grow if more eligible reads arrive. Status updates automatically.')}</h3>
        <p class="notice{' error' if failure else ''}" data-archive-message role="{'alert' if failure else 'status'}">{message}</p>
        <div class="archive-job-progress" data-archive-progress{' hidden' if not view['progress_visible'] else ''}>
        <label for="archive-job-progress" data-archive-progress-label>{escape(view['progress']['label'])}</label>
        <progress id="archive-job-progress" aria-describedby="archive-progress-detail" max="100"{' hidden' if not view['progress']['show_meter'] else ''}{' value="' + str(view['progress']['percent']) + '"' if view['progress']['percent'] is not None else ''}></progress>
        <span id="archive-progress-detail" data-archive-progress-detail>{escape(view['progress']['detail'])}</span></div>
        <p>Last attempt: <span data-archive-attempt>{escape(view['attempted_at'])}</span></p>
        <p>Last successful archive: <span data-archive-success>{success}</span></p>
        <h4>Last run</h4><dl class="storage-summary">{''.join(counters)}</dl><p class="form-note">Times shown in {escape(zone)}.</p></section>'''


def backup_status_view(status: dict) -> dict:
    """A small status allowlist: no backup contents, source paths or secrets."""
    result = status.get("result")
    result = result if isinstance(result, str) and result in {"never", "waiting_for_archive", "queued", "running", "verifying", "written", "success", "error", "failed", "skipped"} else "unknown"
    last_success = status.get("last_success")
    if isinstance(last_success, dict):
        last_success = last_success.get("completed_at") or last_success.get("attempted_at")
    verified_name, verified_hash = "None yet", "None yet"
    successful = status if result == "written" else status.get("last_success")
    if isinstance(successful, dict):
        name, digest = successful.get("backup_name"), successful.get("sha256")
        if (isinstance(name, str) and re.fullmatch(r"platelog-full-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{32}\.zip", name)
                and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)):
            verified_name, verified_hash = name, digest
    def count(*names):
        return next((status[name] for name in names if type(status.get(name)) is int and status[name] >= 0), None)
    def size_in_gb(bytes_count):
        if 0 < bytes_count < 10_000_000:
            return "<0.01 GB"
        return f"{bytes_count / 1_000_000_000:,.2f} GB"
    size, files = count("backup_bytes", "completed_bytes", "bytes", "byte_count"), count("files_completed", "files", "file_count")
    total_size, total_files = count("total_bytes"), count("total_files")
    phase = {
        "snapshot": "Preparing recovery snapshot",
        "writing": "Writing backup ZIP",
        "validating": "Verifying backup contents",
        "checksumming": "Calculating ZIP checksum",
        "retention": "Saving verification receipt and applying retention",
    }.get(str(status.get("phase")), "")
    phase_done, phase_total = count("phase_completed_bytes"), count("phase_total_bytes")
    phase_percent = (min(100, phase_done * 100 // phase_total)
                     if phase_done is not None and phase_total else None)
    verified = result == "written"
    size_label = size_in_gb(size) if size is not None else "Unavailable"
    files_label = f"{files:,}" if files is not None else "Unavailable"
    if result in {"queued", "running", "verifying"}:
        if size is not None and total_size is not None and total_size > 0:
            size_label += f" of {size_in_gb(total_size)}"
        if files is not None and total_files is not None and total_files > 0:
            files_label += f" of {total_files:,}"
    return {"result": result,
            "message": str(status.get("message") or "No full backup has run yet."),
            "attempted_at": str(status.get("started_at") or status.get("requested_at") or "None yet"),
            "last_success": str(last_success or "None yet"),
            "size_label": size_label, "files_label": files_label,
            "backup_name": verified_name, "sha256": verified_hash,
            "phase_label": phase, "phase_percent": phase_percent,
            "progress_at": str(status.get("progress_at") or ""),
            "verification_label": "Passed" if verified else "Not completed"}


def backup_schedule_form(store: Store, csrf: str, zone: str, recovery_config: RecoveryProfile | None,
                         *, draft: dict | None = None, folder_result: str = "", recovery_hold: bool = False,
                         recovery_error: str | None = None) -> str:
    schedule = draft if draft is not None else backup_schedule(store)
    status = backup_status_view(backup_status(store))
    for key in ("attempted_at", "last_success", "progress_at"):
        status[key] = format_timestamp(status[key], zone, fallback="None yet")
    available = recovery_available(store, recovery_config)
    if recovery_error:
        available = {"available": False, "message": recovery_error}
    interval = field("backup-interval", "Backup interval (days)",
        f'<input type="number" name="interval_days" min="1" max="365" value="{escape(str(schedule["interval_days"]))}" required>',
        "The default is 30 days. Enter 1 for daily backups or 7 for weekly backups.")
    run_time = field("backup-run", "Scheduled run time",
        f'<input type="time" name="run_time" value="{escape(str(schedule["run_time"]))}" required>',
        f"The default run time is 03:00 in {zone}. If nightly archiving is enabled, a scheduled backup waits for a successful archive on the day it runs.")
    keep = field("backup-keep", "Keep successful backups",
        f'<input type="number" name="keep_count" min="1" max="365" value="{escape(str(schedule["keep_count"]))}" required>',
        "The default is 7. Keep 1–365 verified full backups in the current destination. PlateLog checks for older eligible copies after verifying a new backup.")
    folder = field("backup-folder", "Destination folder",
        f'<input name="folder" value="{escape(str(schedule.get("folder") or ""))}" maxlength="1024" spellcheck="false">',
        "Enter an approved full server path or supported Windows UNC share. The PlateLog service identity needs permission to write, read and remove files. Test folder uses that identity and does not save settings. Store recovery copies separately from the live data and restrict access to administrators.", wide=True)
    busy = status["result"] in {"queued", "running", "verifying"}
    disabled = " disabled" if not available["available"] or busy or recovery_hold or not backup_schedule(store).get("folder") else ""
    warning = (f'<p class="notice error" role="alert">Full backup unavailable. {escape(str(available["message"]))}</p>'
               if not available["available"] else '')
    hold = '<p class="notice" role="status">Recovery hold is active. Backup jobs and other background actions are paused.</p>' if recovery_hold else ''
    notice = f'<p class="folder-result" role="status">{escape(folder_result)}</p>' if folder_result else ''
    percent = status["phase_percent"]
    meter_value = f' value="{percent}"' if percent is not None else ''
    has_receipt = status["sha256"] != "None yet"
    return f'''<section id="backup-settings"><h3>Full recovery backups</h3>
        <p>Each run creates one complete ZIP with the database, retained photos, quarterly archives, application files and protected recovery configuration. PlateLog reads the ZIP back to verify it before marking the run successful.</p>
        <p class="notice">Backups contain vehicle and person data, credentials and TLS private keys. ZIPs are not encrypted by PlateLog. Use approved restricted storage; do not send these files as diagnostics or publish them.</p>{warning}{hold}
        <form class="form-grid" method="post" action="/admin/backups"><input type="hidden" name="csrf" value="{escape(csrf)}">
        <label class="enable field-wide"><input type="checkbox" name="enabled" value="yes" {'checked' if schedule['enabled'] else ''}>Enable scheduled full backups</label>
        {interval}{run_time}{keep}{folder}<p class="form-note">Scheduling starts off. Configure and test a destination before enabling it. Back up now uses the saved settings; save changes first.</p>
        <div class="form-actions"><button type="submit">Save backup settings</button>
        <button class="secondary" type="submit" name="test_folder" value="yes" formnovalidate>Test folder</button></div></form>{notice}
        <form method="post" action="/admin/backups/run"><input type="hidden" name="csrf" value="{escape(csrf)}">
        <button type="submit" data-backup-now{disabled}>Back up now</button>
        {help_tip("backup-now", "Back up now", "Queues one full backup using the SAVED destination and retention settings. The application stays available. Leave the service running and watch the status below; this page does not download backup contents.")}</form></section>
        <section data-backup-status data-result="{escape(status['result'])}"><h3>Backup status</h3>
        <p class="notice{' error' if status['result'] in {'error', 'failed'} else ''}" role="{'alert' if status['result'] in {'error', 'failed'} else 'status'}" data-backup-message>{escape(status['message'])}</p>
        <div class="archive-job-progress" data-backup-progress{' hidden' if not busy else ''}>
        <label for="backup-job-progress" data-backup-phase>{escape(status['phase_label'] or 'Backup queued or running')}</label>
        <progress id="backup-job-progress" max="100" data-backup-meter{meter_value}></progress>
        <span>Last progress recorded: <span data-backup-progress-at>{escape(status['progress_at'])}</span></span></div>
        <dl class="storage-summary"><div><dt>Last attempt</dt><dd data-backup-attempt>{escape(status['attempted_at'])}</dd></div>
        <div><dt>Last successful backup</dt><dd data-backup-success>{escape(status['last_success'])}</dd></div>
        <div><dt>Backup size</dt><dd data-backup-size>{escape(status['size_label'])}</dd></div>
        <div><dt>Files</dt><dd data-backup-files>{escape(status['files_label'])}</dd></div>
        <div><dt>Current job verification</dt><dd data-backup-verification>{escape(status['verification_label'])}</dd></div></dl>
        <p>Last verified file: <code class="backup-file-reference" data-backup-name>{escape(status['backup_name'])}</code></p>
        <p>SHA-256: <code class="backup-file-reference" data-backup-sha256>{escape(status['sha256'])}</code></p>
        </section>
        <section id="backup-restore"><h3>Restore a backup</h3>
        <p>Save the checksum below and copy the matching ZIP from protected backup storage. Keep the checksum separately so you can verify the ZIP after transferring it.</p>
        <p><a href="/admin/backups/restore-checksum" data-backup-restore-checksum{' hidden' if not has_receipt else ''}>Download latest verified checksum</a>
        <span data-backup-no-checksum{' hidden' if has_receipt else ''}>The checksum becomes available after the first verified backup.</span></p>
        <h4>Upload to this server for restore</h4>
        <p>Use this on the destination server. The upload verifies the ZIP against the saved checksum and stages it for Windows Setup. For a large ZIP already on this server, open it directly in Windows Setup.</p>
        <form class="form-grid" data-restore-upload>
          <input type="hidden" name="csrf" value="{escape(csrf)}">
          {field("restore-upload-zip", "Backup ZIP", '<input type="file" name="backup" accept=".zip" required>',
                 "Select a full recovery ZIP from protected storage. The ZIP is sent over HTTPS to this PlateLog server.")}
          {field("restore-upload-sha256", "Saved SHA-256", '<input name="sha256" maxlength="64" pattern="[A-Fa-f0-9]{64}" spellcheck="false" autocomplete="off" required>',
                 "Paste the 64-character checksum retained separately for the selected backup.")}
          <div class="form-actions"><button type="submit" data-restore-upload-button>Upload and verify</button>
          <button type="button" class="secondary" data-restore-cancel hidden>Cancel upload</button></div>
          <div class="archive-job-progress field-wide" data-restore-progress hidden>
          <label for="restore-upload-progress">Backup upload</label>
          <progress id="restore-upload-progress" max="100"></progress></div>
        </form>
        <p data-restore-message role="status" aria-live="polite"></p>
        <div data-restore-interrupted hidden>
          <p data-restore-interrupted-message></p>
          <button type="button" class="secondary" data-restore-clear-interrupted hidden>Clear interrupted upload</button>
        </div>
        <div data-restore-staged hidden>
          <p>Verified ZIP on this server: <code class="backup-file-reference" data-restore-path></code></p>
          <p>SHA-256: <code class="backup-file-reference" data-restore-hash></code></p>
          <button type="button" class="secondary" data-restore-discard>Remove staged upload</button>
        </div>
        <p>On the destination server, open Windows Setup and choose <strong>Restore a backup</strong>. Use the staged ZIP or a local copy, supply the saved checksum and choose a new local folder. The recovered installation starts in recovery hold when IT starts it.</p></section>'''


def register_destination(value: str) -> str:
    if len(value) > 2048 or not value.startswith("/") or "\\" in value or any(ord(char) < 32 for char in value):
        return "/"
    try:
        url = urlsplit(value)
    except ValueError:
        return "/"
    if url.netloc or url.scheme or url.fragment or value.startswith("//"):
        return "/"
    if (url.path in {"/", "/search"} or re.fullmatch(r"/passages/[a-f0-9]{32}", url.path)
            or re.fullmatch(r"/REGSTAT/[a-z0-9][a-z0-9_-]{0,63}", url.path)):
        return value
    return "/"


def registered_refresh_form(store: Store, csrf: str, zone: str, *, draft: dict | None = None,
                            notice: str = "") -> str:
    schedule = draft if draft is not None else refresh_schedule(store)
    status = refresh_status(store)
    attempt = status.get("last_attempt", {})
    success = status.get("last_success")

    def run_time(entry: dict) -> str:
        recorded = datetime.fromisoformat(entry["attempted_at"])
        return f'<time datetime="{recorded.isoformat()}">{format_timestamp(recorded, zone)}</time>'

    result = "<p>No successful refresh yet.</p>"
    if success:
        result = (f'<p>Last successful refresh {run_time(success)}. '
                  f'{success["total"]:,} plates · {success["added"]:,} added · {success["removed"]:,} removed.</p>')
        report = success.get("import_report", {})
        if report.get("format") == "cardholders":
            row_note = (f'{report["unauthorised_rows"]:,} No rows included' if "unauthorised_rows" in report else
                        f'Legacy import: {report["excluded_rows"]:,} No rows were excluded by the previous importer')
            result += (f'<p>{row_note} · '
                       f'{report["skipped_entries"]:,} invalid or empty entries skipped · '
                       f'{report["spaces_removed"]:,} entries had spaces removed. '
                       'Check that commas separate different registrations.</p>')
            if report["shared_plates"]:
                result += (f'<p>{report["shared_plates"]:,} plates appear under both Yes and No. '
                           'An authorised Yes entry takes priority.</p>')
            if report["warnings"]:
                warnings = "".join(f'<li>{escape(warning)}</li>' for warning in report["warnings"])
                result += f'<details><summary>First 20 entries for review</summary><ul>{warnings}</ul></details>'
    if attempt.get("error"):
        result += (f'<p>Last refresh failed {run_time(attempt)}. {escape(attempt["error"])} '
                   'The current list was kept.</p>')
    if attempt.get("import_run"):
        result += f'<p><a href="{escape(review_url(attempt["import_run"]))}">View skipped entries for this refresh</a></p>'
    message = f'<p class="notice" role="status">{escape(notice)}</p>' if notice else ""
    source_field = field("refresh-source", "CSV file path", f'<input name="source" value="{escape(schedule["source"])}" maxlength="1024" spellcheck="false">',
                         "A full path on the server or a Windows UNC share readable by the service account. A successful refresh replaces the registered list; a failed refresh keeps the current list.", wide=True)
    time_field = field("refresh-time", "Refresh time", f'<input type="time" name="run_time" value="{escape(schedule["run_time"])}" required>',
                       f"Run once each day in {zone} time. Invalid or empty authorised entries are recorded in Skipped entries.")
    return f'''<section id="registered-refresh"><h4>Scheduled list refresh</h4>
        <p>Replace the vehicle directory once a day from a CSV in {escape(zone)} time.</p>
        <form class="form-grid" method="post" action="/admin/registered-refresh#registered-refresh">
            <input type="hidden" name="csrf" value="{csrf}">
            <label class="enable field-wide"><input type="checkbox" name="enabled" value="yes" {'checked' if schedule["enabled"] else ''}> Enable scheduled refresh</label>
            {source_field}{time_field}<div class="form-actions"><button type="submit">Save refresh schedule</button></div></form>
        {message}{result}</section>'''


def registered_vehicles_form(csrf: str, count: int, refresh: str, directory_counts: dict | None = None,
                             *, view: str = "current", directory: str = "") -> str:
    counts = directory_counts or {"total": count, "registered": count, "offboarded": 0}
    views = {"current": "Current directory", "add": "Add vehicle", "import": "Import list", "schedule": "Scheduled refresh"}
    view = view if view in views else "current"
    navigation = ''.join(f'<a href="/admin?section=registered-vehicles&amp;view={key}"'
                         f'{" aria-current=\"page\"" if key == view else ""}>{label}</a>' for key, label in views.items())
    totals = (f'<p><strong data-registered-count>{counts["total"]:,}</strong> vehicles · '
              f'<span data-directory-status-counts>{counts["registered"]:,} Site Registered · {counts["offboarded"]:,} Offboarded User</span></p>') if view != "current" else ""
    header = f'<section id="registered-vehicles">{totals}<nav class="directory-tabs" aria-label="Vehicle directory">{navigation}</nav>'
    if view == "current":
        return header + directory + '</section>'
    if view == "schedule":
        return header + refresh + '</section>'
    policy = '<p class="form-note">The scheduled file is authoritative. The next successful Replace import removes manually added vehicles that are missing from that file. A failed refresh keeps the current directory.</p>'
    manual = view == "add"
    if manual:
        registration = field("manual-plate", "Vehicle Registration", '<input name="manual_plate" maxlength="128" required spellcheck="false" autocomplete="off">',
                             TERMINOLOGY_HELP["plate"] + " Enter one new registration here; review existing vehicles in Current directory.")
        name = field("manual-name", "Name", '<input name="manual_name" maxlength="200" autocomplete="off">', TERMINOLOGY_HELP["name"] + " Optional.")
        psf = field("manual-psf", "PSF", '<input name="manual_psf" maxlength="80" spellcheck="false" autocomplete="off">', TERMINOLOGY_HELP["psf"] + " Optional.")
        status = field("manual-status", "Site registration", '<select name="manual_status"><option value="Yes">Site Registered</option><option value="No">Offboarded User</option></select>',
                       SITE_REGISTRATION_HELP)
        controls = registration + name + psf + status + '<input type="hidden" name="import_mode" value="add">'
        intro = f'<h4>Add one vehicle</h4><p>Preview a new registration before adding it. <a href="/admin?section=registered-vehicles&amp;view=current">Review existing vehicles</a>.</p>{policy}'
    else:
        source = field("import-source", "Input", '<select name="input_source"><option value="file">Upload file</option><option value="paste">Paste CSV</option></select>',
                       "Upload a CSV or XLSX, or paste CSV text with its header row. Both use the same preview and confirmation.")
        paste = field("paste-csv", "CSV text", '<textarea name="csv_text" rows="8" maxlength="4194304" spellcheck="false" disabled></textarea>',
                      "Include the header row. Use Cardholder Name, PSF #, Vehicle and Cardholder Authorised (Yes or No), or a simple Plate column. " + TERMINOLOGY_HELP["authorised"] + " CSV data is limited to 4 MiB.", wide=True)
        example = '<details><summary>CSV example</summary><pre>Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nExample Driver,001234,ABC123,Yes\nFormer Driver,005678,OLD456,No</pre></details>'
        upload = field("plate-file", "Plate list", '<input type="file" name="plate_file" accept=".csv,.xlsx" required>',
                       "Use CSV or XLSX. Keep registrations and PSF numbers as Text in Excel to preserve leading zeros.")
        mode = field("import-mode", "Import mode", '<select name="import_mode"><option value="replace" selected>Replace entire list</option><option value="add">Add to existing list</option></select>',
                     "Replace removes vehicles absent from this input after confirmation. Add keeps other vehicles, but cardholder rows replace the details of matching registrations. Include every linked person when updating a shared vehicle.")
        controls = source + mode + f'<div class="field-wide" data-input-panel="file">{upload}</div><div class="field-wide" data-input-panel="paste" hidden>{paste}{example}</div>'
        intro = f'''<h4>Import list</h4><p><a href="/admin/registered-vehicles/template.csv">Download CSV template</a> ·
            <a href="/admin/import-review">Skipped entries</a> · <a href="/admin/import-review?view=duplicates">Duplicate registrations</a></p>
            <p>Both Yes and No rows are imported. Yes = Site Registered; No = Offboarded User. Commas separate registrations; spaces are removed.</p>{policy}'''
    return header + f'''{intro}<form class="form-grid" id="vehicle-import" data-input-source="{'manual' if manual else 'file'}" data-csrf="{csrf}" method="post">{controls}
            <div class="form-actions"><button type="submit">{'Preview vehicle' if manual else 'Preview import'}</button></div></form>
        <p data-import-message role="status"></p>
        <div data-import-preview hidden>
            <h4>Review import</h4><p data-import-summary></p><p data-import-notes></p>
            <div class="import-samples"><div>{'Vehicle to add' if manual else 'First 20 input entries'}<ul data-import-sample></ul></div>
                <div hidden>First 20 removals<ul data-import-removals></ul></div>
                <div hidden>First 20 entries for review<ul data-import-warnings></ul></div></div>
            <form data-import-confirm method="post">
                <label class="enable" hidden><input type="checkbox" name="confirm_replace" value="yes">
                Remove all vehicles missing from this input</label>
                <button type="submit">{'Add vehicle' if manual else 'Apply import'}</button></form>
        </div></section>'''


def admin_routes(app: FastAPI, store: Store, persistent: bool, allow_http_admin: bool,
                 restart: Callable[[], None] | None, web_port: int | None,
                 change_web_port: Callable[[int], None] | None, display_zone: timezone | ZoneInfo,
                 camera_port: int | None, camera_online: bool, change_camera_port: Callable[[int], None] | None,
                 pilot_camera_transport: str | None, tester_host: str | None = None,
                 recovery_config: RecoveryProfile | None = None, recovery_hold: bool = False,
                 recovery_error: str | None = None, production: bool = False):
    if production:
        allow_http_admin = False
    sessions: dict[str, tuple[float, str, str]] = {}
    staff_sessions: dict[str, tuple[float, str, str, str, str]] = {}
    login_attempts: list[float] = []
    staff_attempts: dict[str, list[float]] = {}
    password_check = asyncio.Lock()
    import_secret = secrets.token_bytes(32)
    restarting = False
    update_release = update_admin.release_for(recovery_config, store.database.parent) if production else None
    update_upload = asyncio.Lock()

    def transport_ok(request: Request) -> bool:
        return allow_http_admin or request.url.scheme == "https"

    def register_access() -> dict:
        config = store.register_access()
        # Fresh deployments require sign-in; a saved Admin choice remains
        # effective even in production and after named accounts are created.
        if not config["revision"] and (production or pilot_camera_transport is not None):
            config["required"] = True
        return config

    def session_key(request: Request, cookie: str = ADMIN_COOKIE) -> str:
        token = request.cookies.get(cookie, "")
        return hashlib.sha256(token.encode()).hexdigest() if len(token) == 43 else ""

    def credential(request: Request) -> str | None:
        return store.setting("admin_password") if persistent and transport_ok(request) else None

    async def authenticate_admin(request: Request, password: str) -> str | None:
        verifier = credential(request)
        if (verifier and await run_in_threadpool(password_matches, password,
                                                verifier.removeprefix(INITIAL_ADMIN_PREFIX))
                and verifier == credential(request)):
            return verifier
        return None

    def session_csrf(state: tuple[float, str, str] | None, revision: str | None) -> str | None:
        if state and time.monotonic() < state[0] and state[2] == revision:
            return state[1]
        return None

    def admin_csrf(request: Request, *, allow_initial: bool = False) -> str | None:
        state = sessions.get(session_key(request))
        revision = credential(request) if state else None
        if not revision or (not allow_initial and revision.startswith(INITIAL_ADMIN_PREFIX)):
            return None
        return session_csrf(state, revision)

    def initial_admin_session(request: Request) -> bool:
        state = sessions.get(session_key(request))
        revision = credential(request) if state else None
        return bool(revision and revision.startswith(INITIAL_ADMIN_PREFIX) and session_csrf(state, revision))

    def staff_csrf(request: Request, config: dict) -> str | None:
        state = staff_sessions.get(session_key(request, STAFF_COOKIE))
        if not state or not transport_ok(request) or time.monotonic() >= state[0] or initial_admin_session(request):
            return None
        if state[3]:
            account = post_accounts.session_account(store, state[3], state[2])
            if account:
                request.state.staff_account = account
                return state[1]
        elif not post_accounts.account_count(store) and state[2] == config["revision"]:
            request.state.staff_account = {"id": "", "username": "Staff", "role": "operator"}
            return state[1]
        return None

    def authorize_register(request: Request, *, force_login: bool = False) -> None:
        request.state.staff_account = {}
        if persistent and initial_admin_session(request):
            if request.url.path in {"/", "/search"} or request.url.path.startswith(("/passages/", "/REGSTAT/")):
                raise HTTPException(303, headers={"Location": "/admin"})
            raise HTTPException(401, "Set a new administrator password before viewing the plate log.")
        request.state.admin_authenticated = bool(admin_csrf(request)) if persistent else False
        if not persistent:
            if force_login:
                raise HTTPException(503, "Sign-in is not configured for this server.")
            request.state.auth_owner = ("preview",)
            request.state.authentication_valid = lambda: True
            return
        config = register_access()
        if request.state.admin_authenticated:
            request.state.auth_owner = ("administrator", session_key(request))
            request.state.authentication_valid = lambda: bool(admin_csrf(request))
            return
        if csrf := staff_csrf(request, config):
            request.state.staff_register_csrf = csrf
            account = request.state.staff_account
            request.state.auth_owner = ("operator", account["id"], session_key(request, STAFF_COOKIE))
            request.state.authentication_valid = lambda: bool(staff_csrf(request, register_access()))
            return
        if not config["required"] and not force_login:
            request.state.auth_owner = ("public", request.client.host if request.client else "")
            request.state.authentication_valid = lambda: not register_access()["required"]
            return
        if request.url.path in {"/", "/search"} or request.url.path.startswith(("/passages/", "/REGSTAT/")):
            destination = request.url.path
            if request.url.query:
                destination += "?" + request.url.query
            raise HTTPException(303, headers={"Location": "/login?" + urlencode({"next": register_destination(destination)})})
        raise HTTPException(401, "Sign in to view the plate log.")

    def require_register(request: Request) -> None:
        authorize_register(request)

    def sign_in(request: Request, destination: str, cookie: str, active: dict, revision: str,
                account: dict | None = None) -> RedirectResponse:
        now = time.monotonic()
        for key in list(active):
            if active[key][0] <= now or (cookie == ADMIN_COOKIE and active[key][2] != revision):
                del active[key]
        active.pop(session_key(request, cookie), None)
        if len(active) >= 32:
            active.pop(next(iter(active)))
        token = secrets.token_urlsafe(32)
        state = (now + SESSION_SECONDS, secrets.token_urlsafe(32), revision)
        active[hashlib.sha256(token.encode()).hexdigest()] = (
            (*state, account["id"] if account else "", account["username"] if account else "Staff")
            if cookie == STAFF_COOKIE else state)
        response = RedirectResponse(destination, status_code=303)
        response.set_cookie(cookie, token, path="/", httponly=True, samesite="strict",
                            secure=request.url.scheme == "https", max_age=SESSION_SECONDS)
        if cookie == ADMIN_COOKIE:
            response.delete_cookie(cookie, path="/admin", secure=request.url.scheme == "https", httponly=True, samesite="strict")
        return response

    def sign_out(request: Request, destination: str, cookie: str, active: dict) -> RedirectResponse:
        active.pop(session_key(request, cookie), None)
        response = RedirectResponse(destination, status_code=303)
        response.delete_cookie(cookie, path="/", secure=request.url.scheme == "https", httponly=True, samesite="strict")
        return response

    def register_login_page(destination: str, message: str = "", status: int = 200) -> HTMLResponse:
        named = post_accounts.account_count(store)
        legacy_verifier = register_access()["verifier"]
        admin_verifier = store.setting("admin_password") if persistent else None
        if not named and not legacy_verifier and not admin_verifier:
            return HTMLResponse(signin_page("Staff sign-in",
                                     '<p>An administrator needs to create a user account in <a href="/admin">Admin</a>.</p>'), status_code=status)
        notice = f'<p class="signin-notice" role="alert">{escape(message)}</p>' if message else ""
        initial_username = "" if named else "Staff" if legacy_verifier else "admin"
        return HTMLResponse(signin_page("Staff sign-in", f'''{notice}
            <form method="post" action="/login"><input type="hidden" name="next" value="{escape(destination)}">
            <label>Username <input type="text" name="username" value="{initial_username}" maxlength="64" autocomplete="username" autocapitalize="none" spellcheck="false" placeholder="e.g. Main Gate" required></label>
            <label>Password <input type="password" name="password" autocomplete="current-password" required></label>
            <button type="submit">Sign in</button></form>'''), status_code=status)

    @app.get("/login")
    def register_login(request: Request, next: str = "/"):
        destination = register_destination(next)
        kiosk = (regstat.available_settings(store, urlsplit(destination).path.removeprefix("/REGSTAT/"))
                 if destination.startswith("/REGSTAT/") else None)
        kiosk_login = bool(kiosk and kiosk["require_login"])
        config = register_access() if persistent else None
        if initial_admin_session(request):
            return RedirectResponse("/admin", status_code=303)
        if (not config or admin_csrf(request) or staff_csrf(request, config)
                or (not kiosk_login and not config["required"] and not post_accounts.account_count(store) and not store.setting("admin_password"))):
            return RedirectResponse(destination, status_code=303)
        if not transport_ok(request):
            return HTMLResponse(signin_page("Staff sign-in", "<p>This server requires HTTPS for staff sign-in.</p>"), status_code=403)
        return register_login_page(destination)

    @app.post("/login")
    async def register_sign_in(request: Request):
        fields = await admin_form(request, limit=12_288)
        destination = register_destination(fields.get("next", ""))
        config = register_access() if persistent else None
        named = bool(post_accounts.account_count(store)) if config else False
        kiosk = (regstat.available_settings(store, urlsplit(destination).path.removeprefix("/REGSTAT/"))
                 if destination.startswith("/REGSTAT/") else None)
        if not config or (not (kiosk and kiosk["require_login"]) and not config["required"] and not named and not store.setting("admin_password")):
            return RedirectResponse(destination, status_code=303)
        if not transport_ok(request):
            raise HTTPException(403, "Staff sign-in requires HTTPS.")
        supplied_username = fields.get("username", "")
        admin_username = supplied_username.strip().casefold() == "admin"
        if not config["verifier"] and not named and not admin_username and not credential(request):
            return register_login_page(destination, status=403)
        now = time.monotonic()
        if admin_username:
            # Both administrator entry points share one cooldown. Failed post
            # logins must not prevent an administrator from repairing access.
            attempts = login_attempts
        else:
            for key in list(staff_attempts):
                staff_attempts[key][:] = [attempt for attempt in staff_attempts[key] if now - attempt < 300]
                if not staff_attempts[key]:
                    del staff_attempts[key]
            bucket = request.client.host if request.client else "unknown-peer"
            if bucket not in staff_attempts and len(staff_attempts) >= 512:
                bucket = "overflow"
            attempts = staff_attempts.setdefault(bucket, [])
        attempts[:] = [attempt for attempt in attempts if now - attempt < 300]
        if len(attempts) >= 5:
            if not admin_username:
                post_accounts.record_activity(store, None, "sign_in", "denied", request.client.host if request.client else "")
            return register_login_page(destination, "Too many attempts. Try again in five minutes.", 429)
        attempts.append(now)
        account = None
        async with password_check:
            if admin_username:
                verifier = await authenticate_admin(request, fields.get("password", ""))
                accepted = verifier is not None
            elif named or not config["verifier"]:
                account = await run_in_threadpool(post_accounts.authenticate, store, supplied_username, fields.get("password", ""))
                accepted = account is not None
            else:
                accepted = await run_in_threadpool(password_matches, fields.get("password", ""), config["verifier"])
                accepted = (accepted and supplied_username.strip().casefold() in {"", "staff"}
                            and not post_accounts.account_count(store)
                            and config["revision"] == store.register_access()["revision"])
            if not accepted:
                if not admin_username:
                    post_accounts.record_activity(store, None, "sign_in", "failed", request.client.host if request.client else "")
                return register_login_page(destination, "Incorrect username or password.", 401)
            attempts.clear()
        if admin_username:
            return sign_in(request, "/admin" if verifier.startswith(INITIAL_ADMIN_PREFIX) else destination,
                           ADMIN_COOKIE, sessions, verifier)
        post_accounts.record_activity(store, account, "sign_in", "success", request.client.host if request.client else "")
        return sign_in(request, destination, STAFF_COOKIE, staff_sessions,
                       account["revision"] if account else config["revision"], account)

    @app.post("/logout")
    async def register_logout(request: Request):
        fields = await admin_form(request)
        config = register_access() if persistent else None
        csrf = staff_csrf(request, config) if config else None
        if not csrf or not hmac.compare_digest(csrf.encode(), fields.get("csrf", "").encode()):
            raise HTTPException(403, "Reload the plate log before signing out.")
        actor = request.state.staff_account
        post_accounts.record_activity(store, actor if actor.get("id") else None, "sign_out", "success",
                                      request.client.host if request.client else "")
        return sign_out(request, "/", STAFF_COOKIE, staff_sessions)

    def show(content: str, status: int = 200, *, heading: str = "Administrator sign-in") -> HTMLResponse:
        return HTMLResponse(signin_page("Admin", content, heading=heading, recovery_hold=recovery_hold), status_code=status)

    def login_page(message: str = "", status: int = 200) -> HTMLResponse:
        notice = f'<p class="signin-notice" role="alert">{escape(message)}</p>' if message else ""
        return show(notice + '''<form method="post" action="/admin/login">
            <label>Administrator password <input type="password" name="password" autocomplete="current-password" required></label>
            <button type="submit">Sign in</button></form>''', status)

    def password_form(csrf: str) -> str:
        current = field("admin-current", "Current password", '<input type="password" name="current_password" autocomplete="current-password" required>',
                        "Enter the administrator password used for this sign-in.")
        new = field("admin-new", "New password", '<input type="password" name="new_password" autocomplete="new-password" minlength="14" required>',
                    "Use at least 14 characters and no more than 1,024 UTF-8 bytes. Changing the password ends all administrator sessions.")
        confirm = field("admin-confirm", "Confirm new password", '<input type="password" name="confirm_password" autocomplete="new-password" minlength="14" required>')
        return f'''<section><h3>Change administrator password</h3>
            <p>Use at least 14 characters.</p><form class="form-grid" method="post" action="/admin/password">
            <input type="hidden" name="csrf" value="{csrf}">{current}{new}{confirm}
            <div class="form-actions"><button type="submit">Change password</button></div></form></section>'''

    def initial_password_page(csrf: str, message: str = "Choose a new password to unlock Admin.", status: int = 200) -> HTMLResponse:
        return show(f'<p role="status">{escape(message)}</p>{password_form(csrf)}', status, heading="Set administrator password")

    def dashboard(csrf: str, message: str = "", status: int = 200, *, section: str = "axis-cameras",
                  camera_selection: str | None = None, camera_error: CameraFormError | None = None, camera_saved: str = "",
                  csv_draft: dict | None = None, folder_result: str = "",
                  refresh_draft: dict | None = None, refresh_notice: str = "",
                  blacklist_selection: str = "", blacklist_draft: dict | None = None, blacklist_remove: bool = False,
                  ignored_selection: str = "", ignored_draft: dict | None = None, ignored_remove: bool = False,
                  archive_draft: dict | None = None, archive_folder_result: str = "",
                  backup_draft: dict | None = None, backup_folder_result: str = "",
                  account_selection: str = "", account_draft: dict | None = None,
                  activity_query: dict | None = None, directory_view: str = "current",
                  directory_q: str = "", directory_status: str = "", directory_page: int = 1,
                  team_selection: str = "", team_draft: dict | None = None,
                  team_remove: bool = False, team_page: int = 1) -> HTMLResponse:
        if backup_draft is not None or backup_folder_result:
            section = "backups"
        elif archive_draft is not None or archive_folder_result:
            section = "archives"
        elif csv_draft is not None or folder_result:
            section = "csv-reports"
        elif refresh_draft is not None or refresh_notice:
            section = "registered-vehicles"
        elif camera_selection is not None or camera_error or camera_saved:
            section = "axis-cameras"
        section = section if section in SECTIONS and section != "alarms" else "axis-cameras"
        if section == "updates" and update_release is None:
            section = "axis-cameras"
        zone = store.setting("display_timezone") or str(display_zone)
        try:
            activity_zone = ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError):
            activity_zone = display_zone
        activity_data = None
        if section in {"post-accounts", "system"}:
            kind = "accounts" if section == "post-accounts" else "admin"
            try:
                window = admin_activity.resolve_activity_window(activity_query or {}, activity_zone)
                activity_data = admin_activity.activity_page(store, kind,
                    admin_activity.activity_page_number(activity_query or {}), window)
            except (ValueError, HTTPException) as exc:
                message, status = str(exc.detail if isinstance(exc, HTTPException) else exc), 400
                activity_data = admin_activity.ActivityPage(kind, [], 0, 1)
        content, actions = "", ""
        if section == "post-accounts":
            accounts = post_accounts.list_accounts(store)
            selected = next((account for account in accounts if account["id"] == account_selection), None)
            if account_selection and selected is None:
                message, status = "This user account no longer exists. Review the current list.", 404
            activity_url = "/admin?section=post-accounts"
            content = post_accounts_panel(csrf, accounts, activity_data.rows, selected=selected,
                draft=account_draft, zone=activity_zone,
                activity_controls=admin_activity.activity_controls(activity_data, activity_url, query=activity_query),
                activity_pagination=admin_activity.activity_pagination(activity_data, activity_url, query=activity_query))
        elif section == "team-vehicles":
            teams = team_vehicles.list_teams(store)
            selected = None
            if team_selection:
                try:
                    selected = team_vehicles.get_team(store, team_selection)
                except (LookupError, ValueError):
                    if team_draft is None:
                        message, status = "This team no longer exists. Review the current list.", 404
            content = team_vehicles_ui.panel(csrf, teams, selected=selected, draft=team_draft,
                                             removing=team_remove, page=team_page)
            actions = f'<a class="camera-add" href="{team_vehicles_ui.ADMIN_URL}#team-editor">Add team</a>'
        elif section == "blacklisted-vehicles":
            entries = store.blacklist_entries()
            selected = next((entry for entry in entries if entry["id"] == blacklist_selection), None)
            if blacklist_selection and selected is None and blacklist_draft is None:
                message, status = "This blacklist entry no longer exists. Review the current list.", 404
            content = blacklist_panel(csrf, entries, selected=selected, draft=blacklist_draft, removing=blacklist_remove)
            actions = f'<a class="camera-add" href="{BLACKLIST_URL}#blacklist-editor">Add vehicle</a>'
        elif section == "ignored-vehicles":
            entries = store.ignored_entries()
            selected = next((entry for entry in entries if entry["id"] == ignored_selection), None)
            if ignored_selection and selected is None and ignored_draft is None:
                message, status = "This ignored registration no longer exists. Review the current list.", 404
            content = ignored_panel(csrf, entries, selected=selected, draft=ignored_draft, removing=ignored_remove)
            actions = f'<a class="camera-add" href="{IGNORED_URL}#ignored-editor">Add registration</a>'
        elif section == "axis-cameras":
            rows = store.cameras()
            health = camera_health.states(store, time.time_ns() // 1_000_000, listener_online=camera_online)
            if camera_error:
                camera_selection = camera_error.camera_id
            selected = next((row for row in rows if row["id"] == camera_selection), None)
            editor = ""
            if selected is not None:
                editor = camera_form(csrf, selected["id"], selected["mode"], selected["username"], error=camera_error, production=production,
                                     silence_minutes=health.get(selected["id"], {}).get("silence_minutes", 0))
                editor += regstat.admin_controls(selected["id"], csrf, regstat.load_settings(store, selected["id"]),
                    source_revision=(store.setting("camera_revision:" + selected["id"]) or "") if selected["id"] != TESTER_CAMERA else "")
            elif camera_selection == "" or camera_error:
                editor = camera_form(csrf, error=camera_error, production=production)
            message = f"Saved camera {camera_saved}." if camera_saved else message
            listener = f"Camera listener: port {camera_port}." if camera_online else f"Camera listener offline on port {camera_port}."
            if pilot_camera_transport == "off":
                listener = "The Axis camera listener is disabled. Enable it at launch before connecting cameras."
            elif pilot_camera_transport:
                listener = f"Camera listener: {pilot_camera_transport.upper()} on port {camera_port}."
            hint = help_tip("camera-post-path", "Camera POST path", "Combine the server address and camera listener port with the POST path in this table. Configure HTTP POST in AXIS License Plate Verifier. The source camera uses the authentication shown in its row.")
            tester_available = camera_online and pilot_camera_transport == "https"
            production_note = '<p class="form-note">Camera authentication is required. Configure HTTP Basic over HTTPS, or disable the source.</p>' if production else ''
            kiosk_settings = {row["id"]: regstat.load_settings(store, row["id"]) for row in rows}
            content = f'<p>{listener} {hint}</p>{production_note}' + camera_table(
                rows, camera_selection, csrf, tester_available=tester_available, production=production,
                kiosk_settings=kiosk_settings, health=health, zone=zone) + editor
            actions = '<a class="camera-add" href="/admin?section=axis-cameras&amp;camera=#camera-editor">Add camera</a>'
        elif section == "registered-vehicles":
            refresh = registered_refresh_form(store, csrf, zone, draft=refresh_draft, notice=refresh_notice)
            view = "schedule" if refresh_draft is not None or refresh_notice else directory_view
            view = view if view in {"current", "add", "import", "schedule"} else "current"
            try:
                directory = directory_admin.render_directory(store, directory_q, directory_status, directory_page) if view == "current" else ""
            except ValueError as error:
                raise HTTPException(400, str(error)) from error
            content = registered_vehicles_form(csrf, store.registered_count(), refresh, store.directory_counts(), view=view, directory=directory)
        elif section == "audible-alerts":
            content = audible_settings_form(csrf, store.audible_settings())
        elif section == "csv-reports":
            content = csv_schedule_form(store, csrf, zone, draft=csv_draft, folder_result=folder_result)
        elif section == "access":
            access = register_access()
            named = post_accounts.account_count(store)
            note = ('Manage operator usernames and passwords in User accounts.' if named else
                    'The legacy Staff login is available until the first user account is created.')
            staff = ('' if named else field("staff-password", "New staff password", '<input type="password" name="password" minlength="14" autocomplete="new-password">',
                          "Legacy access uses the username Staff. Creating the first user account retires this shared login and its sessions. Leave blank to keep the saved password."))
            required_control = f'<input type="checkbox" name="required" value="yes" {"checked" if access["required"] else ""}>'
            note += " Turning off staff sign-in allows anyone who can reach PlateLog to view the log and use search and exports. User accounts are kept for when sign-in is enabled again. Admin always requires its own sign-in."
            content = f'''<section id="register-access"><h3>Plate log access</h3><form class="form-grid" method="post" action="/admin/register-access">
                <input type="hidden" name="csrf" value="{csrf}">
                <label class="enable field-wide">{required_control}
                Require staff sign-in to view the plate log</label>{staff}<p class="form-note">{note}</p>
                <div class="form-actions"><button type="submit">Save plate log access</button></div></form></section>{password_form(csrf)}'''
        elif section == "archives":
            content = archive_schedule_form(store, csrf, zone, draft=archive_draft, folder_result=archive_folder_result,
                                            recovery_hold=recovery_hold)
        elif section == "backups":
            content = backup_schedule_form(store, csrf, zone, recovery_config, draft=backup_draft,
                                           folder_result=backup_folder_result, recovery_hold=recovery_hold,
                                           recovery_error=recovery_error)
        elif section == "updates":
            backup = backup_status_view(backup_status(store))
            latest = (format_timestamp(backup["last_success"], zone, fallback="None yet")
                      if backup["sha256"] != "None yet" else "None yet")
            content = update_admin.updates_panel(store, csrf, recovery_config, update_release, latest,
                                                 recovery_hold=recovery_hold)
        elif section == "retention":
            retention = store.retention()
            counts, _ = store.admin_overview()
            last = store.setting("retention_last_run")
            storage = ''.join(f'<div><dt>{name}</dt><dd>{value}</dd></div>' for name, value in (
                ("Passages", f'{counts["passages"]:,}'), ("Photos", f'{counts["photos"]:,}'),
                ("Events", f'{counts["packets"]:,}'),
                ('Photo storage' + help_tip('photo-storage-gb', 'Photo storage', 'Stored photo data in gigabytes (GB). One GB is 1,000,000,000 bytes.'),
                 f'{counts["photo_bytes"] / 1_000_000_000:,.2f} GB')))
            photos = field("photo-days", "Keep photos (days)", f'<input type="number" name="photo_days" min="1" max="3650" value="{retention["photo_days"]}" required>',
                           "Default: 90 days; choose 1–3650 days independently of the live passage window. Expired images are permanently removed; their passage metadata remains searchable, including in archives.")
            content = f'''<section><h3>Live database storage</h3><dl class="storage-summary">{storage}</dl>
                <p class="muted">Last cleanup ({escape(zone)}): {timestamp(int(last), zone) if last else 'None yet'}</p></section>
                <section><h3>Automatic photo cleanup</h3><p>Runs at startup and hourly. Passages are preserved; <a href="/admin?section=archives">Archives</a> controls the live window and nightly moves.</p>
                <p>The legacy {retention['passage_days']}-day passage setting is inactive. Pausing archives does not reactivate automatic passage deletion.</p>
                <form class="form-grid" method="post" action="/admin/settings"><input type="hidden" name="csrf" value="{csrf}">
                <input type="hidden" name="passage_days" value="{retention['passage_days']}">
                <label class="enable field-wide"><input type="checkbox" name="enabled" value="yes" {'checked' if retention['enabled'] else ''}>Enable automatic photo cleanup</label>
                {photos}<div class="form-actions"><button type="submit">Save retention settings</button></div></form></section>
                <section class="danger-zone"><h3>Purge expired photos now</h3><p>Permanently removes photos using the saved age limit. Passages and quarterly archives are retained.</p>
                <form method="post" action="/admin/purge"><input type="hidden" name="csrf" value="{csrf}">
                <input type="hidden" name="passage_days" value="{retention['passage_days']}"><input type="hidden" name="photo_days" value="{retention['photo_days']}">
                <label class="enable"><input type="checkbox" name="confirm" value="yes" required>
                Permanently delete photos older than {retention['photo_days']} days; keep passage records and archives</label>
                <button class="danger" type="submit">Purge now</button></form></section>'''
        elif section == "diagnostics":
            choices = ''.join(f'<option value="{key}">{label}</option>' for key, label in DIAGNOSTIC_RANGES.items())
            period = field("diagnostic-days", "History to include", f'<select name="days">{choices}</select>',
                           "Choose a rolling 24, 48 or 72 hours, or all available retained history. Detailed logs keep up to 30 days or 8 MiB. Older Admin, import and alarm outcomes are included where retained. The bundle states what was available and any limits.")
            content = f'''<section><h3>Support bundle</h3><p>Download a ZIP to copy to a USB drive or share for support. Nothing is uploaded automatically.</p>
                <form class="form-grid" method="post" action="/admin/diagnostics/download"><input type="hidden" name="csrf" value="{csrf}">
                {period}<div class="form-actions"><button type="submit">Download diagnostics ZIP</button></div></form>
                <p class="form-note">Includes system versions, safe configuration summaries, job outcomes and structured errors with code locations.
                Excludes passwords, vehicle registrations, photos, raw payloads, email addresses and file paths.</p>
                <p class="muted">Detailed logging starts with this version. Earlier faults may only have a saved job result or Admin activity entry.</p></section>
                <section><h3>If the web page will not start</h3><p>IT can run the standard-library exporter directly from the extracted package folder, without starting PlateLog.</p>
                <pre><code>python -I -B app/platelog/diagnostics.py --data-dir "C:\\ProgramData\\PlateLog\\data" --days 1 --output "C:\\Staging\\platelog-support.zip"</code></pre>
                <p class="muted">Use the active data folder and an unused output filename. The exporter also works if the main database is missing or unreadable.</p></section>'''
        elif section == "system":
            release_version, release_revision = application_identity(Path(__file__).resolve().parents[1])
            timezone_field = field("timezone", "Time zone", timezone_select(zone), TIMEZONE_HELP)
            history_field = field("history-days", "Site Unregistered history (days)",
                                  f'<input type="number" name="days" min="1" max="3650" value="{store.unregistered_history_days()}" required>',
                                  UNREGISTERED_HISTORY_HELP)
            content = '<section><h3>PlateLog version</h3>'
            if release_version:
                content += f'<p>Release version <strong>{escape(release_version)}</strong></p>'
            if release_revision:
                content += f'<p>Build revision <code class="release-revision">{escape(release_revision)}</code></p>'
            else:
                content += '<p>Build revision unavailable.</p>'
            content += f'''</section><section><h3>Display</h3><form class="form-grid" method="post" action="/admin/timezone">
                <input type="hidden" name="csrf" value="{csrf}">{timezone_field}
                <div class="form-actions"><button type="submit">Save time zone</button></div></form>
                <form class="form-grid" method="post" action="/admin/unregistered-history"><input type="hidden" name="csrf" value="{csrf}">
                {history_field}<div class="form-actions"><button type="submit">Save history window</button></div></form>
                <p class="muted">Passage retention is currently {store.retention()['passage_days']} days. Earlier records without a saved classification are shown as unknown.</p></section>
                <section><h3>Listener ports</h3><p>Staff web: <strong>{web_port}</strong> · Camera POST: <strong>{camera_port or 'Disabled'}</strong></p>'''
            for kind, port, change, endpoint, label in (
                    ("staff", web_port, change_web_port, "web-port", "Staff web port"),
                    ("camera", camera_port, change_camera_port, "camera-port", "Camera POST port")):
                if restart and change:
                    port_field = field(f"{kind}-port", label, f'<input type="number" name="port" min="1" max="65535" value="{port or ""}" required>',
                                       "Allow the new TCP port in the firewall before applying it. Staff and camera ports must differ. Changing this restarts PlateLog and ends browser sessions.")
                    content += f'''<form class="form-grid" method="post" action="/admin/{endpoint}"><input type="hidden" name="csrf" value="{csrf}">
                        {port_field}<div class="form-actions"><button type="submit">Save {kind} port and restart</button></div></form>'''
            if not restart:
                content += '<p class="muted">Ports and restart are managed by the server deployment configuration.</p>'
            content += '</section>'
            if restart:
                content += f'''<section><h3>Service</h3><p>Restart interrupts live updates briefly and ends browser sessions.</p>
                    <form method="post" action="/admin/restart"><input type="hidden" name="csrf" value="{csrf}">
                    <label class="enable"><input type="checkbox" name="confirm" value="yes" required>Confirm restart</label>
                    <button class="secondary" type="submit">Restart PlateLog</button></form></section>'''
            activity_url = "/admin?section=system"
            content += ('<section><h3>Recent admin activity</h3>'
                + admin_activity.activity_controls(activity_data, activity_url, query=activity_query)
                + admin_activity.admin_activity_list(activity_data.rows, activity_zone)
                + admin_activity.activity_pagination(activity_data, activity_url, query=activity_query) + '</section>')
        shell = admin_shell(section, content, csrf, message=message, error=status >= 400, actions=actions,
                            show_updates=update_release is not None)
        return HTMLResponse(page("Admin", shell, recovery_hold=recovery_hold), status_code=status)

    @app.get("/admin", response_class=HTMLResponse)
    def admin(request: Request, saved: bool = False, password_changed: bool = False, csv_saved: bool = False,
              access_saved: bool = False, camera: str | None = None, camera_saved: str = "",
              refresh_saved: bool = False, sounds_saved: bool = False, section: str = "",
              blacklist_entry: str = "", blacklist_remove: bool = False, blacklist_saved: bool = False,
              ignored_entry: str = "", ignored_remove: bool = False, ignored_saved: bool = False,
              archives_saved: bool = False, backups_saved: bool = False, backup_queued: bool = False,
              account: str = "", account_saved: bool = False, camera_removed: bool = False,
              view: str = "current", directory_q: str = Query("", max_length=200),
              directory_status: str = "", directory_page: int = 1,
              team: str = Query("", max_length=64), team_remove: bool = False,
              team_saved: bool = False, team_page: int = Query(1, ge=1)):
        if not persistent:
            return show("<p>Admin needs a persistent data directory and a password set on the server.</p>")
        if not transport_ok(request):
            return show("<p>This server requires HTTPS for Admin sign-in.</p>")
        current = credential(request)
        if not current:
            return show("<p>Set an administrator password on the server to enable administrator sign-in.</p>")
        csrf = admin_csrf(request, allow_initial=True)
        if csrf:
            if current.startswith(INITIAL_ADMIN_PREFIX):
                return initial_password_page(csrf)
            message = ("Camera removed. Recorded passes and photos were kept; pending alarm actions were held." if camera_removed else
                       "User account saved." if account_saved else "Plate log access saved." if access_saved else "CSV schedule saved." if csv_saved else
                       "Retention settings saved." if saved else "Sound settings saved." if sounds_saved else
                       "Team vehicles updated." if team_saved else "Blacklist updated." if blacklist_saved else "Ignored registrations updated." if ignored_saved else
                       "Archive settings saved." if archives_saved else "Backup settings saved." if backups_saved else
                       "Full backup queued. The status below updates automatically." if backup_queued else "")
            refresh_notice = "Refresh schedule saved." if refresh_saved else ""
            active = section or ("backups" if backups_saved or backup_queued else "archives" if archives_saved else "access" if access_saved else "csv-reports" if csv_saved else
                                 "retention" if saved else "audible-alerts" if sounds_saved else
                                 "registered-vehicles" if refresh_saved else "axis-cameras")
            return dashboard(csrf, message, section=active, camera_selection=camera, camera_saved=camera_saved,
                             refresh_notice=refresh_notice, blacklist_selection=blacklist_entry, blacklist_remove=blacklist_remove,
                             ignored_selection=ignored_entry, ignored_remove=ignored_remove, account_selection=account,
                             activity_query=request.query_params, directory_view=view, directory_q=directory_q,
                             directory_status=directory_status, directory_page=directory_page,
                             team_selection=team, team_remove=team_remove, team_page=team_page)
        return login_page("Password changed. Sign in with your new password." if password_changed else "")

    @app.post("/admin/login")
    async def login(request: Request):
        verifier = credential(request)
        if not verifier:
            raise HTTPException(403, "Admin sign-in is unavailable on this connection.")
        fields = await admin_form(request)
        now = time.monotonic()
        login_attempts[:] = [attempt for attempt in login_attempts if now - attempt < 300]
        if len(login_attempts) >= 5:
            return login_page("Too many attempts. Try again in five minutes.", 429)
        login_attempts.append(now)
        async with password_check:
            verifier = await authenticate_admin(request, fields.get("password", ""))
            if not verifier:
                return login_page("Incorrect password.", 401)
            login_attempts.clear()
        return sign_in(request, "/admin", ADMIN_COOKIE, sessions, verifier)

    async def authorized_form(request: Request, limit: int = 4096, *, allow_initial: bool = False,
                              max_fields: int = 8) -> tuple[str, dict[str, str]]:
        csrf = admin_csrf(request, allow_initial=allow_initial)
        if not csrf:
            raise HTTPException(403, "Sign in as administrator.")
        fields = await admin_form(request, limit, max_fields=max_fields)
        if not hmac.compare_digest(csrf.encode(), fields.get("csrf", "").encode()):
            raise HTTPException(403, "Reload the Admin page before submitting.")
        return csrf, fields

    @app.post("/admin/updates/stage")
    async def stage_update(request: Request):
        csrf = admin_csrf(request)
        if not csrf:
            raise HTTPException(403, "Sign in as administrator.")
        if not hmac.compare_digest(csrf.encode(), request.headers.get("x-platelog-csrf", "").encode()):
            raise HTTPException(403, "Reload the Admin page before submitting.")
        if update_release is None:
            raise HTTPException(404, "Offline updates are unavailable on this installation.")
        if recovery_hold:
            raise HTTPException(409, "Finish recovery hold before staging an update.")
        if request.headers.get("content-type") != "application/zip":
            raise HTTPException(415, "Upload the approved Windows Server update ZIP.")
        digest = request.headers.get("x-platelog-sha256", "").lower()
        if not re.fullmatch(update_admin.HEX, digest):
            raise HTTPException(400, "Enter the approved 64-character SHA-256 checksum.")
        length = request.headers.get("content-length")
        maximum = update_admin.MAX_UPDATE_ZIP_BYTES
        if length is not None:
            if not length.isascii() or not length.isdecimal():
                raise HTTPException(400, "Invalid Content-Length.")
            if len(length) > 10 or int(length) > maximum:
                raise HTTPException(413, "The update ZIP exceeds 128 MiB.")
        if update_upload.locked():
            raise HTTPException(409, "Another update ZIP is being checked.")
        async with update_upload:
            uploaded = None
            try:
                folder = await run_in_threadpool(update_admin.staging_directory, store.database.parent, create=True)
                size = 0
                with NamedTemporaryFile(dir=folder, prefix=".upload-", delete=False) as output:
                    uploaded = Path(output.name)
                    async with asyncio.timeout(120):
                        async for block in request.stream():
                            size += len(block)
                            if size > maximum:
                                raise HTTPException(413, "The update ZIP exceeds 128 MiB.")
                            await run_in_threadpool(output.write, block)
                if not size:
                    raise HTTPException(400, "Choose a non-empty update ZIP.")
                if admin_csrf(request) != csrf:
                    raise HTTPException(403, "Reload the Admin page before submitting.")
                result = await run_in_threadpool(update_admin.stage_package, uploaded, digest, update_release, folder)
            except TimeoutError as error:
                raise HTTPException(408, "The update ZIP did not arrive within two minutes.") from error
            except (OSError, RecoveryError) as error:
                raise HTTPException(409, "PlateLog could not write to the update staging folder.") from error
            except ValueError as error:
                raise HTTPException(400, str(error)) from error
            finally:
                if uploaded:
                    uploaded.unlink(missing_ok=True)
        if result["status"] == "ready":
            await run_in_threadpool(store.record_admin_activity, "Offline update staged for " + result["target_commit"][:12])
        return JSONResponse(result, status_code=200 if result["status"] == "ready" else 409,
                            headers={"Cache-Control": "no-store"})

    @app.post("/admin/diagnostics/download")
    async def download_diagnostics(request: Request):
        csrf, fields = await authorized_form(request)
        days = fields.get("days", "1")
        if days not in DIAGNOSTIC_RANGES:
            return dashboard(csrf, "Choose 1 day, 2 days, 3 days or all available history.", 400, section="diagnostics")
        if not DOWNLOAD_LOCK.acquire(blocking=False):
            return dashboard(csrf, "Another support bundle is being prepared. Try again shortly.", 429, section="diagnostics")
        try:
            runtime = {"staff_port": web_port, "camera_port": camera_port, "camera_online": camera_online,
                       "mode": "production" if production else "pilot" if pilot_camera_transport is not None else "preview", "https": request.url.scheme == "https",
                       "recovery_hold": recovery_hold, "recovery_registered": recovery_config is not None and not recovery_error}
            data = await run_in_threadpool(build_support_bundle, store.database.parent, days, runtime=runtime)
        except (OSError, ValueError) as exc:
            record_event(store.database.parent, "request.failed", "admin", level="error", error=exc, route="admin")
            return dashboard(csrf, "The support bundle could not be created. Check free space and service permissions, or try a shorter period.", 500, section="diagnostics")
        finally:
            DOWNLOAD_LOCK.release()
        record_event(store.database.parent, "support.download", "admin", days=int(days) if days != "all" else 0, bytes=len(data))
        filename = f'platelog-support-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{days}.zip'
        return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})

    @app.post("/admin/team-vehicles")
    async def save_team_vehicles(request: Request):
        csrf, fields = await authorized_form(request, limit=262_144)
        action = fields.get("action", "")
        identity, revision = fields.get("id", ""), fields.get("revision", "")
        try:
            if action == "save":
                saved = await run_in_threadpool(team_vehicles.save_team, store, fields.get("name", ""),
                    fields.get("plates", ""), team_id=identity, expected_revision=revision)
                identity = saved["id"]
            elif action == "remove-plate":
                await run_in_threadpool(team_vehicles.remove_plate, store, identity, revision, fields.get("plate", ""))
            elif action == "delete":
                if fields.get("confirm") != "yes":
                    raise ValueError("Confirm removal of this team first.")
                await run_in_threadpool(team_vehicles.delete_team, store, identity, revision)
                identity = ""
            else:
                raise ValueError("Choose a team vehicle action.")
        except ValueError as exc:
            draft = {key: fields.get(key, "") for key in ("id", "revision", "name", "plates")} if action == "save" else None
            return dashboard(csrf, str(exc), 409 if isinstance(exc, team_vehicles.TeamChanged) else 400,
                             section="team-vehicles", team_selection=identity, team_draft=draft,
                             team_remove=action == "delete")
        return RedirectResponse(team_vehicles_ui.team_url(identity) + "&team_saved=true", status_code=303)

    @app.post("/admin/blacklist")
    async def save_blacklist(request: Request):
        csrf, fields = await authorized_form(request, limit=8192)
        action = fields.get("action", "")
        entry_id, revision = fields.get("id", ""), fields.get("revision", "")
        try:
            if action == "save":
                if fields.get("enabled", "") not in {"", "yes"}:
                    raise ValueError("Choose whether this blacklist entry is enabled.")
                await run_in_threadpool(store.save_blacklist_entry, fields.get("plate", ""), fields.get("reason", ""),
                                        fields.get("enabled") == "yes", entry_id=entry_id, revision=revision)
            else:
                if action == "remove" and fields.get("confirm") != "yes":
                    raise ValueError("Confirm removal of this blacklist entry first.")
                await run_in_threadpool(store.change_blacklist_entry, entry_id, revision, action)
        except ValueError as exc:
            draft = {key: fields.get(key, "") for key in ("id", "revision", "plate", "reason", "enabled")} if action == "save" else None
            return dashboard(csrf, str(exc), 409 if isinstance(exc, BlacklistChanged) else 400,
                             section="blacklisted-vehicles", blacklist_selection=entry_id,
                             blacklist_draft=draft, blacklist_remove=action == "remove")
        return RedirectResponse(BLACKLIST_URL + "&blacklist_saved=true", status_code=303)

    @app.post("/admin/ignored")
    async def save_ignored(request: Request):
        csrf, fields = await authorized_form(request, limit=8192)
        action = fields.get("action", "")
        entry_id, revision = fields.get("id", ""), fields.get("revision", "")
        try:
            if action == "save":
                if fields.get("enabled", "") not in {"", "yes"}:
                    raise ValueError("Choose whether this ignored registration is enabled.")
                await run_in_threadpool(store.save_ignored_entry, fields.get("plate", ""), fields.get("reason", ""),
                                        fields.get("enabled") == "yes", entry_id=entry_id, expected_revision=revision)
            else:
                if action == "remove" and fields.get("confirm") != "yes":
                    raise ValueError("Confirm removal of this ignored registration first.")
                await run_in_threadpool(store.change_ignored_entry, entry_id, revision, action)
        except ValueError as exc:
            draft = {key: fields.get(key, "") for key in ("id", "revision", "plate", "reason", "enabled")} if action == "save" else None
            return dashboard(csrf, str(exc), 409 if isinstance(exc, IgnoredChanged) else 400,
                             section="ignored-vehicles", ignored_selection=entry_id,
                             ignored_draft=draft, ignored_remove=action == "remove")
        return RedirectResponse(IGNORED_URL + "&ignored_saved=true", status_code=303)

    def alarm_page(csrf: str, selected: str | None, *, draft: dict[str, str] | None = None,
                   message: str = "", status: int = 200, view: str = "rules", smtp_draft: dict | None = None,
                   activity_query: dict | None = None) -> HTMLResponse:
        cameras = [camera for camera in store.cameras() if camera["id"] != TESTER_CAMERA]
        rules, _ = store.alarm_overview()
        stored_zone = store.setting("display_timezone")
        zone = ZoneInfo(stored_zone) if stored_zone else display_zone
        add = ('<a class="camera-add" href="/admin/alarms?camera=#alarm-editor">Add rule</a>'
               if view != "smtp" and rules and len(rules) < len(cameras) + 2 else "")
        content = f'''<nav class="subtabs" aria-label="Alarm settings">
            <a href="/admin/alarms"{' aria-current="page"' if view != 'smtp' else ''}>Rules</a>
            <a href="/admin/alarms?view=smtp"{' aria-current="page"' if view == 'smtp' else ''}>Email delivery (SMTP)</a></nav>'''
        if view == "smtp":
            content += smtp_form(csrf, smtp_draft if smtp_draft is not None else store.smtp_settings())
        else:
            content += alarm_table(csrf, cameras, rules, selected, draft)
            try:
                window = admin_activity.resolve_activity_window(activity_query or {}, zone)
                recent = admin_activity.activity_page(store, "deliveries",
                    admin_activity.activity_page_number(activity_query or {}), window)
            except (ValueError, HTTPException) as exc:
                message, status = str(exc.detail if isinstance(exc, HTTPException) else exc), 400
                recent = admin_activity.ActivityPage("deliveries", [], 0, 1)
            content += ('<section><h3>Recent delivery activity</h3>'
                + admin_activity.activity_controls(recent, "/admin/alarms", query=activity_query)
                + alarm_activity(recent.rows, zone,
                    pagination=admin_activity.activity_pagination(recent, "/admin/alarms", query=activity_query)) + '</section>')
        shell = admin_shell("alarms", content, csrf, message=message, error=status >= 400, actions=add,
                            show_updates=update_release is not None)
        return HTMLResponse(page("Alarm rules", shell), status_code=status)

    @app.get("/admin/alarms", response_class=HTMLResponse)
    def alarms(request: Request, camera: str | None = None, saved: bool = False, view: str = "rules", smtp_saved: bool = False):
        csrf = admin_csrf(request)
        if not csrf:
            return RedirectResponse("/admin", status_code=303)
        return alarm_page(csrf, camera, view=view, activity_query=request.query_params,
                          message="SMTP settings saved." if smtp_saved else "Alarm rule saved." if saved else "")

    @app.post("/admin/alarms")
    async def save_alarm(request: Request):
        csrf, fields = await authorized_form(request, limit=12_288, max_fields=12)
        password = fields.pop("password", "")
        camera = fields.get("camera", "")
        original_camera = fields.get("original_camera")
        try:
            validate_vapix_password(password)
            rule = parse_rule(fields)
            await run_in_threadpool(store.save_alarm_rule, camera, rule, original_camera=original_camera, password=password)
        except ValueError as exc:
            if "@" in fields.get("command", ""):
                fields["command"] = ""
            if not fields.get("secret_name", "").strip().startswith(SECRET_PREFIX):
                fields["secret_name"] = ""
            return alarm_page(csrf, original_camera if original_camera is not None else camera,
                              draft=fields, message=str(exc), status=400)
        return RedirectResponse("/admin/alarms?" + urlencode({"camera": camera, "saved": "true"}) + "#alarm-editor",
                                status_code=303)

    @app.post("/admin/smtp")
    async def save_smtp(request: Request):
        csrf, fields = await authorized_form(request, limit=8192)
        try:
            config = parse_smtp_settings(fields)
        except ValueError as exc:
            draft = {**DEFAULT_SMTP, **{key: fields[key] for key in DEFAULT_SMTP if key in fields}}
            if not draft["secret_name"].startswith(SMTP_SECRET_PREFIX):
                draft["secret_name"] = ""
            return alarm_page(csrf, None, view="smtp", smtp_draft=draft, message=str(exc), status=400)
        if fields.get("test_connection") == "yes":
            result, detail = await run_in_threadpool(test_smtp_connection, config, data_dir=store.database.parent)
            record_event(store.database.parent, "smtp.test", "admin", outcome=result, security=config["security"],
                         level="info" if result == "accepted" else "warning")
            return alarm_page(csrf, None, view="smtp", smtp_draft=config, message=detail,
                              status=200 if result == "accepted" else 400)
        await run_in_threadpool(store.save_smtp_settings, config)
        return RedirectResponse("/admin/alarms?view=smtp&smtp_saved=true", status_code=303)

    @app.get("/admin/registered-vehicles/template.csv")
    def registration_template(request: Request):
        if not admin_csrf(request):
            raise HTTPException(403, "Sign in as administrator.")
        return Response("Cardholder Name,PSF #,Vehicle,Cardholder Authorised\r\n", media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="platelog-registered-plates.csv"'})

    @app.get("/admin/import-review", response_class=HTMLResponse)
    def registration_review(request: Request, run: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
                            number: int = Query(1, alias="page", ge=1),
                            view: str = Query("skipped", pattern=r"^(skipped|duplicates)$")):
        csrf = admin_csrf(request)
        if not csrf:
            return RedirectResponse("/admin", status_code=303)
        saved_zone = store.setting("display_timezone")
        zone = ZoneInfo(saved_zone) if saved_zone else display_zone
        try:
            content = review_content(store, run, number, zone, view)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        title = "Duplicate registrations" if view == "duplicates" else "Skipped entries"
        description = "Review repeated registrations and their linked cardholders." if view == "duplicates" else "Review entries that could not be added to the registered list."
        shell = admin_shell("registered-vehicles", content, csrf, heading=title,
                            description=description,
                            actions='<a href="/admin?section=registered-vehicles">Back to list</a>',
                            show_updates=update_release is not None)
        return HTMLResponse(page(title, shell))

    @app.get("/admin/import-review/{run_id}/skipped.csv")
    def registration_review_csv(request: Request, run_id: str):
        if not admin_csrf(request):
            raise HTTPException(403, "Sign in as administrator.")
        if not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise HTTPException(404, "Import not found.")
        try:
            content = skipped_csv(store, run_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return Response(content, media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="platelog-skipped-{run_id}.csv"'})

    @app.get("/admin/registered-directory", response_class=HTMLResponse)
    def current_vehicle_directory(request: Request, q: str = Query("", max_length=200), status: str = "", page: int = 1):
        if not admin_csrf(request):
            raise HTTPException(403, "Sign in as administrator.")
        try:
            return HTMLResponse(directory_admin.render_directory(store, q, status, page))
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.post("/admin/registered-vehicles/{action}")
    async def import_registrations(request: Request, action: str, mode: str, file_type: str = Query(alias="format"),
                                   filename: str = Query("Manual upload", max_length=255), input_source: str = "file"):
        require_form_origin(request)
        csrf = admin_csrf(request)
        if not csrf:
            raise HTTPException(403, "Sign in as administrator.")
        if not hmac.compare_digest(csrf.encode(), request.headers.get("X-CSRF-Token", "").encode()):
            raise HTTPException(403, "Reload the Admin page before submitting.")
        if (action not in {"preview", "apply"} or mode not in {"add", "replace"} or file_type not in {"csv", "xlsx"}
                or input_source not in {"file", "paste", "manual"}):
            raise HTTPException(400, "Choose a CSV or .xlsx file and a valid import mode.")
        if input_source == "manual" and (mode != "add" or file_type != "csv"):
            raise HTTPException(400, "Add vehicle accepts one new vehicle in Add mode only.")
        if input_source == "paste" and file_type != "csv":
            raise HTTPException(400, "Pasted text must use CSV format.")
        replacing = mode == "replace"
        applying = action == "apply"
        if applying and replacing and request.headers.get("X-Confirm-Replace") != "yes":
            raise HTTPException(400, "Confirm that plates missing from the file will be removed.")
        try:
            body = await read_limited_body(request, IMPORT_BYTES)
        except HTTPException as error:
            if error.status_code == 413:
                raise HTTPException(413, "Plate lists can be up to 4 MiB. Save large workbooks as CSV.") from error
            raise

        digest = hashlib.sha256(body).hexdigest()

        def signature(revision: str) -> str:
            message = f"{csrf}:{mode}:{file_type}:{input_source}:{digest}:{revision}".encode()
            return hmac.digest(import_secret, message, "sha256").hex()

        expected = None
        if applying:
            receipt = request.headers.get("X-Import-Receipt", "")
            match = re.fullmatch(r"([a-f0-9]{32}|)\.([a-f0-9]{64})", receipt)
            if not match or not hmac.compare_digest(signature(match[1]), match[2]):
                raise HTTPException(409, "Preview this file and import mode before applying.")
            expected = match[1]

        def process_import():
            source = ("Manual entry" if input_source == "manual" else "Pasted CSV" if input_source == "paste" else
                      filename.replace("\\", "/").rsplit("/", 1)[-1] or "Manual upload")
            imported = None
            try:
                imported = parse_plate_import(bytes(body), file_type)
                if input_source == "manual" and (imported.source_format != "cardholders" or imported.rows != 1
                        or len(imported.plates) != 1 or imported.skipped_entries or imported.duplicates):
                    raise ValueError("Add one valid vehicle at a time. Use Import list for multiple vehicles.")
            except ValueError as exc:
                store.record_registration_failure(source, mode, str(exc), getattr(exc, "imported", imported))
                record_event(store.database.parent, "registration.import_failed", "registered_list", level="warning", error=exc)
                raise
            result = store.registration_import(imported.plates, replacing, expected, imported=imported, source=source,
                                               new_only=input_source == "manual")
            if applying:
                record_event(store.database.parent, "registration.import_completed", "registered_list",
                             added=result["added"], removed=result["removed"], total=result["total"], skipped=imported.skipped_entries)
            result["import_report"] = imported.report()
            revision = result.pop("revision")
            if not applying:
                result["receipt"] = f"{revision}.{signature(revision)}"
                result["duplicates"] = imported.duplicates
            return result

        try:
            return await run_in_threadpool(process_import)
        except RegistrationChanged as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/admin/post-accounts")
    async def save_post_account(request: Request):
        csrf, fields = await authorized_form(request, limit=12_288, max_fields=10)
        action = fields.get("action", "")
        identity = fields.get("id", "")
        try:
            if action == "create":
                if fields.get("password", "") != fields.get("confirmation", ""):
                    raise ValueError("The passwords do not match.")
                account = await run_in_threadpool(post_accounts.create_account, store,
                    fields.get("name", ""), fields.get("password", ""), enabled=fields.get("enabled") == "yes")
            elif action == "password":
                if fields.get("password", "") != fields.get("confirmation", ""):
                    raise ValueError("The passwords do not match.")
                account = await run_in_threadpool(post_accounts.reset_password, store, identity,
                    fields.get("revision", ""), fields.get("password", ""))
            elif action == "enabled":
                enabled = fields.get("enabled") == "yes"
                if not enabled and fields.get("confirm") != "yes":
                    raise ValueError("Confirm that this account should be disabled and signed out.")
                account = post_accounts.set_enabled(store, identity, fields.get("revision", ""), enabled)
            elif action == "revoke":
                if fields.get("confirm") != "yes":
                    raise ValueError("Confirm that all sessions for this post should be signed out.")
                account = post_accounts.revoke_sessions(store, identity, fields.get("revision", ""))
            else:
                raise ValueError("Choose a user account action.")
        except ValueError as error:
            return dashboard(csrf, str(error), 409 if isinstance(error, post_accounts.AccountChanged) else 400,
                             section="post-accounts", account_selection=identity, account_draft=fields)
        return RedirectResponse("/admin?" + urlencode({"section": "post-accounts", "account": account["id"], "account_saved": "true"}), status_code=303)

    @app.post("/admin/register-access")
    async def save_register_access(request: Request):
        csrf, fields = await authorized_form(request)
        required = fields.get("required") == "yes"
        password = fields.get("password", "")
        if fields.get("required", "") not in {"", "yes"}:
            return dashboard(csrf, "Choose whether staff sign-in is required.", 400, section="access")
        try:
            verifier = await run_in_threadpool(password_verifier, password) if password else ""
            await run_in_threadpool(store.set_register_access, required, verifier)
        except ValueError as exc:
            return dashboard(csrf, str(exc), 400, section="access")
        return RedirectResponse("/admin?access_saved=true#register-access", status_code=303)

    @app.post("/admin/audible-alerts")
    async def save_audible_alerts(request: Request):
        csrf, fields = await authorized_form(request)
        if any(fields.get(key, "") not in {"", "yes"} for key in ("registered", "unregistered", "blacklisted")):
            return dashboard(csrf, "Choose which vehicle sounds to enable.", 400, section="audible-alerts")
        settings = {key: fields.get(key) == "yes" for key in ("registered", "unregistered")}
        # A previously opened two-channel form must not silently disable the new alert.
        settings["blacklisted"] = fields.get("blacklisted") == "yes" if fields.get("sound_version") == "2" else store.audible_settings()["blacklisted"]
        await run_in_threadpool(store.set_setting, "audible_alerts", json.dumps(settings), "Audible alert settings saved")
        return RedirectResponse("/admin?sounds_saved=true#audible-alerts", status_code=303)

    @app.post("/admin/settings")
    async def save_retention(request: Request):
        csrf, fields = await authorized_form(request)
        try:
            days = {name: int(fields[name]) for name in ("passage_days", "photo_days")}
            if not all(1 <= value <= 3650 for value in days.values()):
                raise ValueError
        except (KeyError, ValueError):
            return dashboard(csrf, "Enter photo retention from 1 to 3650 days.", 400, section="retention")
        enabled = fields.get("enabled") == "yes"
        settings = json.dumps({"enabled": enabled, **days})
        activity = f"Retention saved: {days['photo_days']} days for photos, photo cleanup {'on' if enabled else 'off'}; passages preserved"
        await run_in_threadpool(store.set_setting, "retention", settings, activity)
        return RedirectResponse("/admin?saved=true", status_code=303)


    @app.get("/admin/archives/status")
    def get_archive_status(request: Request):
        if not admin_csrf(request):
            raise HTTPException(403, "Sign in as administrator.")
        zone = store.setting("display_timezone") or str(display_zone)
        return Response(json.dumps({"status": archive_status_view(archive_status(store), zone,
                                                                  recovery_hold=recovery_hold)}),
                        media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.post("/admin/archives")
    async def save_archives(request: Request):
        csrf, fields = await authorized_form(request, limit=16_384)
        enabled = fields.get("enabled") == "yes"
        folder = fields.get("folder", "").strip()
        if folder == str(store.database.parent / "archives"):
            folder = ""  # The displayed default keeps the backend's safe create-on-use behaviour.
        draft = {"enabled": enabled, "live_days": fields.get("live_days", "90"),
                 "run_time": fields.get("run_time", ""), "folder": folder}
        if fields.get("enabled", "") not in {"", "yes"}:
            return dashboard(csrf, "Choose whether nightly archiving is enabled.", 400, archive_draft=draft)
        if fields.get("test_folder") == "yes":
            try:
                await run_in_threadpool(check_archive_folder, store, folder)
            except (ValueError, OSError) as error:
                record_event(store.database.parent, "admin.folder_test", "admin", level="warning", error=error, outcome="failed")
                return dashboard(csrf, status=400, archive_draft=draft, archive_folder_result=str(error))
            record_event(store.database.parent, "admin.folder_test", "admin", outcome="success")
            return dashboard(csrf, archive_draft=draft,
                             archive_folder_result="Archive folder test passed. PlateLog wrote, read and removed a test file; settings were not saved.")
        try:
            live_days = int(draft["live_days"])
            await run_in_threadpool(save_archive_schedule, store, enabled=enabled, live_days=live_days,
                                    run_time=draft["run_time"], folder=folder)
        except (ValueError, OSError) as error:
            return dashboard(csrf, str(error), 400, archive_draft=draft)
        return RedirectResponse("/admin?section=archives&archives_saved=true#archive-settings", status_code=303)

    def backup_recovery() -> dict:
        return ({"available": False, "message": recovery_error} if recovery_error
                else recovery_available(store, recovery_config))

    @app.get("/admin/backups/status")
    async def get_backup_status(request: Request):
        if not admin_csrf(request):
            raise HTTPException(403, "Sign in as administrator.")
        data = {"status": backup_status_view(backup_status(store)), "recovery": backup_recovery(),
                "recovery_hold": recovery_hold, "configured": bool(backup_schedule(store).get("folder"))}
        zone = store.setting("display_timezone") or str(display_zone)
        for key in ("attempted_at", "last_success", "progress_at"):
            data["status"][key + "_display"] = format_timestamp(data["status"][key], zone, fallback="None yet")
        return Response(json.dumps(data), media_type="application/json")

    @app.get("/admin/backups/restore-checksum")
    async def download_restore_checksum(request: Request):
        if not admin_csrf(request):
            raise HTTPException(403, "Sign in as administrator.")
        status = backup_status_view(backup_status(store))
        name, digest = status["backup_name"], status["sha256"]
        if digest == "None yet":
            raise HTTPException(404, "No verified backup checksum is available.")
        return Response(f"{digest}  {name}\r\n", media_type="text/plain",
                        headers={"Content-Disposition": f'attachment; filename="{name}.sha256"',
                                 "Cache-Control": "no-store"})

    def require_restore_admin(request: Request) -> str:
        csrf = admin_csrf(request)
        if not csrf:
            raise HTTPException(403, "Sign in as administrator.")
        if request.url.scheme != "https":
            raise HTTPException(403, "Open PlateLog over HTTPS to stage a recovery backup.")
        return csrf

    @app.get("/admin/backups/restore-inbox")
    async def get_restore_inbox(request: Request):
        require_restore_admin(request)
        try:
            staged = await run_in_threadpool(restore_inbox.staged_restore, store.database.parent)
            interrupted = await run_in_threadpool(restore_inbox.interrupted_upload, store.database.parent)
        except (OSError, RecoveryError, restore_inbox.RestoreUploadError) as error:
            raise HTTPException(409, "PlateLog could not read its private restore inbox.") from error
        data = {"staged": staged}
        if interrupted is not None:
            data["interrupted"] = interrupted
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.post("/admin/backups/restore-inbox/clear-interrupted")
    async def clear_interrupted_restore(request: Request):
        require_restore_admin(request)
        _, fields = await authorized_form(request)
        try:
            removed = await run_in_threadpool(restore_inbox.discard_interrupted, store.database.parent, fields.get("upload_id", ""))
        except restore_inbox.RestoreUploadError as error:
            raise HTTPException(409, str(error)) from error
        except (OSError, RecoveryError) as error:
            raise HTTPException(409, "PlateLog could not clear the interrupted upload.") from error
        if not removed:
            raise HTTPException(409, "The upload changed. Refresh before trying again.")
        await run_in_threadpool(store.record_admin_activity, "Interrupted recovery upload cleared")
        return JSONResponse({"cleared": True}, headers={"Cache-Control": "no-store"})

    @app.post("/admin/backups/restore-inbox")
    async def upload_restore_backup(request: Request):
        csrf = require_restore_admin(request)
        require_form_origin(request)
        if not hmac.compare_digest(csrf.encode(), request.headers.get("x-platelog-csrf", "").encode()):
            raise HTTPException(403, "Reload the Admin page before uploading.")
        if request.headers.get("content-type") != "application/zip":
            raise HTTPException(415, "Choose a full recovery ZIP.")
        digest = request.headers.get("x-platelog-sha256", "").lower()
        if not re.fullmatch(update_admin.HEX, digest):
            raise HTTPException(400, "Enter the saved 64-character SHA-256.")
        length = request.headers.get("content-length", "")
        if not re.fullmatch(r"[0-9]{1,15}", length) or int(length) == 0:
            raise HTTPException(411, "The backup upload must declare a nonzero file size.")
        size = int(length)
        if size > restore_inbox.MAX_UPLOAD_BYTES:
            raise HTTPException(413, "This backup is too large to upload. Use Windows Setup with the original ZIP.")
        try:
            async with contextmanager_in_threadpool(restore_inbox.open_upload(store.database.parent, size, digest)) as upload:
                chunks = request.stream()
                while True:
                    try:
                        async with asyncio.timeout(120):
                            block = await anext(chunks)
                    except StopAsyncIteration:
                        break
                    if block:
                        await run_in_threadpool(upload.write, block)
                if admin_csrf(request) != csrf:
                    raise HTTPException(403, "Your Admin session changed. Sign in again before uploading.")
                staged = await run_in_threadpool(upload.finish)
        except TimeoutError as error:
            raise HTTPException(408, "The upload stopped sending data. Try again or use Windows Setup with a local ZIP.") from error
        except ClientDisconnect as error:
            raise HTTPException(400, "The upload was interrupted.") from error
        except restore_inbox.RestoreInboxBusy as error:
            raise HTTPException(409, str(error)) from error
        except (OSError, RecoveryError) as error:
            raise HTTPException(409, "PlateLog could not write to its private restore inbox.") from error
        except restore_inbox.RestoreUploadError as error:
            raise HTTPException(400, str(error)) from error
        await run_in_threadpool(store.record_admin_activity, "Verified recovery backup staged")
        return JSONResponse({"staged": staged}, headers={"Cache-Control": "no-store"})

    @app.post("/admin/backups/restore-inbox/discard")
    async def discard_restore_backup(request: Request):
        require_restore_admin(request)
        _, fields = await authorized_form(request)
        try:
            await run_in_threadpool(restore_inbox.discard_staged, store.database.parent, fields.get("sha256", ""))
        except restore_inbox.RestoreUploadError as error:
            raise HTTPException(409, str(error)) from error
        except (OSError, RecoveryError) as error:
            raise HTTPException(409, "PlateLog could not remove the staged upload.") from error
        await run_in_threadpool(store.record_admin_activity, "Staged recovery backup removed")
        return JSONResponse({"staged": None}, headers={"Cache-Control": "no-store"})

    @app.post("/admin/backups")
    async def save_backups(request: Request):
        csrf, fields = await authorized_form(request, limit=16_384)
        current = backup_schedule(store)
        draft = {"enabled": fields.get("enabled") == "yes", "run_time": fields.get("run_time", ""),
                 "interval_days": fields.get("interval_days", str(current["interval_days"])),
                 "folder": fields.get("folder", "").strip(), "keep_count": fields.get("keep_count", "7")}
        if fields.get("enabled", "") not in {"", "yes"}:
            return dashboard(csrf, "Choose whether scheduled full backups are enabled.", 400, backup_draft=draft)
        if fields.get("test_folder") == "yes":
            try:
                await run_in_threadpool(check_backup_folder, store, draft["folder"], recovery_config)
            except (ValueError, OSError) as error:
                record_event(store.database.parent, "admin.folder_test", "admin", level="warning", error=error, outcome="failed")
                return dashboard(csrf, status=400, backup_draft=draft, backup_folder_result=str(error))
            return dashboard(csrf, backup_draft=draft, backup_folder_result="Backup folder test passed. PlateLog wrote, read and removed a test file; settings were not saved.")
        if draft["enabled"] and not backup_recovery()["available"]:
            return dashboard(csrf, "Full backup unavailable. " + str(backup_recovery()["message"]), 400, backup_draft=draft)
        try:
            if not re.fullmatch(r"[0-9]{1,3}", draft["interval_days"]):
                raise ValueError("Enter a backup interval between 1 and 365 days.")
            interval_days = int(draft["interval_days"])
            keep_count = int(draft["keep_count"])
            await run_in_threadpool(save_backup_schedule, store, enabled=draft["enabled"], run_time=draft["run_time"],
                                    interval_days=interval_days, folder=draft["folder"], keep_count=keep_count,
                                    recovery_config=recovery_config)
        except (ValueError, OSError) as error:
            return dashboard(csrf, str(error), 400, backup_draft=draft)
        return RedirectResponse("/admin?section=backups&backups_saved=true#backup-settings", status_code=303)

    @app.post("/admin/backups/run")
    async def queue_backup(request: Request):
        csrf, _ = await authorized_form(request)
        if recovery_hold:
            return dashboard(csrf, "Recovery hold is active. IT must resume normal operation before running backup jobs.", 409, section="backups")
        available = backup_recovery()
        if not available["available"]:
            return dashboard(csrf, "Full backup unavailable. " + str(available["message"]), 400, section="backups")
        if backup_status(store).get("result") in {"queued", "running", "verifying"}:
            return dashboard(csrf, "A full backup is already queued or running. Watch its status below.", 409, section="backups")
        try:
            await run_in_threadpool(request_backup, store, recovery_config)
        except (ValueError, OSError) as error:
            return dashboard(csrf, str(error), 400, section="backups")
        return RedirectResponse("/admin?section=backups&backup_queued=true#backup-settings", status_code=303)

    @app.post("/admin/csv-schedule")
    async def save_csv_schedule(request: Request):
        csrf, fields = await authorized_form(request, limit=16_384)
        run_time = fields.get("run_time", "")
        folder = fields.get("folder", "").strip()
        enabled = fields.get("enabled") == "yes"
        if fields.get("include_ignored", "") not in {"", "yes"}:
            return dashboard(csrf, "Choose whether to include ignored reads.", 400, section="csv-reports")
        include_ignored = fields.get("include_ignored") == "yes"
        if fields.get("test_folder") == "yes":
            draft = {"enabled": enabled, "run_time": run_time, "folder": folder, "include_ignored": include_ignored}
            try:
                await run_in_threadpool(check_report_folder, folder)
            except ValueError as error:
                record_event(store.database.parent, "admin.folder_test", "admin", level="warning", error=error, outcome="failed")
                return dashboard(csrf, status=400, csv_draft=draft, folder_result=str(error))
            record_event(store.database.parent, "admin.folder_test", "admin", outcome="success")
            return dashboard(csrf, csv_draft=draft,
                             folder_result=f"Folder test passed for {folder}. PlateLog wrote, read, and removed a test file.")
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", run_time):
            return dashboard(csrf, "Enter a run time between 00:00 and 23:59.", 400, section="csv-reports")
        if enabled or folder:
            try:
                folder = str(report_folder(folder))
            except ValueError as exc:
                return dashboard(csrf, str(exc), 400, section="csv-reports")
        await run_in_threadpool(save_report_schedule, store, enabled=enabled, run_time=run_time,
                                folder=folder, include_ignored=include_ignored)
        return RedirectResponse("/admin?csv_saved=true#csv-reports", status_code=303)

    @app.post("/admin/registered-refresh")
    async def save_registered_refresh(request: Request):
        csrf, fields = await authorized_form(request, limit=16_384)
        enabled = fields.get("enabled") == "yes"
        source = fields.get("source", "").strip()
        run_time = fields.get("run_time", "")
        try:
            await run_in_threadpool(save_refresh_schedule, store, enabled, source, run_time)
        except ValueError as exc:
            draft = {"enabled": enabled, "source": source, "run_time": run_time}
            return dashboard(csrf, status=400, refresh_draft=draft, refresh_notice=str(exc))
        return RedirectResponse("/admin?refresh_saved=true#registered-refresh", status_code=303)

    @app.post("/admin/purge")
    async def purge(request: Request):
        csrf, fields = await authorized_form(request)
        if fields.get("confirm") != "yes":
            return dashboard(csrf, "Confirm permanent deletion first.", 400, section="retention")
        try:
            limits = int(fields.get("passage_days", "")), int(fields.get("photo_days", ""))
        except ValueError:
            return dashboard(csrf, "Review the saved age limits first.", 400, section="retention")
        try:
            passages, photos = await run_in_threadpool(store.apply_retention, confirmed_limits=limits)
        except ValueError as exc:
            return dashboard(csrf, str(exc), 409, section="retention")
        return dashboard(csrf, f"Purged {photos} expired photos. Passage records and archives were retained.", section="retention")

    @app.post("/admin/tester/download")
    async def download_tester(request: Request):
        csrf, _ = await authorized_form(request)
        if not await run_in_threadpool(store.tester_enabled):
            return dashboard(csrf, "Enable the commissioning Tester before downloading its sender.", 400, section="axis-cameras")
        if not camera_online or pilot_camera_transport != "https" or request.url.scheme != "https":
            return dashboard(csrf, "Download Tester requires staff HTTPS and an enabled HTTPS camera listener.", 400, section="axis-cameras")
        try:
            uri = tester_uri(tester_host or request.url.hostname, camera_port)
            sample = await run_in_threadpool(store.tester_scenario_samples)
            data = await run_in_threadpool(build_tester_bundle, store.database.parent, uri, scenario_samples=sample)
        except (OSError, ValueError) as exc:
            record_event(store.database.parent, "request.failed", "admin", level="error", error=exc, route="admin")
            return dashboard(csrf, "The Tester download could not be created. Check the complete package, data-folder permissions and server DNS name.", 500, section="axis-cameras")
        await run_in_threadpool(store.record_admin_activity, "Paired Tester sender downloaded")
        return Response(data, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="PlateLog-Tester.zip"',
            "Cache-Control": "no-store", "Pragma": "no-cache"})

    @app.post("/admin/tester-settings")
    async def save_tester_settings(request: Request):
        csrf, fields = await authorized_form(request)
        if fields.get("enabled", "") not in {"", "yes"}:
            return dashboard(csrf, "Choose whether the commissioning Tester is enabled.", 400, section="axis-cameras")
        enabled = fields.get("enabled") == "yes"
        await run_in_threadpool(store.set_tester_enabled, enabled)
        return RedirectResponse("/admin?section=axis-cameras", status_code=303)

    def camera_removal_page(csrf: str, camera: str, *, message: str = "", status: int = 200) -> HTMLResponse:
        config = store.camera(camera) if camera != TESTER_CAMERA and re.fullmatch(CAMERA_ID_PATTERN, camera) else None
        if camera == TESTER_CAMERA or config is None:
            return dashboard(csrf, message or ("The built-in Tester cannot be removed." if camera == TESTER_CAMERA else
                             "This camera is no longer configured."), status if status >= 400 else 400, section="axis-cameras")
        content = f'''<section class="danger-zone"><h3>Remove {escape(camera)}?</h3>
            <p>Remove this camera's connection settings and stop accepting its events. Recorded passes, photos and archived history remain searchable.</p>
            <p>Its camera-specific alarm rule will be set to Off, with its activity retained. Pending actions are held. An action already sent cannot be undone.</p>
            <form method="post" action="/admin/cameras/remove">
            <input type="hidden" name="csrf" value="{escape(csrf)}">
            <input type="hidden" name="camera_id" value="{escape(camera)}">
            <input type="hidden" name="revision" value="{escape(config['revision'])}">
            <label class="enable"><input type="checkbox" name="confirm" value="yes" required>Remove this camera's connection settings</label>
            <div class="form-actions"><button class="danger" type="submit">Remove camera</button>
            <a href="/admin?section=axis-cameras">Cancel</a></div></form></section>'''
        return HTMLResponse(page("Remove camera", admin_shell("axis-cameras", content, csrf, message=message,
                            error=status >= 400, show_updates=update_release is not None)), status_code=status)

    @app.get("/admin/cameras/remove", response_class=HTMLResponse)
    def confirm_camera_removal(request: Request, camera: str = ""):
        csrf = admin_csrf(request)
        if not csrf:
            raise HTTPException(403, "Sign in as administrator.")
        return camera_removal_page(csrf, camera)

    @app.post("/admin/cameras/remove")
    async def remove_camera(request: Request):
        csrf, fields = await authorized_form(request)
        camera = fields.get("camera_id", "")
        if fields.get("confirm") != "yes":
            return camera_removal_page(csrf, camera, message="Confirm camera removal first.", status=400)
        if "revision" not in fields:
            return camera_removal_page(csrf, camera, message="Reload the confirmation before removing this camera.", status=409)
        try:
            await run_in_threadpool(store.remove_camera, camera, expected_revision=fields["revision"])
        except ValueError as error:
            return camera_removal_page(csrf, camera, message=str(error),
                                       status=409 if isinstance(error, CameraChangedError) else 400)
        return RedirectResponse("/admin?section=axis-cameras&camera_removed=true", status_code=303)

    @app.post("/admin/cameras")
    async def save_camera(request: Request):
        csrf, fields = await authorized_form(request)
        camera_id = fields.get("camera_id", "").strip()
        mode = fields.get("mode", "")
        username = fields.get("username", "").strip() if mode == "basic" else ""
        password = fields.get("password", "") if mode == "basic" else ""

        def reject(message: str, *, password_invalid: bool = False) -> HTMLResponse:
            error = CameraFormError(camera_id, mode, username, message, password_invalid)
            return dashboard(csrf, status=400, camera_error=error)

        if camera_id == TESTER_CAMERA:
            return reject("Tester is a built-in camera. It stays enabled and cannot be deleted or reconfigured.")
        if not re.fullmatch(CAMERA_ID_PATTERN, camera_id) or camera_id in CAMERAS:
            return reject("Use a unique camera ID with lowercase letters, digits, dashes or underscores.")
        if mode not in CAMERA_AUTH_LABELS:
            return reject("Choose a camera authentication mode.")
        if production and mode == "none":
            return reject("Camera authentication is required. Choose HTTP Basic or Disabled.")
        if mode == "basic" and not re.fullmatch(r"[!-9;-~]{1,128}", username):
            return reject("Enter a camera username without spaces or colons.")
        silence = fields.get("silence_minutes")
        if silence is not None and (not re.fullmatch(r"[0-9]{1,4}", silence)
                                    or int(silence) > camera_health.MAX_SILENCE_MINUTES):
            return reject(f"Enter a camera warning interval from 0 to {camera_health.MAX_SILENCE_MINUTES} minutes.")
        try:
            async with password_check:
                verifier = await run_in_threadpool(password_verifier, password) if password else ""
            await run_in_threadpool(store.save_camera, camera_id, mode, username, verifier,
                                    silence_minutes=int(silence) if silence is not None else None)
        except ValueError as exc:
            return reject(str(exc), password_invalid=True)
        return RedirectResponse(f'/admin?{urlencode({"camera_saved": camera_id})}#axis-cameras', status_code=303)

    @app.post("/admin/timezone")
    async def save_timezone(request: Request):
        csrf, fields = await authorized_form(request)
        name = fields.get("timezone", "").strip()
        try:
            if len(name) > 128:
                raise ValueError
            ZoneInfo(name)
        except (ValueError, ZoneInfoNotFoundError):
            return dashboard(csrf, "Enter a valid IANA time zone, such as Australia/Sydney.", 400, section="system")
        await run_in_threadpool(store.set_setting, "display_timezone", name, f"Display time zone changed to {name}")
        return dashboard(csrf, "Time zone saved.", section="system")

    @app.post("/admin/unregistered-history")
    async def save_unregistered_history(request: Request):
        csrf, fields = await authorized_form(request)
        try:
            value = fields.get("days", "")
            if not re.fullmatch(r"[0-9]{1,4}", value):
                raise ValueError("Enter a history window from 1 to 3650 days.")
            await run_in_threadpool(store.set_unregistered_history_days, int(value))
        except ValueError as exc:
            return dashboard(csrf, str(exc), 400, section="system")
        return dashboard(csrf, "Unregistered history window saved.", section="system")

    @app.post("/admin/logout")
    async def logout(request: Request):
        await authorized_form(request)
        staff_sessions.pop(session_key(request, STAFF_COOKIE), None)
        response = sign_out(request, "/admin", ADMIN_COOKIE, sessions)
        response.delete_cookie(STAFF_COOKIE, path="/", secure=request.url.scheme == "https", httponly=True, samesite="strict")
        return response

    @app.post("/admin/password")
    async def change_password(request: Request):
        current = credential(request)
        csrf, fields = await authorized_form(request, limit=10_240, allow_initial=True)
        if not current or current != credential(request):
            raise HTTPException(403, "Sign in again to change the password.")
        render = initial_password_page if current.startswith(INITIAL_ADMIN_PREFIX) else lambda token, message, code: dashboard(token, message, code, section="access")
        value = fields.get("new_password", "")
        if value != fields.get("confirm_password"):
            return render(csrf, "The new passwords did not match.", 400)
        async with password_check:
            if not current or current != credential(request):
                raise HTTPException(403, "Sign in again to change the password.")
            if not await run_in_threadpool(password_matches, fields.get("current_password", ""),
                                           current.removeprefix(INITIAL_ADMIN_PREFIX)):
                return render(csrf, "Incorrect current password.", 401)
            try:
                replacement = await run_in_threadpool(password_verifier, value)
            except ValueError as exc:
                return render(csrf, str(exc), 400)
            if not await run_in_threadpool(store.change_admin_password, current, replacement):
                raise HTTPException(403, "Sign in again to change the password.")
            sessions.clear()
            login_attempts.clear()
        return sign_out(request, "/admin?password_changed=true", ADMIN_COOKIE, sessions)

    def restart_response(destination: str = "/admin"):
        response = show(f'<p>PlateLog is restarting. <a href="{escape(destination)}">Open Admin</a> in a moment to sign in again.</p>', 202)
        restart()
        return response

    @app.post("/admin/restart")
    async def restart_service(request: Request):
        nonlocal restarting
        csrf, fields = await authorized_form(request)
        if not restart or restarting:
            raise HTTPException(409, "PlateLog cannot accept a restart request right now.")
        if fields.get("confirm") != "yes":
            return dashboard(csrf, "Confirm the restart first.", 400, section="system")
        restarting = True
        try:
            await run_in_threadpool(store.record_admin_activity, "PlateLog restart requested")
        except Exception:
            restarting = False
            raise
        return restart_response()

    async def save_port(request: Request, name: str, current_port: int | None, other_port: int | None,
                        change_port: Callable[[int], None] | None, move_admin: bool):
        nonlocal restarting
        csrf, fields = await authorized_form(request)
        if not change_port or not restart or restarting:
            raise HTTPException(409, f"The {name} port cannot be changed right now.")
        port_text = fields.get("port", "")
        if not re.fullmatch(r"[0-9]{1,5}", port_text) or not 1 <= int(port_text) <= 65535:
            return dashboard(csrf, "Enter a TCP port from 1 to 65535.", 400, section="system")
        port = int(port_text)
        if port == current_port:
            return dashboard(csrf, "PlateLog is already using this port.", section="system")
        if port == other_port:
            return dashboard(csrf, "The staff web and camera POST ports must be different.", 409, section="system")
        destination = str(request.url.replace(port=port, path="/admin", query="")) if move_admin else "/admin"
        restarting = True
        try:
            await run_in_threadpool(change_port, port)
        except OSError:
            restarting = False
            return dashboard(csrf, "PlateLog could not open that port. Choose another port.", 409, section="system")
        except Exception:
            restarting = False
            raise
        return restart_response(destination)

    @app.post("/admin/web-port")
    async def save_web_port(request: Request):
        return await save_port(request, "staff web", web_port, camera_port, change_web_port, move_admin=True)

    @app.post("/admin/camera-port")
    async def save_camera_port(request: Request):
        return await save_port(request, "camera POST", camera_port if camera_online else None, web_port,
                               change_camera_port, move_admin=False)

    @app.get("/admin/activity/export")
    def export_activity(request: Request, kind: str = "admin"):
        if not admin_csrf(request):
            raise HTTPException(401, "Sign in as an administrator to export activity.", headers=regstat.NO_STORE_HEADERS)
        saved_zone = store.setting("display_timezone")
        zone = ZoneInfo(saved_zone) if saved_zone else display_zone
        try:
            window = admin_activity.resolve_activity_window(request.query_params, zone)
            content = admin_activity.activity_csv(store, kind, window, zone)
        except HTTPException as exc:
            exc.headers = {**regstat.NO_STORE_HEADERS, **(exc.headers or {})}
            raise
        except ValueError as exc:
            raise HTTPException(400, str(exc), headers=regstat.NO_STORE_HEADERS) from None
        filename = f'platelog-{kind}-activity-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.csv'
        return Response(content, media_type="text/csv; charset=utf-8",
                        headers={**regstat.NO_STORE_HEADERS, "Content-Disposition": f'attachment; filename="{filename}"'})

    def kiosk_access(request: Request, camera: str) -> dict:
        settings = regstat.available_settings(store, camera)
        if settings is None:
            raise HTTPException(404, "This REGSTAT screen is not available.", headers=regstat.NO_STORE_HEADERS)
        if settings["require_login"]:
            try:
                authorize_register(request, force_login=True)
            except HTTPException as exc:
                exc.headers = {**regstat.NO_STORE_HEADERS, **(exc.headers or {})}
                raise
        return settings

    @app.get("/regstat.css")
    def kiosk_styles():
        return Response(regstat.CSS, media_type="text/css", headers=regstat.NO_STORE_HEADERS)

    @app.get("/regstat.js")
    def kiosk_script():
        return Response(regstat.SCRIPT, media_type="application/javascript", headers=regstat.NO_STORE_HEADERS)

    @app.get("/REGSTAT", response_class=HTMLResponse)
    def kiosk_help():
        return HTMLResponse('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                            '<meta name="viewport" content="width=device-width,initial-scale=1">'
                            '<title>REGSTAT | PlateLog</title></head><body><main><h1>PlateLog REGSTAT</h1>'
                            '<p>Open the camera-specific REGSTAT link from Admin → Axis cameras.</p></main></body></html>',
                            headers=regstat.NO_STORE_HEADERS)

    @app.get("/REGSTAT/{camera}", response_class=HTMLResponse)
    def kiosk_screen(request: Request, camera: str):
        settings = kiosk_access(request, camera)
        return HTMLResponse(regstat.render_page(camera, settings), headers=regstat.NO_STORE_HEADERS)

    @app.get("/api/regstat/{camera}")
    def kiosk_status(request: Request, camera: str):
        settings = kiosk_access(request, camera)
        try:
            result = regstat.latest_status(store, camera, expected_revision=settings["revision"])
        except regstat.RegstatUnavailable:
            raise HTTPException(409, "REGSTAT settings changed. Reload this screen.", headers=regstat.NO_STORE_HEADERS) from None
        # Close the read/response gap if Admin changed kiosk access or revoked
        # this account while the read was running.
        current = regstat.available_settings(store, camera)
        if current is None or current["revision"] != settings["revision"]:
            raise HTTPException(409, "REGSTAT settings changed. Reload this screen.", headers=regstat.NO_STORE_HEADERS)
        if settings["require_login"] and not request.state.authentication_valid():
            raise HTTPException(401, "Sign in to view this REGSTAT screen.", headers=regstat.NO_STORE_HEADERS)
        return JSONResponse(result, headers=regstat.NO_STORE_HEADERS)

    @app.post("/admin/regstat")
    async def save_kiosk_settings(request: Request):
        csrf, fields = await authorized_form(request, max_fields=10)
        camera = fields.get("camera", "")
        try:
            if any(fields.get(name, "") not in {"", "yes"} for name in ("enabled", "require_login", "flash", "sound")):
                raise ValueError("Choose whether REGSTAT, sign-in, flashing and sound are enabled.")
            await run_in_threadpool(regstat.save_settings, store, camera,
                enabled=fields.get("enabled") == "yes", require_login=fields.get("require_login") == "yes",
                flash=fields.get("flash") == "yes", sound=fields.get("sound") == "yes",
                hold_seconds=int(fields.get("hold_seconds", "30")), expected_revision=fields.get("revision", ""),
                expected_source_revision=fields.get("camera_revision", ""))
        except (ValueError, regstat.RegstatUnavailable, regstat.RegstatChanged) as exc:
            return dashboard(csrf, str(exc), 409 if isinstance(exc, regstat.RegstatChanged) else 400,
                             section="axis-cameras", camera_selection=camera)
        return RedirectResponse('/admin?' + urlencode({"section": "axis-cameras", "camera": camera}) + '#regstat-settings', status_code=303)

    def register_sign_out_form(request: Request) -> str:
        if csrf := getattr(request.state, "staff_register_csrf", None):
            return (f'<form class="register-signout" method="post" action="/logout"><input type="hidden" name="csrf" value="{csrf}">'
                    '<button type="submit">Sign out</button></form>')
        return ""

    return require_register, register_sign_out_form


def make_preview(data_dir: Path, allowed_host: str, display_zone: timezone | ZoneInfo = timezone.utc,
                 *, persistent: bool = False, allow_http_admin: bool = True,
                 restart: Callable[[], None] | None = None, web_port: int | None = None,
                 change_web_port: Callable[[int], None] | None = None, camera_port: int | None = None,
                 camera_online: bool = False, change_camera_port: Callable[[int], None] | None = None,
                 pilot_camera_transport: str | None = None, staff_aliases: tuple[str, ...] = (),
                 recovery_config: RecoveryProfile | None = None, recovery_hold: bool = False,
                 recovery_error: str | None = None, production: bool = False) -> FastAPI:
    if allowed_host != "*" and not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", allowed_host):
        raise ValueError("Expected a hostname, IPv4 address, or '*' for --allowed-host")
    if any(not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", alias) for alias in staff_aliases):
        raise ValueError("Use an exact hostname or IPv4 address for each --staff-alias, without a URL, port or wildcard.")
    store = Store(data_dir)
    # Once initialized for production, compatibility launch paths cannot relax
    # the stored deployment's authentication or commissioning boundary.
    production = production or store.setting("production_initialized") is not None
    if production:
        if not persistent:
            raise ValueError("Production requires a persistent data directory.")
        if allowed_host == "*":
            raise ValueError("Production requires an exact server hostname or IPv4 address.")
        admin = store.setting("admin_password")
        if not admin or admin.startswith(INITIAL_ADMIN_PREFIX):
            raise ValueError("Configure a strong administrator password before starting this deployment.")
        store.initialize_production_settings()
        allow_http_admin = False
    elif persistent and store.setting("admin_password") is None:
        store.initialize_admin_password(initial_admin_verifier())

    async def supervise_retention():
        while True:
            try:
                await run_in_threadpool(store.apply_retention)
            except Exception as exc:
                record_event(data_dir, "retention.failed", "retention", level="error", error=exc)
                LOG.exception("PlateLog retention failed")
            await asyncio.sleep(3600)

    async def supervise_csv():
        while True:
            try:
                await run_in_threadpool(export_due_report, store, display_zone)
            except Exception as exc:
                record_event(data_dir, "csv.failed", "csv", level="error", error=exc)
                LOG.exception("PlateLog daily CSV export failed")
            await asyncio.sleep(30)


    async def supervise_archives():
        while True:
            try:
                await run_in_threadpool(archive_due, store, display_zone)
            except Exception as exc:
                record_event(data_dir, "archive.failed", "archive", level="error", error=exc)
                LOG.exception("PlateLog nightly archive failed")
            await asyncio.sleep(30)

    async def supervise_backups():
        while True:
            try:
                await run_in_threadpool(backup_due, store, display_zone, recovery_config)
            except Exception as exc:
                record_event(data_dir, "backup.failed", "backup", level="error", error=exc)
                LOG.exception("PlateLog full backup failed")
            await asyncio.sleep(30)

    async def supervise_registered_refresh():
        while True:
            try:
                await run_in_threadpool(refresh_due_registrations, store, display_zone)
            except Exception as exc:
                record_event(data_dir, "registration.refresh_failed", "registered_list", level="error", error=exc)
                LOG.exception("PlateLog scheduled registered list refresh failed")
            await asyncio.sleep(30)

    async def supervise_alarms():
        while True:
            try:
                await run_in_threadpool(run_due_alarms, store, display_zone=str(display_zone))
            except Exception as exc:
                record_event(data_dir, "alarm.failed", "alarms", level="error", error=exc)
                LOG.exception("PlateLog alarm processing failed")
            await asyncio.sleep(0.5)

    @asynccontextmanager
    async def lifespan(_app):
        record_event(data_dir, "service.ready", "service", staff_port=web_port, camera_port=camera_port,
                     camera_online=camera_online, mode="production" if production else "pilot" if pilot_camera_transport is not None else "preview")
        jobs = (supervise_backups, supervise_archives, supervise_retention, supervise_csv, supervise_registered_refresh, supervise_alarms) if persistent and not recovery_hold else ()
        tasks = [asyncio.create_task(job()) for job in jobs]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task
            record_event(data_dir, "service.stopped", "service")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.recovery_hold = recovery_hold
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", allowed_host, *staff_aliases], www_redirect=False)
    require_register, register_sign_out_form = admin_routes(
        app, store, persistent, allow_http_admin, restart, web_port, change_web_port, display_zone,
        camera_port, camera_online, change_camera_port, pilot_camera_transport,
        tester_host=allowed_host if allowed_host != "*" else None,
        recovery_config=recovery_config, recovery_hold=recovery_hold, recovery_error=recovery_error, production=production,
    )
    signed_in = [Depends(require_register)]


    def archive_unavailable_response(request: Request) -> HTMLResponse:
        content = ('<section><h2>Archived data unavailable</h2>'
                   '<p role="alert">A required quarterly archive could not be read. No complete result or report was returned.</p>'
                   '<p>Ask an administrator to check Archives, then retry. Live monitoring remains available.</p>'
                   '<p><a href="/search">Search</a> · <a href="/">Live</a></p></section>')
        return HTMLResponse(register_page(request, "Archived data unavailable", content), status_code=503,
                            headers={"Retry-After": "30"})

    @app.exception_handler(ArchiveUnavailable)
    async def archive_unavailable(request: Request, error: ArchiveUnavailable):
        if request.url.path == "/search":
            record_post_activity(store, request, "search", "failed")
        return archive_unavailable_response(request)

    @app.middleware("http")
    async def preview_headers(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception as exc:
            await run_in_threadpool(record_event, data_dir, "request.failed", "web", level="error", error=exc,
                                    route=route_category(request.url.path), method=request.method)
            raise
        if response.status_code >= 400:
            await run_in_threadpool(record_event, data_dir, "request.rejected", "web",
                                    level="error" if response.status_code >= 500 else "warning",
                                    status=response.status_code, route=route_category(request.url.path), method=request.method)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'"
        return response

    @app.get("/healthz")
    def health():
        if production:
            body = {"status": "ready", "mode": "production", "recovery_hold": recovery_hold}
            try:
                with closing(sqlite3.connect(store.database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                    db.execute("SELECT 1 FROM settings LIMIT 1").fetchone()
            except (sqlite3.Error, OSError):
                body["status"] = "unavailable"
                return JSONResponse(body, status_code=503)
            return body
        return {"status": "ready", "mode": "pilot" if pilot_camera_transport is not None else "synthetic-preview"}

    @app.get("/app.css")
    @app.get("/preview.css", include_in_schema=False)
    def stylesheet():
        return Response(CSS + ADMIN_CSS + BLACKLIST_CSS + IGNORED_CSS + VEHICLE_HISTORY_CSS + MONITORING_CSS + POST_ACCOUNTS_CSS + admin_activity.CSS + directory_admin.CSS + team_vehicles_ui.CSS + operational_warnings.CSS, media_type="text/css")

    @app.get("/brand-mark.png")
    def brand_mark():
        return FileResponse(Path(__file__).with_name("assets") / "platelog-mark.png", media_type="image/png")

    @app.get("/admin.js")
    def admin_script():
        return Response(ADMIN_JS, media_type="text/javascript")

    @app.get("/app.js")
    @app.get("/preview.js", include_in_schema=False)
    def browser_script():
        return Response(MONITORING_JS + directory_admin.JS + JS, media_type="text/javascript")

    @app.get("/audible.js")
    def audible_script():
        return Response(AUDIBLE_JS, media_type="text/javascript")

    def register_zone() -> timezone | ZoneInfo:
        saved_zone = store.setting("display_timezone") if persistent else None
        return ZoneInfo(saved_zone) if saved_zone else display_zone

    def validated_camera(value: str) -> str:
        try:
            ids = camera_ids(value)
        except ValueError as error:
            raise HTTPException(400, "Choose up to 128 cameras from the monitoring list.") from error
        return "" if ids is None else ",".join(ids) or "~none"

    def filters_for_request(request: Request, plate: str = Query("", max_length=128), camera: str = Query("", max_length=8192),
                            start: str = Query("", max_length=16), end: str = Query("", max_length=16),
                            registration: str = Query("", max_length=16),
                            period: str = Query("", alias="range", max_length=16),
                            duration: str = Query("10", max_length=4), unit: str = Query("minutes", max_length=8),
                            view: str = Query("", max_length=6), apply: str = Query("", max_length=3),
                            as_of: int | None = Query(None, ge=0, le=253402300799999)) -> RegisterFilters:
        if registration not in REGISTRATION_FILTER_LABELS:
            raise HTTPException(400, REGISTRATION_FILTER_ERROR)
        if view not in {"", "live", "search"}:
            raise HTTPException(400, "Choose Live or Search.")
        if apply not in {"", "now"}:
            raise HTTPException(400, "Apply the search using Search.")
        if apply == "now":
            as_of = None
        search = request.url.path == "/search" or view == "search" or bool(period and period != "all" or start or end)
        if request.url.path == "/search" and not period and not start and not end:
            period = "relative"
        zone = register_zone()
        window = resolve_window(period, start, end, duration, unit, as_of, time.time_ns() // 1_000_000, zone)
        return RegisterFilters(plate.strip(), validated_camera(camera), start, end, window.lower, window.upper, zone, registration,
                               window.period, duration, unit, window.anchor, window.label, "search" if search else "live")

    def filter_params(filters: RegisterFilters) -> dict[str, str]:
        params = {key: value for key in ("plate", "camera", "registration", "start", "end") if (value := getattr(filters, key))}
        if filters.period != "all" or filters.view == "search":
            params["range"] = filters.period
        if filters.period == "relative":
            params.update(duration=filters.duration, unit=filters.unit)
        if filters.view == "search":
            params["view"] = "search"
        return params

    def clock_header(zone: timezone | ZoneInfo, *, live: bool) -> str:
        last_read = store.last_received_ms()
        server_ms = time.time_ns() // 1_000_000

        def clock_time(key: str, value: int) -> str:
            local = datetime.fromtimestamp(value / 1000, zone)
            return f'<time data-{key} datetime="{local.isoformat()}">{format_datetime(local)}</time>'

        last_time = clock_time("last-read", last_read) if last_read is not None else '<time data-last-read hidden></time>'
        hide_empty = " hidden" if last_read is not None else ""
        zone_label = escape(str(zone))
        return f'''<div class="clock-and-warnings"><dl id="register-clock" class="register-clock" title="{zone_label}"
            data-zone="{zone_label}" data-server-ms="{server_ms}">
            <div><dt>System time</dt><dd>{clock_time("system-time", server_ms)}</dd></div>
            <div><dt>Last read received</dt><dd>{last_time}<span data-no-reads{hide_empty}>No reads yet</span></dd></div></dl>
            {operational_warnings.HEADER if live else ''}</div>'''

    @app.get("/register/status", dependencies=signed_in)
    def register_status():
        last_read = store.last_received_ms()
        return {"server_ms": time.time_ns() // 1_000_000, "last_read_ms": last_read, "zone": str(register_zone())}

    @app.get("/register/warnings", dependencies=signed_in)
    def register_warnings(request: Request):
        data = operational_warnings.current(store, time.time_ns() // 1_000_000, register_zone(),
                                            camera_online=camera_online, login_kind=request.state.auth_owner[0],
                                            recovery_hold=recovery_hold)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/register/audible-alerts", dependencies=signed_in)
    def audible_events(since: int | None = Query(None, ge=0, le=253402300799999),
                       camera: str = Query("", max_length=8192)):
        return store.audible_events(since, validated_camera(camera))

    @app.get("/register/cameras", dependencies=signed_in)
    def monitoring_cameras():
        return {"cameras": [{"id": key, "name": CAMERA_NAMES.get(key, key)}
                             for key in sorted(set(CAMERAS) | store.monitoring_cameras())]}

    @app.get("/register/stats", response_class=HTMLResponse, dependencies=signed_in)
    def register_stats(camera: str = Query("", max_length=8192)):
        return render_stats(store, time.time_ns() // 1_000_000, validated_camera(camera), register_zone())

    @app.get("/", response_class=HTMLResponse, dependencies=signed_in)
    @app.get("/search", response_class=HTMLResponse, dependencies=signed_in)
    def register(request: Request, filters: Annotated[RegisterFilters, Depends(filters_for_request)], page: int = Query(1, ge=1)):
        if request.url.path == "/" and filters.view == "search":
            return RedirectResponse("/search?" + request.url.query, status_code=303)
        searching = request.url.path == "/search"
        page_path = "/search" if searching else "/"
        options = ['<option value="">All cameras</option>']
        cameras = {key: CAMERA_NAMES.get(key, key) for key in sorted(set(CAMERAS) | store.monitoring_cameras())}
        if filters.camera and filters.camera not in cameras:
            options.append(f'<option value="{escape(filters.camera)}" selected>{escape(selection_label(filters.camera, CAMERA_NAMES))}</option>')
        for key in cameras:
            selected = " selected" if filters.camera == key else ""
            options.append(f'<option value="{escape(key)}"{selected}>{escape(CAMERA_NAMES.get(key, key))}</option>')
        registration_options = "".join(f'<option value="{key}"{" selected" if filters.registration == key else ""}>{label}</option>'
                                       for key, label in REGISTRATION_FILTER_LABELS.items())
        time_controls = time_range_controls(filters) if searching else '''<input type="hidden" name="range" value="all"><input type="hidden" name="start" value=""><input type="hidden" name="end" value=""><input type="hidden" name="duration" value="10"><input type="hidden" name="unit" value="minutes"><input type="hidden" name="as_of" value="" disabled>'''
        live_actions = '' if searching else '<button type="submit">Filter</button><a href="/?camera=" data-clear-search>Clear filters</a>'
        mode_control = '<input type="hidden" name="view" value="search">' if searching else ''
        camera_control = ('<label>Camera <select name="camera">' + ''.join(options) + '</select></label>' if searching else
            monitoring_controls(filters.camera, cameras, help_tip('monitoring-cameras', 'Camera monitoring',
                'Choose which cameras appear and sound in Live on this browser. The choice is remembered here. All cameras continue logging; VAPIX and email rules are unchanged. All cameras includes future cameras; selected cameras does not. Changing selection starts sounds with fresh reads only.')))
        controls = f'''<form id="register-search" action="{page_path}" method="get" data-page-path="{page_path}" data-view="{"search" if searching else "live"}">{mode_control}<label>Vehicle Registration <input type="search" name="plate" title="{escape(TERMINOLOGY_HELP['plate'])}" maxlength="128" value="{escape(filters.plate)}" autocomplete="off" spellcheck="false"></label>
            {camera_control}
            <label>Site registration <select name="registration" title="{escape(SITE_REGISTRATION_HELP)}">{registration_options}</select></label>
            {time_controls}{live_actions}</form>'''
        toggles = "".join(f'<label><input type="checkbox" id="show-{key}" data-column-toggle="{key}" checked> {"PSF #" if key == "psf" else key.title()}</label>'
                          for key in ("name", "psf", "history", "camera", "direction", "view", *VEHICLE_COLUMNS))
        export_help = help_tip('export-limits', 'Excel export limits',
            'Exports matching live and archived passages using the applied search, including ignored reads. Maximum 10,000 passages for the whole export. Photo workbooks split at 5,000 images or 32 MiB of thumbnails; normally two workbooks for 10,000 photos. Multiple workbooks download in one ZIP. Missing photos keep their passage rows. A required unavailable archive stops the whole export.')
        export = f'''<details id="register-export" class="export-menu"><summary>Export Excel</summary>
            <div class="export-panel"><h3>Export matching results</h3><p class="export-scope">Matching live and archived passages · applied search filters</p>
            <label><input type="checkbox" name="photos" value="true" form="register-search" aria-describedby="export-help">Include vehicle photos</label>
            <small class="export-help" id="ignored-export-help">Ignored reads are always included in Excel and labelled. They stay hidden in Live and Search.</small>
            <small class="export-help" id="export-help">Photos take longer. Split workbooks download together in one ZIP.</small>
            <p class="export-limits">Up to 10,000 passages {export_help}</p>
            <button type="submit" form="register-search" formaction="/register/export" formnovalidate data-export>Download Excel</button></div></details>'''
        toolbar = f'<div class="toolbar">{controls}<div class="table-toolbar"><fieldset><legend>Columns</legend>{toggles}</fieldset>{export}</div></div>'
        stats = ''
        if not searching:
            activity = render_stats(store, time.time_ns() // 1_000_000, filters.camera, filters.zone)
            counts = {kind: re.search(rf'data-{kind}>([^<]+)', activity).group(1)
                      for kind in ('total', 'registered', 'unregistered', 'offboarded', 'blacklisted')}
            count_badges = ''.join(
                f'<span class="activity-count activity-{kind}">{label} <b data-summary-{kind}>{counts[kind]}</b></span>'
                for kind, label in (('total', 'Total passes'), ('registered', 'Site Registered'),
                                    ('unregistered', 'Site Unregistered'), ('offboarded', 'Offboarded'),
                                    ('blacklisted', 'Blacklisted')))
            count_help = help_tip('activity-counts', '24-hour passage counts',
                'Passages first captured in the last 24 hours, using the monitored cameras. Each passage counts once; repeat visits count again. Packets and exact replays do not add passages. '
                'Site Registered, Site Unregistered and Offboarded use the current imported directory and add up to Total passes. '
                'Blacklisted uses the current enabled blacklist and overlaps those three categories. '
                'A blacklisted pass is already included in Total passes. Directory and blacklist changes can reclassify these counts. '
                'Ignored reads are excluded unless an enabled blacklist entry takes priority. Last read received still includes ignored intake. '
                'Plate filters apply to the table, not these 24-hour counters. Use Search for a fixed time window.')
            stats = f'''<details id="register-activity" class="register-stats" open aria-labelledby="stats-heading">
                <summary id="stats-heading" title="Show or hide the 24-hour summary. Uses the monitored cameras; table filters apply below.">Vehicle activity · Last 24 hours
                <span class="activity-totals">{count_badges}{count_help}</span></summary>
                <div id="register-stats-content">{activity}</div></details>'''
        mode_note = ('<p class="view-description">Search past vehicle passages. Results stay fixed until you search again. <a href="/">Return to Live</a></p>' if searching else '')
        monitoring_status = '' if searching else f'<p id="monitoring-status" class="monitoring-status" role="status">Monitoring: {escape(selection_label(filters.camera, cameras))}</p>'
        result = register_page(request, "Search" if searching else "Live", ('' if searching else monitoring_status + REGISTER_CONTROL + stats) + mode_note + toolbar +
                             '<p id="search-progress" class="search-progress" role="status" aria-live="polite" hidden><span class="search-spinner" aria-hidden="true"></span>Searching vehicle records…</p>'
                             '<p id="search-status" role="status"></p><div class="export-progress"><p id="export-status" role="status"></p><button type="button" data-cancel-export hidden>Cancel export</button><progress id="export-progress" aria-label="Export preparation or download progress" hidden></progress></div>' +
                             f'<div id="register-results">{render_results(filters, page)}</div>',
                             header_extra=clock_header(filters.zone, live=filters.view == "live"))
        if searching:
            record_post_activity(store, request, "search", "success")
        return result

    def pagination(filters: RegisterFilters, page: int, last: int, position: str) -> str:
        if last < 2:
            return ""
        start = ((page - 1) // REGISTER_PAGE_LINKS) * REGISTER_PAGE_LINKS + 1
        stop = min(start + REGISTER_PAGE_LINKS, last + 1)
        links = [page_link(filters, page - 1, "Previous")] if page > 1 else []
        links.extend(page_link(filters, index, str(index), label=f"Page {index}", current=index == page)
                     for index in range(start, stop))
        if page < last:
            links.append(page_link(filters, page + 1, "Next"))
        return f'<nav class="register-pages" data-pager="{position}" aria-label="Passage pages ({position})">{"".join(links)}</nav>'

    def page_link(filters: RegisterFilters, page: int, text: str, *, label: str = "", current: bool = False) -> str:
        params = filter_params(filters)
        if page > 1:
            params["page"] = str(page)
        if filters.as_of is not None and (page > 1 or filters.view == "search"):
            params["as_of"] = str(filters.as_of)
        path = "/search" if filters.view == "search" else "/"
        href = path + "?" + escape(urlencode(params)) if params else path
        attributes = f' aria-label="{label}"' if label else ""
        if current:
            attributes += ' aria-current="page"'
        return f'<a href="{href}" data-page="{page}"{attributes}>{text}</a>'

    def render_results(filters: RegisterFilters, page: int) -> str:
        anchor = filters.as_of if filters.as_of is not None else ""
        description = filters.time_label if filters.view == "search" else "Live passages · archived history available in Search"
        if filters.start_ms is not None or filters.end_ms is not None:
            def local_time(value):
                return format_timestamp(value, filters.zone, fallback="Any time")
            description += f" · {local_time(filters.start_ms)} → {local_time(filters.end_ms - 1 if filters.end_ms is not None else None)}"
        window_note = f'<p class="time-window-summary">{escape(description)} · {escape(str(filters.zone))}</p>'
        result_data = f'data-register-page="{{page}}" data-time-anchor="{anchor}" data-time-label="{escape(filters.time_label)}"'
        rows, total, page = store.passage_page(filters.plate, filters.camera, page, REGISTER_PAGE_SIZE,
                                              start_ms=filters.start_ms, end_ms=filters.end_ms,
                                              registration=filters.registration, include_archives=filters.view == "search")
        if filters.view == "search":
            window_note += ('<p class="time-window-summary" data-archive-scope>'
                            'Search scope: live passages and matching quarterly archives. Ignored reads stay hidden. '
                            'A required unavailable archive stops the search instead of returning incomplete results.</p>')
        if not rows:
            empty_mode = "Search results · fixed until you search again" if filters.view == "search" else "Live updates"
            return f'<div {result_data.format(page=1)}>{window_note}<p class="register-live muted">{empty_mode}</p><p role="status">No matching passages.</p></div>'
        history_days = rows[0]["history_days"]
        history_help = help_tip("unregistered-history", "Previous Site Unregistered passes",
            f"Shown only for currently unregistered vehicles. Counts earlier unregistered passages for this plate across all cameras in the {history_days} days ending at this row's read time, excluding this passage. Zero means no confirmed earlier unregistered passage in that window. A dash on a registered vehicle means history is hidden. Unknown means no reliable historical classification. Counts use retained passage records; later CSV imports do not rewrite the recorded status. Hide this column using the History checkbox.")
        first = (page - 1) * REGISTER_PAGE_SIZE + 1
        last = (total + REGISTER_PAGE_SIZE - 1) // REGISTER_PAGE_SIZE
        caption = f"Showing {first}–{first + len(rows) - 1} of {total:,} passages · {escape(str(filters.zone))}"
        live = ("Search results · fixed until you search again" if page == 1 else page_link(filters, 1, "First results")) if filters.view == "search" else ("Live updates" if page == 1 else page_link(filters, 1, "Return to live"))
        top = f'<div class="register-page-bar"><span class="register-live muted">{live}</span>{pagination(filters, page, last, "top")}</div>'
        bottom = f'<div class="register-page-bar">{pagination(filters, page, last, "bottom")}</div>' if last > 1 else ""
        result = []
        for row in rows:
            link = f"/passages/{row['id']}"
            plate_text = escape(row["plate"])
            registered = "true" if row["registered"] else "false"
            registration = STATUS_LABELS[row["site_status"]]
            conflict_badge = '<span class="directory-conflict">Shared authorisation conflict</span>' if row["registration_conflict"] else ""
            people = row["cardholders"]
            team_name = row.get("team_name", "")
            def person_cell(key, label):
                if team_name:
                    if key == "name":
                        return (f'<td data-column="name"><a class="team-vehicle" href="{link}" '
                                'title="Manually assigned team. Site Registered; blacklist alerts take priority. Vehicle details retain imported cardholders and PSF numbers.">'
                                f'Team vehicle: {escape(team_name)}</a></td>')
                    return '<td data-column="psf" title="Team vehicle. View vehicle details for imported PSF numbers."></td>'
                if key == "name" and row["shared_vehicle"]:
                    return (f'<td data-column="name"><a class="shared-vehicle" href="{link}" '
                            'title="Linked to multiple cardholder records in the current import. View vehicle details for all names and PSF numbers.">Shared vehicle</a></td>')
                values = list(dict.fromkeys(person[key] or "—" for person in people))
                if not values:
                    values = ["Unknown" if key == "name" and row["site_status"] == "unregistered" else "—"]
                content = "".join(f'<span class="directory-person" title="{escape(value)}">{escape(value)}</span>' for value in values[:3])
                if len(values) > 3:
                    content += f'<a href="{link}">+{len(values)-3} more</a>'
                return f'<td data-column="{label}">{content}</td>'
            people_cells = person_cell("name", "name") + person_cell("psf", "psf")
            blacklisted = "true" if row["blacklisted"] else "false"
            blacklist_badge = f'<span class="blacklist-badge" title="{escape(TERMINOLOGY_HELP["blacklisted"])}">⚠ Blacklisted</span>' if row["blacklisted"] else ""
            archive_badge = '<span class="archive-badge" title="Stored in a quarterly archive. Photo availability follows the separate photo retention setting.">Archive</span>' if row.get("archived") else ""
            photo_label = "Image expired" if row["photo_expired"] else "No image"
            photo = f'<span class="photo no-photo muted">{photo_label}</span>'
            if row["photo_id"]:
                photo = (f'<a href="{link}"><img class="photo" src="/images/{row["photo_id"]}" '
                         f'alt="Vehicle image for {plate_text}" loading="lazy" decoding="async"></a>')
            capture = datetime.fromtimestamp(row["capture_ms"] / 1000, filters.zone)
            date = capture.strftime("%d/%m/%Y")
            time = format_time(capture)
            camera_name = escape(CAMERA_NAMES.get(row["camera"], row["camera"]))
            cells = "".join(f'<td data-column="{key}">{escape(row[key]) if row[key] else "—"}</td>'
                            for key in VEHICLE_COLUMNS)
            count, unknown = row["unregistered_passes"], row["history_unknown"]
            recorded = STATUS_LABELS.get(row["site_status_at_read"], "Unknown")
            if row["site_status"] != "unregistered":
                history_cell = f'<td class="passage-history muted" data-column="history" title="Currently {registration}; Site Unregistered history is hidden.">—</td>'
            else:
                history_title = escape(f"{count} confirmed previous unregistered passages in {history_days} days before this read; this passage is excluded. "
                                       f"{unknown} earlier passages have unknown historical status.")
                history_cell = (f'<td class="passage-history" data-column="history" data-unregistered-count="{count}" data-history-unknown="{unknown}" title="{history_title}">'
                                f'<strong>{count if count or not unknown else "—"}</strong>'
                                f'{f"<span class=history-unknown>{unknown} unknown</span>" if unknown else ""}</td>')
            result.append(f'''<tr data-registered="{registered}" data-blacklisted="{blacklisted}" data-site-status="{row['site_status']}"><td>{photo}</td>
                <td class="registration"><a href="{link}">{plate_text}</a>{blacklist_badge}{archive_badge}<span class="registration-status" title="{escape(TERMINOLOGY_HELP[row['site_status']])} At first receipt: {recorded}.">{registration}</span>{conflict_badge}</td>
                {people_cells}{history_cell}<td data-column="camera">{camera_name}</td>
                <td data-column="direction">{escape(row["direction"].title())}</td><td data-column="view">{escape(row["vehicle_view"].title())}</td>
                <td>{date}</td><td><time datetime="{capture.isoformat(timespec='seconds')}" title="Device capture time · {capture.strftime('%Z %z')}">{time}</time></td>{cells}</tr>''')
        headings = "".join(f'<th scope="col" data-column="{key}">{key.title()}</th>' for key in VEHICLE_COLUMNS)
        capture_help = help_tip('capture-time', 'Capture time',
            'Time supplied by the device in its capture_timestamp field, shown in the configured display time zone to seconds. '
            'A passage uses its earliest device capture. Exports also include when the server first stored the passage. '
            'Synchronise cameras and the PlateLog server to your approved NTP source.')
        return f'''<div {result_data.format(page=page)}>{window_note}{top}<p id="register-summary" class="muted">{caption}</p>
            <div class="scroll"><table aria-labelledby="register-summary">
            <thead><tr><th scope="col">Image</th><th scope="col">Vehicle Registration {term_tip('log-registration', 'plate')}</th>
            <th scope="col" data-column="name">Name {term_tip('log-name', 'name')}</th>
            <th scope="col" data-column="psf">PSF # {term_tip('log-psf', 'psf')}</th>
            <th scope="col" class="history-heading" data-column="history"><span class="history-label">Previous Site Unregistered<span class="history-window">passes · {history_days} days</span></span> {history_help}</th>
            <th scope="col" data-column="camera">Camera</th>
            <th scope="col" data-column="direction" title="In or Out from the camera's latest known movement direction. A New packet remains Unknown until Update or Lost supplies a direction. Front or Rear is separate.">Direction</th>
            <th scope="col" data-column="view" title="Front or Rear from the camera's latest known vehicle_info.view value. Missing or unsupported values are Unknown; view is not inferred from movement direction.">View</th>
            <th scope="col" title="Earliest device capture date in this passage, in the configured display time zone.">Capture date</th>
            <th scope="col">Capture time {capture_help}</th>{headings}</tr></thead>
            <tbody>{"".join(result)}</tbody></table></div>{bottom}</div>'''

    @app.get("/register/results", response_class=HTMLResponse, dependencies=signed_in)
    def register_results(filters: Annotated[RegisterFilters, Depends(filters_for_request)], page: int = Query(1, ge=1)):
        return render_results(filters, page)

    export_progress = {}
    export_cancellations = {}
    export_owners = {}
    export_progress_lock = Lock()

    @app.get("/register/export/status/{export_id}", dependencies=signed_in)
    def export_status(request: Request, export_id: str):
        with export_progress_lock:
            state = export_progress.get(export_id) if re.fullmatch(r"[a-f0-9]{32}", export_id) else None
            if state is None or export_owners.get(export_id) != request.state.auth_owner:
                raise HTTPException(404, "Export is not active.")
            return dict(state)

    @app.post("/register/export/cancel/{export_id}", dependencies=signed_in)
    def cancel_export(request: Request, export_id: str):
        require_form_origin(request)
        with export_progress_lock:
            event = export_cancellations.get(export_id) if re.fullmatch(r"[a-f0-9]{32}", export_id) else None
            if event is None or export_owners.get(export_id) != request.state.auth_owner:
                raise HTTPException(404, "Export is not active.")
            event.set()
        return {"cancelled": True}

    @app.get("/register/export", dependencies=signed_in)
    async def export_register(request: Request, filters: Annotated[RegisterFilters, Depends(filters_for_request)],
                              photos: bool = Query(False),
                              export_id: str = Query("", max_length=32, pattern=r"^(?:[a-f0-9]{32})?$")):
        include_ignored = True
        def reject(message: str, *, photo_fallback: bool = False, busy: bool = False) -> HTMLResponse:
            params = filter_params(filters)
            if filters.view == "search" and filters.as_of is not None:
                params["as_of"] = str(filters.as_of)
            path = "/search" if filters.view == "search" else "/"
            back = path + "?" + escape(urlencode(params)) if params else path
            links = f'<a href="{back}">Back to {"Search results" if filters.view == "search" else "Live"}</a>'
            if photo_fallback:
                if filters.as_of is not None:
                    params["as_of"] = str(filters.as_of)
                no_photos = escape(urlencode({**params, "photos": "false", "include_ignored": str(include_ignored).lower()}))
                links = f'<a href="/register/export?{no_photos}">Export without photos</a> · ' + links
            content = f'<section><h2>Excel export</h2><p>{escape(message)}</p><p>{links}</p></section>'
            return HTMLResponse(register_page(request, "Export", content), status_code=429 if busy else 400,
                                headers={"Retry-After": "5"} if busy else None)

        if not _excel_export_lock.acquire(blocking=False):
            return reject("Another Excel export is being prepared. Wait a moment and try again.", busy=True)
        record_post_activity(store, request, "export", "requested")
        cancelled = Event()
        last_access_check = float("-inf")
        if export_id:
            with export_progress_lock:
                export_cancellations[export_id] = cancelled
                export_owners[export_id] = request.state.auth_owner
        def check_cancelled():
            nonlocal last_access_check
            if cancelled.is_set():
                raise PhotoPreparationCancelled("Export cancelled.")
            now = time.monotonic()
            if now - last_access_check >= .25:
                if not request.state.authentication_valid():
                    raise HTTPException(401, "Sign in again before exporting.")
                last_access_check = now
        def progress(stage, completed=0, total=0):
            if export_id:
                with export_progress_lock:
                    export_progress[export_id] = {"stage": stage, "completed": completed, "total": total}
        progress("Reading matching passages")
        def generate():
            try:
                check_cancelled()
                rows = store.export_passages(filters.plate, filters.camera, REPORT_LIMIT,
                                             start_ms=filters.start_ms, end_ms=filters.end_ms,
                                             registration=filters.registration, include_ignored=include_ignored, include_archives=True)
                if rows is None:
                    return reject(f"More than {REPORT_LIMIT:,} passages match. Choose a shorter time range and try again.")
                check_cancelled()
                def prepared():
                    ids = [row["photo_id"] for row in rows]
                    paths = store.image_paths(ids)
                    for number, item in enumerate(prepare_photos(ids, paths, cancel_event=cancelled), 1):
                        check_cancelled(); progress("Preparing vehicle photos", number, len(rows))
                        yield item
                def render(part_rows, part_photos, index, count, total_rows):
                    check_cancelled(); progress(f"Writing workbook {index} of {count}", len(rows), len(rows))
                    return excel_report(part_rows, filters, filters.zone, store.image_path, include_photos=photos,
                                        prepared_photos=part_photos if photos else None, part_info=(index, count, total_rows),
                                        include_ignored=include_ignored)
                download = build_export(rows, render, include_photos=photos,
                                        prepared_photos=prepared() if photos else None,
                                        row_limit=REPORT_LIMIT, photo_limit=PHOTO_LIMIT, photo_budget=PHOTO_BUDGET,
                                        check_cancelled=check_cancelled)
                check_cancelled()
                record_event(store.database.parent, "excel.completed", "web", passages=len(rows), bytes=len(download.data))
                return Response(download.data, media_type=download.media_type,
                                headers={"Content-Disposition": f'attachment; filename="{download.filename}"'})
            except ArchiveUnavailable:
                return archive_unavailable_response(request)
            except (ReportTooLarge, ExportLimitError) as error:
                return reject(f"{error} Export without photos or choose a shorter time range.", photo_fallback=True)
            except PhotoPreparationCancelled:
                return Response(status_code=499)
            finally:
                if export_id:
                    with export_progress_lock:
                        export_progress.pop(export_id, None)
                        export_cancellations.pop(export_id, None)
                        export_owners.pop(export_id, None)
                _excel_export_lock.release()
        task = asyncio.create_task(run_in_threadpool(generate))
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=.2)
                if not done and await request.is_disconnected():
                    cancelled.set()
            response = await task
            if not request.state.authentication_valid():
                raise HTTPException(401, "Sign in again before exporting.")
            record_post_activity(store, request, "export", "success" if response.status_code == 200 else "cancelled" if response.status_code == 499 else "failed")
            return response
        except HTTPException:
            record_post_activity(store, request, "export", "denied")
            raise
        except asyncio.CancelledError:
            cancelled.set()
            with suppress(Exception):
                await asyncio.shield(task)
            raise

    @app.get("/passages/{passage_id}", response_class=HTMLResponse, dependencies=signed_in)
    def passage(request: Request, passage_id: str, history_page: int = Query(1, ge=1),
                all_history: bool = Query(False), history_anchor: str | None = Query(None, max_length=80)):
        if not re.fullmatch(ID_PATTERN, passage_id):
            raise HTTPException(404, "Passage not found")
        try:
            vehicle_history = store.vehicle_history(passage_id, history_page, all_history=all_history, anchor=history_anchor)
        except ArchiveUnavailable:
            return archive_unavailable_response(request)
        except ValueError as exc:
            if not request.state.admin_authenticated:
                selected = store.detail(passage_id)
                if selected is None or selected.get('ignored'):
                    raise HTTPException(404, "Passage not found") from exc
            raise HTTPException(400, str(exc)) from exc
        if vehicle_history is None:
            raise HTTPException(404, "Passage not found")
        detail = vehicle_history['selected_detail']
        if detail.get("ignored") and not request.state.admin_authenticated:
            raise HTTPException(404, "Passage not found")
        plate = escape(detail["plate"])
        camera = escape(CAMERA_NAMES.get(detail["camera"], detail["camera"]))
        heading = f'<p><a href="/">Back to passages</a></p><section><h2>{plate}</h2><p class="muted">{camera} · {escape(detail["direction"].title())}</p></section>'
        if detail.get("archived"):
            heading += '<p class="notice">Archived passage. This record is retained in a quarterly archive; photo retention is independent.</p>'
        if detail.get("ignored"):
            heading += f'<section class="notice"><h2>Ignored read</h2><p>{escape(detail["ignored_reason"]) or "No reason provided."}</p><p>Hidden from the operator plate log. Evidence is retained under the normal retention policy.</p></section>'
        if detail["blacklisted"]:
            reason = escape(detail["blacklist_reason"]) or "No reason provided. Contact an administrator for instructions."
            heading += f'''<section class="blacklist-alert" aria-label="Blacklist reason and operator instructions">
                <h2>⚠ Blacklisted vehicle {term_tip('detail-blacklisted', 'blacklisted')}</h2><p class="blacklist-reason">{reason}</p></section>'''
        directory_rows = "".join(f'<tr><td>{escape(person["name"]) or "—"}</td><td>{escape(person["psf"]) or "—"}</td>'
                                 f'<td>{"Yes" if person["authorised"] else "No"}</td></tr>'
                                 for person in detail["cardholders"])
        conflict = '<p class="directory-conflict">Shared authorisation conflict: this registration appears on both Yes and No records. Site Registered takes precedence.</p>' if detail["registration_conflict"] else ""
        heading += f'<section><h2>{STATUS_LABELS[detail["site_status"]]} {term_tip("detail-site-status", detail["site_status"])}</h2>{conflict}'
        if detail.get("team_name"):
            heading += (f'<p class="team-vehicle">Team vehicle: {escape(detail["team_name"])}</p>'
                        '<p class="muted">This manual Team assignment makes the vehicle Site Registered even when imported Authorised is No. Blacklisting still takes priority. Imported cardholders and their source authorisation remain below.</p>')
        if directory_rows:
            heading += f'<p>Linked cardholders from the current import. Driver identity is not verified by a plate read.</p><div class="scroll"><table><thead><tr><th>Name {term_tip("detail-name", "name")}</th><th>PSF # {term_tip("detail-psf", "psf")}</th><th>Imported Authorised {term_tip("detail-authorised", "authorised")}</th></tr></thead><tbody>{directory_rows}</tbody></table></div>'
        else:
            heading += '<p>No cardholder details are available in the current import.</p>'
        heading += '</section>'
        history = []
        photos = []
        for packet in detail["history"]:
            state = escape(packet["state"].title())
            read = escape(packet["plate"])
            captured = timestamp(packet["capture_ms"], register_zone())
            received = timestamp(packet["received_ms"], register_zone())
            history.append(f'<tr><td>{state}</td><td>{read}</td><td>{escape(packet["direction"].title())}</td><td>{captured}</td><td>{received}</td></tr>')
            for image in packet["images"]:
                photos.append(f'''<figure><img src="/images/{image['id']}" alt="Vehicle photo">
                    <figcaption class="muted">{state} packet · {read} · {captured}</figcaption></figure>''')
        no_photo = "<p>Image expired.</p>" if detail["photo_expired"] else "<p>No photo received.</p>"
        return register_page(request, detail["plate"], heading + f'''<section><h2>Photos</h2>{"".join(photos) or no_photo}</section>'''
            + render_history(passage_id, vehicle_history, register_zone(), CAMERA_NAMES) + f'''
            <section><h2>Packet history</h2><p class="muted">Device time comes from the camera payload. Server time records when PlateLog stored each packet. Both are shown to the minute in {escape(str(register_zone()))}.</p><div class="scroll"><table><thead><tr><th>Event</th><th>Plate read</th><th>Direction</th><th>Device capture time</th><th>Server received time</th></tr></thead>
            <tbody>{"".join(history)}</tbody></table></div></section>''')

    @app.get("/images/{image_id}", dependencies=signed_in)
    def image(request: Request, image_id: str):
        if re.fullmatch(ID_PATTERN, image_id) and store.image_is_ignored(image_id) and not request.state.admin_authenticated:
            raise HTTPException(404, "Image not found")
        path = store.image_path(image_id) if re.fullmatch(ID_PATTERN, image_id) else None
        if path is None:
            raise HTTPException(404, "Image not found")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/images/{image_id}/thumbnail", dependencies=signed_in)
    def image_thumbnail(request: Request, image_id: str):
        if not re.fullmatch(ID_PATTERN, image_id) or (store.image_is_ignored(image_id) and not request.state.admin_authenticated):
            raise HTTPException(404, "Image not found")
        path = store.image_path(image_id)
        if path is None:
            raise HTTPException(404, "Image not found")
        try:
            thumbnail = export_thumbnail(path)
        except (OSError, Image.DecompressionBombError):
            thumbnail = None
        if thumbnail is None:
            raise HTTPException(404, "Image not found")
        return Response(thumbnail[0], media_type="image/jpeg")

    return app
