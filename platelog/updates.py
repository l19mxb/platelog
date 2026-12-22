"""Validate the release and bytes for an offline Windows update.

This module only inspects or extracts update media. Windows administrators
run the maintenance procedure separately from the PlateLog web process.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from functools import lru_cache
from hashlib import file_digest, sha256
import hmac
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZlibError

UPDATE_FORMAT = 1
MAX_UPDATE_ZIP_BYTES = 128 * 1024 * 1024
MAX_EXPANDED_BYTES = 384 * 1024 * 1024
MAX_MEMBER_BYTES = 96 * 1024 * 1024
MAX_MEMBERS = 4096
MAX_ZIP_DIRECTORY_BYTES = 2 * 1024 * 1024
MAX_METADATA_BYTES = 1024 * 1024
READ_SIZE = 1024 * 1024

REVISION = "SOURCE-REVISION.json"
HASHES = "SHA256SUMS.txt"
REQUIRED = {
    REVISION, "Setup.ps1", "Start-PlateLog.ps1", "Install-PlateLogTask.ps1", "Restore-PlateLog.ps1",
    "Set-PlateLogCertificate.ps1", "requirements.offline.txt", "COMPONENTS.tsv", "setup/CertificateSetup.ps1",
    "setup/check_certificate.py", "setup/bootstrap_admin.py", "app/platelog/__main__.py",
    "app/platelog/runtime_policy.py",
}
RUNTIME_KEYS = ("python_reference", "sqlite_reference", "openssl_reference")
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){1,3}")
COMPONENT = re.compile(r"[A-Za-z0-9_.-]{1,128}")
RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", re.IGNORECASE)


def _commit(value):
    return isinstance(value, str) and COMMIT.fullmatch(value) is not None


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field in release metadata.")
        result[key] = value
    return result


def _metadata(payload):
    if len(payload) > MAX_METADATA_BYTES:
        raise ValueError("Release metadata is too large.")
    try:
        return json.loads(payload.decode("utf-8-sig"), object_pairs_hook=_object)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid release metadata.") from exc


def validate_update_policy(policy, target_commit):
    """Check the explicit update policy for one target release."""
    if (not _commit(target_commit) or not isinstance(policy, dict)
            or set(policy) != {"schema_version", "from_commits", "bridge_commits", "data_policy"}
            or type(policy["schema_version"]) is not int or policy["schema_version"] != UPDATE_FORMAT
            or policy["data_policy"] != "cold-copy"):
        raise ValueError("Unsupported offline update policy.")
    supported = policy["from_commits"]
    bridges = policy["bridge_commits"]
    if (not isinstance(supported, list) or not isinstance(bridges, dict)
            or len(supported) + len(bridges) > 256 or not (supported or bridges)
            or any(not _commit(value) for value in supported)
            or len(supported) != len(set(supported)) or target_commit in supported):
        raise ValueError("Invalid list of supported update sources.")
    if any(not _commit(old) or not _commit(bridge) or old in supported
           or target_commit in (old, bridge) or old == bridge for old, bridge in bridges.items()):
        raise ValueError("Invalid intermediate release in the update policy.")


def _validate_release(release):
    if (not isinstance(release, dict) or not _commit(release.get("commit"))
            or release.get("distribution") != "windows-server" or release.get("launch_command") != "run"
            or any(not isinstance(release.get(key), str) or not VERSION.fullmatch(release[key])
                   for key in RUNTIME_KEYS)):
        raise ValueError("Use a complete PlateLog Windows Server production package.")
    if "release_version" in release and (not isinstance(release["release_version"], str)
                                         or not VERSION.fullmatch(release["release_version"])):
        raise ValueError("Invalid release version.")
    if "update" in release:
        validate_update_policy(release["update"], release["commit"])
    return release


def _plain_path(path, *, directory=False):
    """Check that a local path and its parents contain no reparse points."""
    path = Path(os.path.abspath(path))
    if str(path).startswith("\\\\"):
        raise ValueError("Copy the update to a local drive before using it.")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        is_directory = part != path or directory
        if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not (stat.S_ISDIR(info.st_mode) if is_directory else stat.S_ISREG(info.st_mode))):
            raise ValueError("Update paths must be local files and directories without links.")
    return path


def _read_release_metadata(package_dir: Path):
    try:
        path = _plain_path(Path(package_dir) / REVISION)
        with path.open("rb") as source:
            return _metadata(source.read(MAX_METADATA_BYTES + 1))
    except OSError as exc:
        raise ValueError("Could not read the installed PlateLog release.") from exc


def read_release(package_dir: Path):
    """Read and validate the installed Windows package for update compatibility."""
    return _validate_release(_read_release_metadata(package_dir))


@lru_cache(maxsize=1)
def application_identity(app_dir: Path) -> tuple[str | None, str | None]:
    """Return the version and Git revision for the running code's directory."""
    if (app_dir / ".git").exists():
        try:
            # A checkout may be a Git worktree. Let Git locate its own metadata.
            env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
            revision = subprocess.check_output(
                ["git", "-C", str(app_dir), "rev-parse", "--verify", "HEAD"],
                stderr=subprocess.DEVNULL, timeout=2, env=env,
            ).decode("ascii").strip()
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return None, None
        return None, revision if _commit(revision) else None
    if app_dir.name != "app":
        return None, None
    try:
        metadata = _read_release_metadata(app_dir.parent)
    except ValueError:
        return None, None
    if not isinstance(metadata, dict) or not _commit(metadata.get("commit")):
        return None, None
    version = metadata.get("release_version")
    return version if isinstance(version, str) and VERSION.fullmatch(version) else None, metadata["commit"]


