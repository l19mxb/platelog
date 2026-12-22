"""Permanent synthetic camera and an administrator-paired PowerShell sender."""

import hashlib
import io
import json
import os
import re
import secrets
import stat
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from .credentials import password_verifier

TESTER_CAMERA = "platelog-tester"
TESTER_NAME = "Tester (built in)"
CONNECTION_FILE = "PlateLog-Tester.json"


class TesterDisabledError(PermissionError):
    """Commissioning intake was disabled before a packet could be committed."""


VEHICLE_IMAGES = tuple(f"VehicleImages/{name}.jpg" for name in (
    "01-charcoal-wagon", "02-white-sedan", "03-blue-hatchback", "04-silver-suv", "05-red-utility",
    "06-white-van", "07-black-utility", "08-green-crossover", "09-grey-sedan", "10-white-coupe"))
SENDER_FILES = ("Start-AxisSender.ps1", "AxisSender.Core.ps1", "Start-AxisSender.cmd", "AXIS-SENDER.txt",
                "VehicleImages/README.txt", *VEHICLE_IMAGES)


def tester_credentials(directory: Path) -> dict[str, str]:
    """Keep a site-specific, tester-only credential outside the database and diagnostics."""
    path = directory / "tester-credentials.json"
    if not path.exists():
        password = secrets.token_urlsafe(32)
        data = json.dumps({"username": TESTER_CAMERA, "password": password,
                           "verifier": password_verifier(password)}).encode()
        descriptor, temporary = tempfile.mkstemp(prefix=".tester-", dir=directory)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            try:
                # Publish a complete file without replacing another process's key.
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            Path(temporary).unlink(missing_ok=True)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 2048:
            raise ValueError("The Tester credential file is invalid.")
        if os.name != "nt" and info.st_mode & 0o077:
            raise ValueError("The Tester credential file must be readable only by the service account.")
        try:
            config = json.load(source)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("The Tester credential file is invalid.") from exc
    if (not isinstance(config, dict) or config.get("username") != TESTER_CAMERA
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", str(config.get("password", "")))
            or not re.fullmatch(r"[a-f0-9]{32}:[a-f0-9]{128}", str(config.get("verifier", "")))):
        raise ValueError("The Tester credential file is invalid.")
    return config


def tester_uri(hostname: str, port: int) -> str:
    host = f"[{hostname}]" if ":" in hostname else hostname
    target = f"https://{host}:{port}/api/axis/{TESTER_CAMERA}/events"
    parsed = urlsplit(target)
    if (not hostname or parsed.hostname != hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not 1 <= port <= 65535):
        raise ValueError("Use the PlateLog server's HTTPS DNS name to download its Tester.")
    return target


def build_tester_bundle(directory: Path, uri: str, *, examples: Path | None = None,
                        registration_sample: dict | None = None, scenario_samples: dict | None = None) -> bytes:
    parsed = urlsplit(uri)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path != f"/api/axis/{TESTER_CAMERA}/events" or parsed.query or parsed.fragment):
        raise ValueError("The Tester requires its dedicated HTTPS camera endpoint.")
    # Source checkout/Docker/legacy ZIP, then the native Windows handover layout.
    root = Path(__file__).resolve().parents[1]
    candidates = [examples] if examples is not None else [root / "examples", root.parent / "examples"]
    assets = next((path for path in candidates if all((path / name).is_file() for name in SENDER_FILES)), None)
    if assets is None:
        raise OSError("The installed sender files are unavailable. Update the complete PlateLog package.")
    credential = tester_credentials(directory)
    empty = {"total": 0, "plates": []}
    pools = scenario_samples if scenario_samples is not None else {
        "registered": registration_sample if registration_sample is not None else empty,
        "offboarded": empty, "unregistered": empty}
    seen = set()
    for key in ("registered", "offboarded", "unregistered"):
        sample = pools.get(key) if isinstance(pools, dict) else None
        if (not isinstance(sample, dict) or type(sample.get("total")) is not int
                or not isinstance(sample.get("plates"), list) or not 0 <= len(sample["plates"]) <= min(100, sample["total"])
                or any(not isinstance(plate, str) or not re.fullmatch(r"[A-Z0-9]{1,32}", plate) for plate in sample["plates"])
                or len(set(sample["plates"])) != len(sample["plates"]) or seen.intersection(sample["plates"])):
            raise ValueError("The Tester registration sample is invalid.")
        seen.update(sample["plates"])
    files = {name: (assets / name).read_bytes() for name in SENDER_FILES}
    files["LICENSE"] = (root / "LICENSE").read_bytes()
    files[CONNECTION_FILE] = json.dumps({"version": 1, "camera_id": TESTER_CAMERA, "uri": uri,
        "username": credential["username"], "password": credential["password"],
        "registered_sample": pools["registered"], "offboarded_sample": pools["offboarded"],
        "unregistered_sample": pools["unregistered"]}, indent=2).encode()
    files["TESTER-START-HERE.txt"] = (
        "PlateLog Tester\n\n"
        "1. Confirm the ZIP came from the approved PlateLog Admin site. If Windows marks the ZIP and "
        "IT policy permits it, use Unblock in the ZIP's Properties before extraction.\n"
        "2. Extract the whole ZIP and double-click Start-AxisSender.cmd. "
        "The launcher uses RemoteSigned for its PowerShell process.\n"
        "3. If Windows policy or Smart App Control requires trusted code, ask IT for an approved "
        "signed Tester and launch method. A launch error stays visible in the console.\n\n"
        "The server, camera port and dedicated Tester credential are already configured. The default camera port is 8766.\n"
        "Use a workstation that can reach the camera port and trusts the server HTTPS certificate.\n"
        "For a PlateLog-generated certificate, ask IT for the approved public certificate and workstation trust steps.\n"
        "Enter vehicle details or choose Random vehicle. Tick Attach a random JPG to use the ten included blank-plate photos,\n"
        "or choose your own image folder or a single JPEG, then Send passage.\n"
        "Direction and View select In/Out and Front/Rear independently. Each passage sends New then Update,\n"
        "with one shared track and the photo only on New, so PlateLog records one vehicle passage.\n"
        "Preview packet selects New or Update; Copy JSON and Save JSON contain that one complete wire packet.\n"
        "Set Interval (seconds) from 1 to 3600 before starting auto-send. The default is 5.\n"
        "Start auto-send sends a random vehicle now, then at the selected interval, cycling all four direction/view combinations.\n"
        "Stop auto-send prevents further passages. The current passage may finish; errors stop the stream without retry.\n"
        "Tick Mix in registered plates and Include offboarded vehicles to cycle Site Registered, Offboarded User and Site Unregistered.\n"
        "Each option needs that type of imported record. Names and PSF numbers are looked up by PlateLog, not sent by the camera.\n"
        "Unknown samples are absent from the directory when downloaded. Import vehicles, then download Tester again.\n"
        "Registration samples are a snapshot: download again after the imported list changes.\n"
        "Vehicle details and photos remain simulated, even when a registration is real.\n"
        "Passes appear under platelog-tester. An Admin must select Tester only, or All cameras and Include Tester, to match test events.\n"
        "Included test events can operate outputs or send email in Live mode. Start in Log only.\n"
        "This folder contains a Tester credential and may contain real registration samples. Keep it within your test team.\n"
        "It does not provide staff, administrator or other camera access.\n"
    ).encode()
    files["SHA256SUMS.txt"] = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items())).encode()
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return output.getvalue()
