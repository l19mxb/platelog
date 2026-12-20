"""Build a reproducible production Windows offline ZIP from one committed revision."""
from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import io
import json
import re
import subprocess
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SOURCE = Path(__file__).resolve().parents[2]
PRODUCTION_DOCS = frozenset({"docs/README.md", "docs/OPERATOR-GUIDE.md",
    "docs/DEPLOYMENT.md", "docs/PRODUCTION-READINESS.md", "docs/HARDENING.md",
    "docs/ARCHITECTURE.md", "docs/CERTIFICATES.md", "docs/BACKUP-RESTORE.md", "docs/ARCHIVING.md",
    "docs/CAMERA-MONITORING.md", "docs/PERFORMANCE.md", "docs/SERVER-SIZING.md", "docs/REGSTAT.md", "docs/ADMIN-ACTIVITY.md", "docs/OFFLINE-UPDATES.md",
    "docs/SOC2-READINESS-2026-12-18.md",
    "docs/validation/dependency-review-2026-12-18.json",
    "docs/validation/windows-native-archive-before-backup-2026-12-18.json",
    "docs/validation/windows-server-archive-before-backup-2026-12-18.json",
    "docs/validation/windows-native-backup-scale-2026-12-17.json",
    "docs/validation/windows-native-status-polling-2026-12-18.json",
    "docs/validation/windows-server-export-2026-12-07.json",
    "docs/validation/windows-server-archives-2026-12-10.json",
    "docs/validation/windows-server-regstat-dark-2026-12-16.json"})
