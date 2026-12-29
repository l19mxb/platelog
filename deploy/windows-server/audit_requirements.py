"""List the exact PyPI versions locked for the Windows offline package."""

import csv
from pathlib import Path

from packaging.utils import parse_wheel_filename
from packaging.version import Version


def locked_requirements(inventory: Path) -> list[str]:
    versions = {}
    with inventory.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t", strict=True)
        if reader.fieldnames != ["Name", "Version", "File", "Source", "SHA256"]:
            raise ValueError("Unexpected Windows wheel inventory columns.")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"Incomplete Windows wheel inventory row {reader.line_num}.")
            directory, _, wheel = row["File"].partition("/")
            if directory != "wheels":
                continue
            if "/" in wheel or "\\" in wheel:
                raise ValueError(f"Unexpected wheel path on inventory row {reader.line_num}.")
            name, version, _, _ = parse_wheel_filename(wheel)
            if name != row["Name"] or version != Version(row["Version"]):
                raise ValueError(f"Wheel pin differs from its filename on inventory row {reader.line_num}.")
            if name in versions:
                raise ValueError(f"Duplicate Windows wheel for {name}.")
            versions[name] = version
    if len(versions) != 16:
        raise ValueError(f"Expected 16 Windows wheels, found {len(versions)}.")
    return [f"{name}=={version}" for name, version in sorted(versions.items())]


if __name__ == "__main__":
    print("\n".join(locked_requirements(Path(__file__).with_name("windows-x64-cp315.tsv"))))
