"""Evaluate saved alarm candidates and deliver VAPIX and/or SMTP actions once."""

import base64
import http.client
import re
import ssl
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode, urlsplit
from xml.etree import ElementTree

from .email_alerts import DEFAULT_SUBJECT, recipients, send_alarm_email, subject_template
from .diagnostics import record_event
from .vapix_credentials import resolve_vapix_password

if TYPE_CHECKING:
    from .store import Store

ALARM_MODES = {"off": "Off", "log": "Log only", "live": "Live"}
ALARM_TRIGGERS = {"registered": "Site Registered", "offboarded": "Offboarded User",
                  "unregistered": "Site Unregistered", "blacklisted": "Blacklisted"}
ALARM_ACTIONS = {"vapix": "VAPIX", "smtp": "Email (SMTP)", "both": "VAPIX + Email"}
ALL_CAMERAS = "*"
ACTIVATE_PATH = "/axis-cgi/virtualinput/activate.cgi"
OUTPUT_PATH = "/axis-cgi/io/port.cgi"
SETTLE_MS = 2_000
MAX_LIVE_AGE_MS = 60_000
MAX_LIVE_FUTURE_MS = 5_000
MAX_PULSE_SECONDS = 30
MAX_COMMAND_LENGTH = 768
SECRET_PREFIX = "PLATELOG_AXIS_RELAY_PASSWORD_"
VIRTUAL_INPUT_NAMESPACE = "{http://www.axis.com/vapix/http_cgi/virtualinput1}"
AXIS_TIMEOUT = 3
MAX_REPLY_BYTES = 16_384


@dataclass(frozen=True)
class AlarmRule:
    mode: str
    trigger: str
    module: str
    virtual_input: int
    pulse_seconds: int
    username: str
    secret_name: str
    action: str = "vapix"
    email_recipients: str = ""
    email_subject: str = DEFAULT_SUBJECT
    pulse_kind: str = "virtual"
    include_tester: bool = False


def module_address(value: str) -> str:
    host, separator, port = value.strip().lower().removeprefix("https://").partition(":")
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if len(host) > 253 or not re.fullmatch(rf"{label}(?:\.{label})*", host):
        raise ValueError("Use an Axis hostname or IPv4 address in the command, with an optional HTTPS port.")
    if separator:
        if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
            raise ValueError("Use a valid HTTPS port in the command.")
        if int(port) != 443:
            return f"{host}:{int(port)}"
    return host


