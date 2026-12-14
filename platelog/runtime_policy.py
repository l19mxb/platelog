"""Approved runtime checks for the supported Windows Server deployment."""

import platform
import os
import sqlite3
import ssl
import struct
import sys
from pathlib import Path

PYTHON_VERSION = (3, 15, 3)
MIN_SQLITE_VERSION = (3, 53, 4)
MIN_OPENSSL_VERSION = (3, 5, 10)
MIN_OPENSSL_VERSION_NUMBER = 0x305000A0


def validate_local_data_path(directory: str | os.PathLike) -> None:
    """SQLite/WAL data must remain on a fixed local Windows volume."""
    raw = str(directory)
    if raw.startswith(("\\\\", "//")):
        raise ValueError("Keep the PlateLog database on a local fixed volume; UNC paths are for reports and backups only.")
    if os.name == "nt":
        import ctypes
        root = Path(os.path.abspath(raw)).anchor
        if not root or ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) != 3:
            raise ValueError("Keep the PlateLog database on a local fixed volume, not a mapped network or removable drive.")


def validate_production_runtime() -> dict[str, str]:
    """Fail before opening application data when the approved runtime is absent."""
    if platform.python_implementation() != "CPython" or struct.calcsize("P") != 8:
        raise ValueError("Use the approved 64-bit CPython 3.15.3 runtime.")
    if sys.version_info[:3] != PYTHON_VERSION:
        raise ValueError("This release requires CPython 3.15.3; validate a new runtime with its matching recovery installer before upgrading.")
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        raise ValueError("SQLite 3.53.4 or newer is required. Replace the complete approved Python runtime, not an individual DLL.")
    # OpenSSL 3 encodes the patch release in the fourth INFO element; slicing
    # the first three would read 3.5.10 as (3, 5, 0). Use its numeric encoding.
    if not ssl.OPENSSL_VERSION.startswith("OpenSSL ") or ssl.OPENSSL_VERSION_NUMBER < MIN_OPENSSL_VERSION_NUMBER:
        raise ValueError("OpenSSL 3.5.10 or newer is required. Replace the complete approved Python runtime, not an individual DLL.")
    return {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "openssl": ssl.OPENSSL_VERSION, "architecture": "x64"}