SETUP_FILES = {"Setup.ps1": "Setup.ps1", "Start-PlateLog.ps1": "Start-PlateLog.ps1",
               "Restore-PlateLog.ps1": "Restore-PlateLog.ps1", "Install-PlateLogTask.ps1": "Install-PlateLogTask.ps1",
               "Update-PlateLog.ps1": "Update-PlateLog.ps1",
               "Set-PlateLogCertificate.ps1": "Set-PlateLogCertificate.ps1",
               "CertificateSetup.ps1": "setup/CertificateSetup.ps1",
               "check_certificate.py": "setup/check_certificate.py", "bootstrap_admin.py": "setup/bootstrap_admin.py"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(*args) -> bytes:
    return subprocess.check_output(["git", "-C", str(SOURCE), *args])


def update_policy(revision: str, upgrade_from, upgrade_via) -> dict:
    """Bind a tested compatibility decision to exact installed release IDs."""
    def release_id(value):
        if not re.fullmatch(r"[0-9a-f]{40}", value) or value == revision:
            raise ValueError("Use the exact 40-character commit of an earlier Windows release.")
        return value

    sources = {release_id(value) for value in upgrade_from}
    bridges = {}
    for value in upgrade_via:
        source, separator, bridge = value.partition(":")
        if not separator:
            raise ValueError("Use SOURCE_COMMIT:INTERMEDIATE_COMMIT for an upgrade bridge.")
        source, bridge = release_id(source), release_id(bridge)
        if source in sources or source in bridges or bridge not in sources or source == bridge:
            raise ValueError("An intermediate release must be allowed to upgrade directly to this package.")
        bridges[source] = bridge
    if len(sources) + len(bridges) > 256:
        raise ValueError("The compatibility declaration can contain at most 256 source releases.")
    return {"schema_version": 1, "data_policy": "cold-copy", "from_commits": sorted(sources), "bridge_commits": bridges}


def build(wheels: Path, output: Path, *, commit="HEAD", release_version=None, upgrade_from=(), upgrade_via=()) -> dict:
    if output.exists() or output.with_suffix(output.suffix + ".sha256").exists() or output.parent.joinpath("Build-Receipt.json").exists():
        raise FileExistsError("Choose a new output filename; release archives are not overwritten.")
    revision = git("rev-parse", "--verify", commit + "^{commit}").decode().strip()
    tree = git("rev-parse", revision + "^{tree}").decode().strip()
    with ZipFile(io.BytesIO(git("archive", "--format=zip", revision))) as frozen:
        source = {name: frozen.read(name) for name in frozen.namelist() if not name.endswith("/")}
    assert all(not PurePosixPath(name).is_absolute() and ".." not in PurePosixPath(name).parts for name in source)
    files = {}
    for name, data in source.items():
        if (name in {"LICENSE", "requirements.txt"} or name.startswith("platelog/") and name != "platelog/development.py" and name.endswith((".py", ".jpg", ".png"))
                or name.startswith("tests/test_") and name.endswith(".py") and name != "tests/test_initial_admin_setup.py"
                or name in {"tests/certificate_setup_cases.ps1", "tests/run_audible_controls.py", "tests/audible_controls.js",
                            "tests/run_monitoring_controls.py", "tests/monitoring_controls.js", "tests/windows_server_cases.ps1"}):
            files["app/" + name] = data
        if (name in {"README.md", "IT-COMMANDS.md", "technical-spec.md", "LICENSE"} or name in PRODUCTION_DOCS
                or name.startswith(("docs/images/", "docs/benchmarks/", "docs/validation/windows-server-production-")) and name != "docs/images/architecture.png"):
            packaged = data.replace(b"deploy/windows-server/README.md", b"START-HERE.md") if name.endswith(".md") else data
            files[name] = packaged.replace(b'src="platelog/assets/platelog-mark.png"', b'src="app/platelog/assets/platelog-mark.png"') if name == "README.md" else packaged
        # Commissioning tools are deliberately retained; archived deployment and
        # sound-design examples are not part of the supported Windows package.
        if (name in {"examples/AXIS-SENDER.txt", "examples/AxisSender.Core.ps1", "examples/Start-AxisSender.ps1",
                     "examples/Start-AxisSender.cmd", "examples/Send-AxisEvent.ps1", "examples/Trust-PlateLogCertificate.ps1",
                     "examples/VehicleImages/README.txt"}
                or name.startswith("examples/VehicleImages/") and name.endswith(".jpg")):
            files[name] = data
    for original, target in SETUP_FILES.items():
        name = "deploy/windows-server/" + original
        if original == "Update-PlateLog.ps1" and name not in source:
            if upgrade_from or upgrade_via:
                raise ValueError("This revision cannot be packaged as an update.")
            continue
        files[target] = source[name]
    start = source["deploy/windows-server/README.md"].decode("utf-8")
    start = start.replace("../../IT-COMMANDS.md", "IT-COMMANDS.md").replace("../../docs/", "docs/").replace("../../examples/", "examples/")
    files["START-HERE.md"] = (start + f"\nPackaged Git revision: `{revision}`.\n").encode()
    for name in ("PRODUCTION-READINESS.md", "HARDENING.md"):
        files[name] = f"# PlateLog {name[:-3]}\n\nUse the current [document](docs/{name}) included in this package.\n".encode()
    inventory_bytes = source["deploy/windows-server/windows-x64-cp315.tsv"]
    reader = csv.DictReader(io.StringIO(inventory_bytes.decode("utf-8")), delimiter="\t")
    columns = reader.fieldnames
    rows = [row for row in reader if row["File"].startswith("wheels/")]
    versions, lock = {}, []
    for row in sorted(rows, key=lambda item: item["Name"]):
        name = Path(row["File"]).name
        if row["File"] != "wheels/" + name or not name.endswith(".whl"):
            raise ValueError("Unsafe wheel inventory path")
        data = (wheels / name).read_bytes()
        if sha(data) != row["SHA256"]:
            raise ValueError("Wheel checksum mismatch: " + name)
        with ZipFile(io.BytesIO(data)) as wheel:
            [metadata_file] = [path for path in wheel.namelist() if path.endswith(".dist-info/METADATA")]
            metadata = BytesParser(policy=policy.default).parsebytes(wheel.read(metadata_file))
        package = re.sub(r"[-_.]+", "-", metadata["Name"].lower())
        if package in versions or (package, metadata["Version"]) != (row["Name"], row["Version"]):
            raise ValueError("Wheel name/version mismatch: " + name)
        versions[package] = row["Version"]
        files[row["File"]] = data
        lock.append(f"{package}=={row['Version']} --hash=sha256:{sha(data)}\n")
    for line in source["requirements.txt"].decode().splitlines():
        name, version = line.split("==")
        if versions.get(name.lower()) != version:
            raise ValueError("Missing direct dependency: " + line)
    if len(versions) != 16:
        raise ValueError("Expected the 16 reviewed Windows CPython 3.15 wheels")
    components = io.StringIO()
    writer = csv.DictWriter(components, fieldnames=columns, delimiter="\t", lineterminator="\n")
    writer.writeheader(); writer.writerows(rows)
    files["COMPONENTS.tsv"] = components.getvalue().encode()
    files["requirements.offline.txt"] = "".join(lock).encode()
    app_paths = {name: sha(data) for name, data in files.items() if name.startswith("app/")}
    tests = sum(sum(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
                    for node in ast.walk(ast.parse(data)))
                for name, data in files.items() if name.startswith("app/tests/test_") and name.endswith(".py"))
    release = {"commit": revision, "tree": tree,
        "distribution": "windows-server", "launch_command": "run",
        "python_reference": "3.15.3", "sqlite_reference": "3.53.4", "openssl_reference": "3.5.10", "inventory_sha256": sha(inventory_bytes),
        "tests_expected": tests, "application_files_sha256": app_paths}
    if release_version is not None:
        if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", release_version):
            raise ValueError("Use a release version such as 1.2.0.")
        release["release_version"] = release_version
    if upgrade_from or upgrade_via:
        release["update"] = update_policy(revision, upgrade_from, upgrade_via)
    files["SOURCE-REVISION.json"] = json.dumps(release, sort_keys=True, indent=2).encode()
    files["SHA256SUMS.txt"] = "".join(f"{sha(data)}  {name}\n" for name, data in sorted(files.items())).encode("ascii")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream, ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED; info.create_system = 3; info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    digest = sha(output.read_bytes())
    output.with_suffix(output.suffix + ".sha256").write_bytes(f"{digest}  {output.name}\n".encode("ascii"))
    receipt = {"source_commit": revision, "source_tree": tree, "archive": str(output.resolve()),
               "archive_sha256": digest, "archive_bytes": output.stat().st_size, "locked_wheels": len(versions),
               "manifest_entries": len(files) - 1, "tests_expected": tests, "app_paths_matched_exactly": len(app_paths),
               "setup_files_sha256": {name: sha(files[name]) for name in SETUP_FILES.values() if name in files}}
    if "update" in release:
        receipt["update"] = release["update"]
    output.parent.joinpath("Build-Receipt.json").write_bytes((json.dumps(receipt, indent=2) + "\n").encode())
    return receipt


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--wheels", type=Path, required=True)
    cli.add_argument("--output", type=Path, default=Path("PlateLog-Windows-Offline.zip"))
    cli.add_argument("--commit", default="HEAD")
    cli.add_argument("--release-version", help="Optional three-part display version")
    cli.add_argument("--upgrade-from", action="append", default=[], metavar="COMMIT",
                     help="Exact Windows release ID with a verified direct upgrade to this build. Repeat as needed.")
    cli.add_argument("--upgrade-via", action="append", default=[], metavar="SOURCE:INTERMEDIATE",
                     help="Require a supported intermediate Windows release for the given source release.")
    args = cli.parse_args()
    print(json.dumps(build(args.wheels, args.output, commit=args.commit, release_version=args.release_version,
                           upgrade_from=args.upgrade_from, upgrade_via=args.upgrade_via)))