def _version_number(version):
    components = tuple(int(part) for part in version.split("."))
    return components + (0,) * (4 - len(components))


def _compatibility(current, target):
    current_commit = _validate_release(current)["commit"]
    target_commit = target["commit"]
    result = {"status": "unsupported", "current_commit": current_commit, "target_commit": target_commit,
              "current_version": current.get("release_version", current_commit[:12]),
              "target_version": target.get("release_version", target_commit[:12]), "bridge_commit": None}
    policy = target.get("update")
    if current_commit == target_commit:
        result["message"] = "This release is already installed."
    elif policy is None:
        result["message"] = "This package is for fresh installation."
    elif ("release_version" in current and "release_version" in target
          and _version_number(target["release_version"]) < _version_number(current["release_version"])):
        result["message"] = "This package is older than the installed release. Use the rollback procedure."
    elif current_commit in policy["bridge_commits"]:
        bridge = policy["bridge_commits"][current_commit]
        result.update(status="bridge_required", bridge_commit=bridge, message=f"Install release {bridge[:12]} first.")
    elif current_commit not in policy["from_commits"]:
        result["message"] = "This update does not support the installed release."
    elif any(current[key] != target[key] for key in RUNTIME_KEYS):
        result["message"] = "This update requires a different runtime. Use the approved runtime upgrade procedure."
    else:
        result.update(status="ready", message="The package supports a direct update from this release.")
    return result


def _safe_member(name):
    return len(name) <= 240 and all(
        COMPONENT.fullmatch(part) and not part.endswith(".") and not RESERVED.fullmatch(part)
        for part in name.split("/")
    )


def _members(archive):
    entries = archive.infolist()
    members = {}
    folded = set()
    prefixes = {}
    if not entries or len(entries) > MAX_MEMBERS or sum(item.file_size for item in entries) > MAX_EXPANDED_BYTES:
        raise ValueError("The offline package exceeds the size or member limit.")
    for item in entries:
        name = item.filename
        if (item.orig_filename != name or not _safe_member(name) or name.casefold() in folded
                or item.flag_bits & 1 or item.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                or stat.S_IFMT(item.external_attr >> 16) not in {0, stat.S_IFREG}
                or item.external_attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY)
                or item.file_size > MAX_MEMBER_BYTES):
            raise ValueError("The offline package contains an unsafe or duplicate member.")
        members[name] = item
        folded.add(name.casefold())
        parts = name.split("/")
        for index in range(1, len(parts)):
            prefix = "/".join(parts[:index])
            if prefixes.setdefault(prefix.casefold(), prefix) != prefix:
                raise ValueError("The offline package contains conflicting directories.")
    wheels = any(name.startswith("wheels/") and name.endswith(".whl") for name in members)
    if folded.intersection(prefixes) or not (REQUIRED | {HASHES}) <= members.keys() or not wheels:
        raise ValueError("The offline package is incomplete or contains conflicting paths.")
    if any(members[name].file_size > MAX_METADATA_BYTES for name in (REVISION, HASHES)):
        raise ValueError("Release metadata is too large.")
    return members