def parse_rule(fields: dict[str, str]) -> AlarmRule:
    if fields.get("include_tester", "") not in {"", "yes"}:
        raise ValueError("Use the Include Tester checkbox to include test events.")
    include_tester = fields.get("include_tester") == "yes"
    mode = fields.get("mode", "")
    trigger = fields.get("trigger", "")
    if mode not in ALARM_MODES:
        raise ValueError("Choose Off, Log only or Live.")
    if trigger not in ALARM_TRIGGERS:
        raise ValueError("Choose Site Registered, Offboarded User, Site Unregistered or Blacklisted.")
    action = fields.get("action", "vapix")
    if action not in ALARM_ACTIONS:
        raise ValueError("Choose VAPIX, Email (SMTP), or VAPIX + Email.")
    email_recipients = recipients(fields.get("email_recipients", "")) if action != "vapix" else ""
    email_subject = subject_template(fields.get("email_subject", "")) if action != "vapix" else DEFAULT_SUBJECT
    if mode == "live" and action != "vapix" and not email_recipients:
        raise ValueError("Add at least one email recipient before choosing Live.")
    if action == "smtp":
        return AlarmRule(mode, trigger, "", 1, 1, "", "", action, email_recipients, email_subject,
                         include_tester=include_tester)
    username = fields.get("username", "").strip()
    secret_name = fields.get("secret_name", "").strip()
    if username and not re.fullmatch(r"[!-9;-~]{1,128}", username):
        raise ValueError("Enter an Axis operator username without spaces or colons.")
    if secret_name and not re.fullmatch(rf"{SECRET_PREFIX}[A-Z0-9_]{{1,48}}", secret_name):
        raise ValueError(f"Use a password environment variable beginning with {SECRET_PREFIX}.")
    command = fields.get("command", "").strip()
    if not command and mode != "live":
        return AlarmRule(mode, trigger, "", 1, 1, username, secret_name, action, email_recipients, email_subject,
                         include_tester=include_tester)
    if (not command or len(command) > MAX_COMMAND_LENGTH or not command.isascii()
            or any(char.isspace() or ord(char) < 32 for char in command)):
        raise ValueError("Paste the full HTTPS VAPIX URL for a timed virtual input or physical output.")
    try:
        parts = urlsplit(command)
        query = parse_qs(parts.query, strict_parsing=True, max_num_fields=3)
    except ValueError as exc:
        raise ValueError("Paste the full HTTPS VAPIX URL for a timed virtual input or physical output.") from exc
    if parts.scheme != "https" or "#" in command or "@" in parts.netloc or not parts.netloc:
        raise ValueError("Use an HTTPS activation URL without credentials or a fragment.")
    if parts.path == OUTPUT_PATH:
        values = query.get("action", [])
        match = re.fullmatch(r"([0-9]{1,2}):/([0-9]{1,5})\\", values[0]) if len(values) == 1 else None
        if set(query) != {"action"} or not match:
            raise ValueError("Use one timed output pulse: action=2%3A%2F2000%5C for output 2, two seconds, then inactive.")
        port, milliseconds = map(int, match.groups())
        if not 1 <= port <= 64 or not 1000 <= milliseconds <= MAX_PULSE_SECONDS * 1000 or milliseconds % 1000:
            raise ValueError(f"Use output 1–64 and a whole-second pulse from 1 to {MAX_PULSE_SECONDS} seconds, ending inactive.")
        return AlarmRule(mode, trigger, module_address(parts.netloc), port, milliseconds // 1000, username, secret_name,
                         action, email_recipients, email_subject, "output", include_tester)
    if parts.path != ACTIVATE_PATH:
        raise ValueError("Use a timed virtual-input activation or /axis-cgi/io/port.cgi output pulse URL.")
    if set(query) != {"schemaversion", "port", "duration"} or query["schemaversion"] != ["1"]:
        raise ValueError("Include schemaversion=1, port and duration in the VAPIX URL.")

    def number(key: str, maximum: int, message: str) -> int:
        values = query[key]
        if len(values) != 1 or not re.fullmatch(r"[0-9]{1,2}", values[0]) or not 1 <= int(values[0]) <= maximum:
            raise ValueError(message)
        return int(values[0])

    virtual_input = number("port", 64, "Enter a VAPIX port from 1 to 64.")
    pulse_seconds = number("duration", MAX_PULSE_SECONDS, f"Use a VAPIX duration from 1 to {MAX_PULSE_SECONDS} seconds.")
    return AlarmRule(mode, trigger, module_address(parts.netloc), virtual_input, pulse_seconds, username, secret_name,
                     action, email_recipients, email_subject, include_tester=include_tester)


def pulse_path(virtual_input: int, seconds: int, pulse_kind: str = "virtual") -> str:
    if pulse_kind == "output":
        return OUTPUT_PATH + "?" + urlencode({"action": f"{virtual_input}:/{seconds * 1000}\\"})
    if pulse_kind != "virtual":
        raise ValueError("Unknown Axis pulse kind.")
    query = urlencode({"schemaversion": 1, "port": virtual_input, "duration": seconds})
    return f"{ACTIVATE_PATH}?{query}"


