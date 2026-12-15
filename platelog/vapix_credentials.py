"""Windows-protected VAPIX passwords with portable recovery references.

New passwords are DPAPI machine-scope ciphertext in the protected database.
Legacy environment references remain supported. Recovery exports referenced
values into its existing sensitive secret component; a restored launcher can
provide that value when the original machine's ciphertext cannot be decrypted.
"""

import base64
import ctypes
import os
import re
import sqlite3
from contextlib import closing
from ctypes import wintypes
from pathlib import Path
from uuid import uuid4

MANAGED_PREFIX = "PLATELOG_AXIS_RELAY_PASSWORD_UI_"
SETTING_PREFIX = "vapix_secret:"
CIPHERTEXT_PREFIX = "dpapi-machine-v1:"
MAX_PASSWORD_BYTES = 1024
MAX_CIPHERTEXT_BYTES = 8192
CRYPTPROTECT_UI_FORBIDDEN = 0x1
CRYPTPROTECT_LOCAL_MACHINE = 0x4


class CredentialStorageError(ValueError):
    """A password could not be protected or read; never contains secret input."""


def validate_vapix_password(value: str) -> str:
    try:
        valid = isinstance(value, str) and "\0" not in value and len(value.encode("utf-8")) <= MAX_PASSWORD_BYTES
    except UnicodeError:
        valid = False
    if not valid:
        raise ValueError("Use an Axis password of no more than 1,024 UTF-8 bytes, without a null character.")
    return value


def managed_reference(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(re.escape(MANAGED_PREFIX) + r"[A-F0-9]{32}", value) is not None


def new_reference() -> str:
    return MANAGED_PREFIX + uuid4().hex.upper()


def setting_name(reference: str) -> str:
    if not managed_reference(reference):
        raise CredentialStorageError("The protected Axis password reference is invalid.")
    return SETTING_PREFIX + reference


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

def _is_windows() -> bool:
    return os.name == "nt"


def _crypt(data: bytes, reference: str, *, protect: bool) -> bytes:
    if not _is_windows():
        raise CredentialStorageError("Saving Axis passwords requires Windows protected storage. Existing IT-managed environment credentials remain supported.")
    entropy = b"PlateLog VAPIX credential v1/" + reference.encode("ascii")
    input_buffer = ctypes.create_string_buffer(data, len(data))
    entropy_buffer = ctypes.create_string_buffer(entropy, len(entropy))
    incoming = _DataBlob(len(data), ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    extra = _DataBlob(len(entropy), ctypes.cast(entropy_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    outgoing = _DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    method = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    method.argtypes = [ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.POINTER(_DataBlob),
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    method.restype = wintypes.BOOL
    flags = CRYPTPROTECT_UI_FORBIDDEN | (CRYPTPROTECT_LOCAL_MACHINE if protect else 0)
    try:
        if not method(ctypes.byref(incoming), None, ctypes.byref(extra), None, None, flags, ctypes.byref(outgoing)):
            raise CredentialStorageError("Windows could not access the protected Axis password.")
        if not outgoing.pbData or outgoing.cbData > MAX_CIPHERTEXT_BYTES:
            raise CredentialStorageError("Windows returned an invalid protected Axis password.")
        return ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        ctypes.memset(input_buffer, 0, len(data))
        if outgoing.pbData:
            ctypes.memset(outgoing.pbData, 0, outgoing.cbData)
            kernel32.LocalFree(ctypes.cast(outgoing.pbData, ctypes.c_void_p))


def protect_vapix_password(reference: str, password: str) -> str:
    setting_name(reference)
    validate_vapix_password(password)
    if not password:
        raise CredentialStorageError("Enter the Axis password before saving a new credential.")
    try:
        encrypted = _crypt(password.encode("utf-8"), reference, protect=True)
    except (OSError, AttributeError) as error:
        raise CredentialStorageError("Windows could not protect the Axis password. The rule was not saved.") from error
    return CIPHERTEXT_PREFIX + base64.b64encode(encrypted).decode("ascii")


def _unprotect(reference: str, value: str) -> str:
    if not isinstance(value, str) or not value.startswith(CIPHERTEXT_PREFIX) or len(value) > 16_384:
        raise CredentialStorageError("The protected Axis password is unavailable.")
    try:
        raw = base64.b64decode(value[len(CIPHERTEXT_PREFIX):], validate=True)
        if not raw or len(raw) > MAX_CIPHERTEXT_BYTES:
            raise CredentialStorageError("The protected Axis password is unavailable.")
        password = _crypt(raw, reference, protect=False).decode("utf-8")
        return validate_vapix_password(password)
    except (ValueError, UnicodeError, OSError, AttributeError) as error:
        raise CredentialStorageError("The protected Axis password is unavailable.") from error


def resolve_vapix_password(reference: str, *, db: sqlite3.Connection | None = None,
                           data_dir: Path | None = None) -> str | None:
    if not managed_reference(reference):
        return os.environ.get(reference)
    # Do not offer plaintext storage or a managed-secret fallback on platforms
    # without Windows DPAPI. Legacy environment references still work above.
    if not _is_windows():
        return None
    value = None
    if db is not None:
        row = db.execute("SELECT value FROM settings WHERE name=?", (setting_name(reference),)).fetchone()
        value = row[0] if row else None
    elif data_dir is not None:
        try:
            with closing(sqlite3.connect((Path(data_dir).resolve() / "platelog.sqlite3").as_uri() + "?mode=ro", uri=True, timeout=5)) as source:
                source.execute("PRAGMA query_only=ON")
                row = source.execute("SELECT value FROM settings WHERE name=?", (setting_name(reference),)).fetchone()
                value = row[0] if row else None
        except (sqlite3.Error, OSError):
            return None
    if value is not None:
        try:
            return _unprotect(reference, value) or None
        except CredentialStorageError:
            pass
    # A fresh-host restore loads only its referenced values from protected
    # runtime-secrets.json. Unique references prevent an older value from
    # overriding a newly rotated credential that decrypts successfully.
    fallback = os.environ.get(reference)
    if fallback:
        try:
            return validate_vapix_password(fallback)
        except ValueError:
            pass
    return None