def _check_zip_directory(source, size):
    # Production packages have a single ZIP32 directory and no ZIP comment.
    # Bound that directory before ZipFile allocates its per-member objects.
    record = struct.Struct("<4s4H2LH")
    if size < record.size:
        raise ValueError("Invalid offline ZIP directory.")
    source.seek(-record.size, os.SEEK_END)
    signature, disk, central_disk, disk_count, count, directory_size, offset, comment = record.unpack(source.read(record.size))
    if (signature != b"PK\x05\x06" or disk or central_disk or comment or disk_count != count
            or not 0 < count <= MAX_MEMBERS or not 0 < directory_size <= MAX_ZIP_DIRECTORY_BYTES
            or offset + directory_size + record.size != size):
        raise ValueError("Invalid or oversized offline ZIP directory.")
    source.seek(0)


@contextmanager
def _checked_media(path, expected_sha256):
    if not isinstance(expected_sha256, str) or not DIGEST.fullmatch(expected_sha256.lower()):
        raise ValueError("Enter the approved SHA-256 for the offline package.")
    try:
        path = _plain_path(path)
        with path.open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            if not 0 < size <= MAX_UPDATE_ZIP_BYTES:
                raise ValueError("The offline package exceeds the allowed ZIP size.")
            if not hmac.compare_digest(file_digest(source, "sha256").hexdigest(), expected_sha256.lower()):
                raise ValueError("The offline package SHA-256 does not match the approved value.")
            _check_zip_directory(source, size)
            with ZipFile(source) as archive:
                members = _members(archive)
                raw_manifest = archive.read(HASHES)
                hashes = {}
                for line in raw_manifest.decode("ascii").splitlines():
                    match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
                    if not match or match[2] in hashes:
                        raise ValueError("Invalid offline package manifest.")
                    hashes[match[2]] = match[1]
                if hashes.keys() != members.keys() - {HASHES}:
                    raise ValueError("The offline package manifest does not match its members.")
                release = _validate_release(_metadata(archive.read(REVISION)))
                app_files = {name: digest for name, digest in hashes.items() if name.startswith("app/")}
                if release.get("application_files_sha256") != app_files:
                    raise ValueError("The Windows release manifest does not match its application files.")
                yield archive, hashes, raw_manifest, release
    except (OSError, BadZipFile, UnicodeError, EOFError, RuntimeError, ZlibError, struct.error) as exc:
        raise ValueError("Could not read the complete offline update ZIP.") from exc


def _verify_files(archive, hashes, destination=None):
    for name, approved in hashes.items():
        with archive.open(name) as member:
            if destination is None:
                actual = file_digest(member, "sha256").hexdigest()
            else:
                path = destination.joinpath(*name.split("/"))
                path.parent.mkdir(parents=True, exist_ok=True)
                digest = sha256()
                with path.open("xb") as target:
                    while block := member.read(READ_SIZE):
                        digest.update(block)
                        target.write(block)
                actual = digest.hexdigest()
        if not hmac.compare_digest(actual, approved):
            raise ValueError("An offline package file failed SHA-256 verification.")


def inspect_update(zip_path: Path, expected_sha256: str, current_release: dict):
    """Verify the complete archive and provide an inert compatibility result."""
    with _checked_media(zip_path, expected_sha256) as (archive, hashes, _, release):
        _verify_files(archive, hashes)
        return _compatibility(current_release, release)


def unpack_update(zip_path: Path, expected_sha256: str, current_release: dict, output: Path):
    """Publish a fully verified candidate directory, without starting it."""
    output = Path(os.path.abspath(output))
    with _checked_media(zip_path, expected_sha256) as (archive, hashes, raw_manifest, release):
        result = _compatibility(current_release, release)
        if result["status"] != "ready":
            raise ValueError(result["message"])
        _plain_path(output.parent, directory=True)
        if os.path.lexists(output):
            raise ValueError("Choose a new update extraction directory.")
        with tempfile.TemporaryDirectory(dir=output.parent, prefix=".platelog-update-") as staging:
            candidate = Path(staging) / "package"
            candidate.mkdir()
            _verify_files(archive, hashes, candidate)
            (candidate / HASHES).write_bytes(raw_manifest)
            if os.path.lexists(output):
                raise ValueError("Choose a new update extraction directory.")
            candidate.rename(output)
    return result


def main():
    parser = argparse.ArgumentParser(description="Verify an offline PlateLog update package")
    parser.add_argument("--current-package", type=Path, required=True)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--extract-to", type=Path)
    args = parser.parse_args()
    try:
        current = read_release(args.current_package)
        result = (inspect_update(args.zip, args.sha256, current) if args.extract_to is None
                  else unpack_update(args.zip, args.sha256, current, args.extract_to))
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