def pulse_axis(module: str, virtual_input: int, seconds: int, username: str, secret_name: str, *,
               data_dir: Path | None = None, camera: str | None = None, pulse_kind: str = "virtual") -> tuple[str, str]:
    if pulse_kind == "output":
        return pulse_output(module, virtual_input, seconds, username, secret_name, data_dir=data_dir, camera=camera)
    if pulse_kind != "virtual":
        return "failed", "Unknown Axis pulse kind; no command sent."
    password = resolve_vapix_password(secret_name, data_dir=data_dir)
    if not password:
        return "failed", "The PlateLog service cannot read the configured Axis password."
    basic = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    with closing(http.client.HTTPSConnection(module, timeout=AXIS_TIMEOUT, context=ssl.create_default_context())) as axis:
        try:
            axis.connect()
        except ssl.SSLCertVerificationError as exc:
            if data_dir is not None:
                record_event(data_dir, "alarm.failed", "alarms", level="error", error=exc, camera=camera, channel="vapix")
            return "failed", "The Axis device's HTTPS certificate could not be verified."
        except OSError as exc:
            if data_dir is not None:
                record_event(data_dir, "alarm.failed", "alarms", level="error", error=exc, camera=camera, channel="vapix")
            return "failed", "Could not connect to the Axis device over HTTPS."
        try:
            axis.request("GET", pulse_path(virtual_input, seconds),
                         headers={"Authorization": f"Basic {basic}", "Accept": "text/xml", "Cache-Control": "no-store"})
            with axis.getresponse() as response:
                if response.status in {401, 403}:
                    return "failed", "Axis rejected the operator credentials or permissions."
                if response.status != 200:
                    return "unconfirmed", f"Axis returned HTTP {response.status}."
                body = response.read(MAX_REPLY_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:
            if data_dir is not None:
                record_event(data_dir, "alarm.failed", "alarms", level="error", error=exc, camera=camera, channel="vapix")
            return "unconfirmed", "Axis did not confirm the request."

    if len(body) <= MAX_REPLY_BYTES and b"<!DOCTYPE" not in body:
        try:
            reply = ElementTree.fromstring(body)
        except ElementTree.ParseError:
            pass
        else:
            ns = VIRTUAL_INPUT_NAMESPACE
            if reply.tag == f"{ns}VirtualInputResponse":
                changed = (reply.findtext(f"{ns}Success/{ns}ActivateSuccess/{ns}StateChanged") or "").strip()
                if changed in {"true", "1"}:
                    return "accepted", "Axis confirmed activation of the virtual input."
                if changed in {"false", "0"}:
                    return "accepted", "Axis accepted the request and the input was already active."
                error = reply.findtext(f"{ns}Error/{ns}GeneralError/{ns}ErrorCode", "").strip()
                if re.fullmatch(r"[0-9]{1,5}", error):
                    return "failed", f"Axis rejected the activation (error {error})."
    return "unconfirmed", "Axis returned an unexpected activation response."


def pulse_output(module: str, port: int, seconds: int, username: str, secret_name: str, *,
                 data_dir: Path | None = None, camera: str | None = None) -> tuple[str, str]:
    """One camera-timed physical pulse, with read-only guards and no resend."""
    if type(port) is not int or type(seconds) is not int or not 1 <= port <= 64 or not 1 <= seconds <= MAX_PULSE_SECONDS:
        return "failed", "Invalid timed output pulse; no command sent."
    password = resolve_vapix_password(secret_name, data_dir=data_dir)
    if not password:
        return "failed", "The PlateLog service cannot read the configured Axis password."
    basic = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    headers = {"Authorization": f"Basic {basic}", "Accept": "text/plain", "Cache-Control": "no-store"}
    attempted = False
    with closing(http.client.HTTPSConnection(module, timeout=AXIS_TIMEOUT, context=ssl.create_default_context())) as axis:
        def get(path: str) -> tuple[int, bytes]:
            axis.request("GET", path, headers=headers)
            with axis.getresponse() as response:
                body = response.read(MAX_REPLY_BYTES + 1)
                if len(body) > MAX_REPLY_BYTES:
                    raise ValueError("Oversized Axis output response")
                return response.status, body.strip()

        try:
            axis.connect()
            direction = get(f"{OUTPUT_PATH}?checkdirection={port}")
            if direction != (200, f"port{port}=output".encode()):
                return "failed", "Axis did not confirm this port is an output; no pulse sent."
            state = get(f"{OUTPUT_PATH}?checkactive={port}")
            if state == (200, f"port{port}=active".encode()):
                return "held", "The Axis output is already active; no pulse sent."
            if state != (200, f"port{port}=inactive".encode()):
                return "failed", "Axis did not confirm the output is inactive; no pulse sent."
            axis.timeout = AXIS_TIMEOUT + seconds
            if axis.sock is not None:
                axis.sock.settimeout(axis.timeout)
            started = time.monotonic()
            attempted = True
            status, body = get(pulse_path(port, seconds, "output"))
            if status in {401, 403}:
                return "failed", "Axis rejected the operator credentials or permissions."
            if status != 200 or body:
                return "unconfirmed", "Axis did not confirm the timed output request; it will not be resent."
            # Allow a small margin for devices that acknowledge before the I/O
            # timer starts; the camera still receives the exact requested time.
            time.sleep(max(0, seconds + 0.1 - (time.monotonic() - started)))
            axis.timeout = AXIS_TIMEOUT
            if axis.sock is not None:
                axis.sock.settimeout(AXIS_TIMEOUT)
            if get(f"{OUTPUT_PATH}?checkactive={port}") == (200, f"port{port}=inactive".encode()):
                return "accepted", f"Axis accepted the {seconds}-second output {port} pulse and reports it inactive."
            return "unconfirmed", "Axis accepted the pulse but did not confirm the output is inactive; no resend or extra command sent."
        except (OSError, http.client.HTTPException, ValueError) as exc:
            if data_dir is not None:
                record_event(data_dir, "alarm.failed", "alarms", level="error", error=exc, camera=camera, channel="vapix")
            return ("unconfirmed", "Axis did not confirm the output pulse; it will not be resent.") if attempted else (
                "failed", "Could not verify the Axis output over trusted HTTPS; no pulse sent.")


def run_due_alarms(store: "Store", now_ms: int | None = None, *, display_zone: str = "UTC") -> None:
    for _ in range(16):
        now = time.time_ns() // 1_000_000 if now_ms is None else now_ms
        claimed = store.claim_alarm(now)
        if claimed is None:
            return
        if claimed["result"] == "dispatching":
            deliveries = {}
            if claimed["action"] in {"vapix", "both"}:
                deliveries["vapix"] = pulse_axis(claimed["module"], claimed["virtual_input"], claimed["pulse_seconds"],
                                                  claimed["username"], claimed["secret_name"], data_dir=store.database.parent, camera=claimed["camera"],
                                                  **({"pulse_kind": "output"} if claimed["pulse_kind"] == "output" else {}))
                store.record_alarm_delivery(claimed["passage_id"], "vapix", *deliveries["vapix"])
            if claimed["action"] in {"smtp", "both"}:
                zone = store.setting("display_timezone") or display_zone
                deliveries["smtp"] = send_alarm_email(claimed["smtp_config"], claimed, zone, data_dir=store.database.parent)
                store.record_alarm_delivery(claimed["passage_id"], "smtp", *deliveries["smtp"])
            outcomes = {entry[0] for entry in deliveries.values()}
            result = outcomes.pop() if len(outcomes) == 1 else "partial"
            detail = " ".join(f'{"VAPIX" if action == "vapix" else "Email"}: {text}'
                               for action, (_, text) in deliveries.items())
            store.finish_alarm(claimed["passage_id"], result, detail)
            for channel, (outcome, message) in deliveries.items():
                code = re.search(r"\(error ([0-9]{1,5})\)", message)
                status = re.search(r"(?:HTTP |code )([0-9]{3})", message)
                record_event(store.database.parent, "alarm.delivery", "alarms", camera=claimed["camera"], channel=channel,
                             outcome=outcome, level="error" if outcome in {"failed", "unconfirmed", "partial"} else "info",
                             device_error_code=int(code[1]) if code else None, status=int(status[1]) if status else None)
