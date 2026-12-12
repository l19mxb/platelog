"""Named operator accounts for shared posts; administrators remain separate.

Usernames identify a post account, never the person at a workstation. Password
verifiers and session revisions are private; public account rows omit verifiers.
"""
from __future__ import annotations

import ipaddress
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
from uuid import uuid4

from .credentials import password_matches, password_verifier

MAX_ACCOUNTS = 1000
ACTIVITY_LIMIT = 10_000
ACTIONS = frozenset({"sign_in", "sign_out", "search", "export"})
OUTCOMES = frozenset({"success", "failed", "denied", "cancelled", "requested"})
RESERVED_USERNAMES = frozenset({"admin", "administrator", "staff"})
_IDENTITY = re.compile(r"[0-9a-f]{32}\Z")
_VERIFIER = re.compile(r"[0-9a-f]{32}:[0-9a-f]{128}\Z")
# Fixed verifier shape used only to incur one normal scrypt check for an
# unknown, disabled or invalid account, without generating a startup password.
_DUMMY_VERIFIER = "0" * 32 + ":" + "0" * 128
_PUBLIC_COLUMNS = "id,username,enabled,revision,created_ms"


class AccountChanged(ValueError):
    """An administrator submitted a form against an older account revision."""


def initialize_schema(db: sqlite3.Connection) -> None:
    """Create only our own tables/indexes; the caller owns the transaction."""
    db.execute("""CREATE TABLE IF NOT EXISTS post_accounts (
        id TEXT PRIMARY KEY,
        username_key TEXT NOT NULL UNIQUE,
        username TEXT NOT NULL,
        verifier TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
        revision TEXT NOT NULL,
        created_ms INTEGER NOT NULL CHECK(created_ms>=0)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS account_activity (
        id INTEGER PRIMARY KEY,
        at_ms INTEGER NOT NULL,
        account_id TEXT NOT NULL DEFAULT '',
        account_name TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL CHECK(action IN ('sign_in','sign_out','search','export')),
        outcome TEXT NOT NULL CHECK(outcome IN ('success','failed','denied','cancelled','requested')),
        client_ip TEXT NOT NULL DEFAULT ''
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS account_activity_time ON account_activity(at_ms DESC,id DESC)")


def normalize_username(value: str) -> tuple[str, str]:
    if not isinstance(value, str) or len(value) > 256 or any(unicodedata.category(char).startswith("C") for char in value):
        raise ValueError("Use 1–64 letters or numbers, spaces, dots, underscores or hyphens for the username.")
    display = " ".join(unicodedata.normalize("NFKC", value).split())
    key = unicodedata.normalize("NFKC", display.casefold())
    if (not 1 <= len(display) <= 64 or len(key) > 64 or not any(char.isalnum() for char in display)
            or any(not char.isalnum() and char not in " ._-" for char in display)):
        raise ValueError("Use 1–64 letters or numbers, spaces, dots, underscores or hyphens for the username.")
    if key in RESERVED_USERNAMES:
        raise ValueError("Admin, Administrator and Staff are reserved usernames. Choose a post name.")
    return key, display


def _public(row) -> dict | None:
    if row is None:
        return None
    return {"id": row["id"], "username": row["username"], "enabled": bool(row["enabled"]),
            "revision": row["revision"], "created_ms": row["created_ms"], "role": "operator"}


def list_accounts(store) -> list[dict]:
    with closing(store.connect()) as db:
        return [_public(row) for row in db.execute(f"SELECT {_PUBLIC_COLUMNS} FROM post_accounts ORDER BY username_key,id")]


def account_count(store) -> int:
    with closing(store.connect()) as db:
        return db.execute("SELECT count(*) FROM post_accounts").fetchone()[0]


def enabled_count(store) -> int:
    with closing(store.connect()) as db:
        return db.execute("SELECT count(*) FROM post_accounts WHERE enabled=1").fetchone()[0]


def create_account(store, username: str, password: str, *, enabled: bool = True) -> dict:
    if type(enabled) is not bool:
        raise ValueError("Choose whether this account is enabled.")
    key, display = normalize_username(username)
    verifier = password_verifier(password)
    identity, revision, created = uuid4().hex, uuid4().hex, time.time_ns() // 1_000_000
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM post_accounts WHERE username_key=?", (key,)).fetchone():
            raise ValueError("This username already exists. Edit its existing account.")
        if db.execute("SELECT count(*) FROM post_accounts").fetchone()[0] >= MAX_ACCOUNTS:
            raise ValueError(f"The post-account limit is {MAX_ACCOUNTS:,}.")
        db.execute("INSERT INTO post_accounts VALUES (?,?,?,?,?,?,?)",
                   (identity, key, display, verifier, int(enabled), revision, created))
        store._audit(db, f"Post account {display} created (Operator{'; disabled' if not enabled else ''})")
        return _public(db.execute(f"SELECT {_PUBLIC_COLUMNS} FROM post_accounts WHERE id=?", (identity,)).fetchone())


def _current(db: sqlite3.Connection, identity: str, revision: str):
    if not isinstance(identity, str) or not isinstance(revision, str) or not _IDENTITY.fullmatch(identity) or not _IDENTITY.fullmatch(revision):
        raise AccountChanged("This post account changed or no longer exists. Reload its current details.")
    row = db.execute("SELECT * FROM post_accounts WHERE id=? AND revision=?", (identity, revision)).fetchone()
    if row is None:
        raise AccountChanged("This post account changed or no longer exists. Reload its current details.")
    return row


def set_enabled(store, identity: str, revision: str, enabled: bool) -> dict:
    if type(enabled) is not bool:
        raise ValueError("Choose whether this account is enabled.")
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _current(db, identity, revision)
        if bool(row["enabled"]) == enabled:
            return _public(row)
        db.execute("UPDATE post_accounts SET enabled=?,revision=? WHERE id=?", (int(enabled), uuid4().hex, identity))
        store._audit(db, f"Post account {row['username']} {'enabled' if enabled else 'disabled'}; sessions revoked")
        return _public(db.execute(f"SELECT {_PUBLIC_COLUMNS} FROM post_accounts WHERE id=?", (identity,)).fetchone())


def reset_password(store, identity: str, revision: str, password: str) -> dict:
    verifier = password_verifier(password)
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _current(db, identity, revision)
        db.execute("UPDATE post_accounts SET verifier=?,revision=? WHERE id=?", (verifier, uuid4().hex, identity))
        store._audit(db, f"Post account {row['username']} password reset; sessions revoked")
        return _public(db.execute(f"SELECT {_PUBLIC_COLUMNS} FROM post_accounts WHERE id=?", (identity,)).fetchone())


def revoke_sessions(store, identity: str, revision: str) -> dict:
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _current(db, identity, revision)
        db.execute("UPDATE post_accounts SET revision=? WHERE id=?", (uuid4().hex, identity))
        store._audit(db, f"Post account {row['username']} sessions revoked")
        return _public(db.execute(f"SELECT {_PUBLIC_COLUMNS} FROM post_accounts WHERE id=?", (identity,)).fetchone())


def session_account(store, identity: str, revision: str) -> dict | None:
    if not isinstance(identity, str) or not isinstance(revision, str) or not _IDENTITY.fullmatch(identity) or not _IDENTITY.fullmatch(revision):
        return None
    with closing(store.connect()) as db:
        return _public(db.execute(f"SELECT {_PUBLIC_COLUMNS} FROM post_accounts WHERE id=? AND revision=? AND enabled=1",
                                  (identity, revision)).fetchone())


def authenticate(store, username: str, password: str) -> dict | None:
    try:
        key, _ = normalize_username(username)
    except ValueError:
        key = ""
    with closing(store.connect()) as db:
        row = db.execute("SELECT * FROM post_accounts WHERE username_key=?", (key,)).fetchone()
    usable = row is not None and row["enabled"] == 1 and _VERIFIER.fullmatch(row["verifier"]) is not None
    verifier = row["verifier"] if usable else _DUMMY_VERIFIER
    # Invalid/overlong passwords still incur one check without hashing unbounded
    # input or letting a malformed request expose whether an account exists.
    valid_password = isinstance(password, str) and 0 < len(password) <= 1024 and len(password.encode()) <= 1024
    checked = password if valid_password else "Invalid post account password"
    matched = password_matches(checked, verifier)
    if not usable or not valid_password or not matched:
        return None
    # A reset/disable while scrypt ran must not authenticate an older revision.
    return session_account(store, row["id"], row["revision"])


def _client_ip(value: str) -> str:
    if not isinstance(value, str) or len(value) > 64:
        return ""
    try:
        address = ipaddress.ip_address(value)
        # IPv6 scope labels can contain arbitrary interface text. They are not
        # part of an auditable client address and must not carry raw input.
        return "" if getattr(address, "scope_id", None) is not None else str(address)
    except ValueError:
        return ""


def record_activity(store, account: dict | None, action: str, outcome: str, client_ip: str = "") -> None:
    if not isinstance(action, str) or not isinstance(outcome, str) or action not in ACTIONS or outcome not in OUTCOMES:
        raise ValueError("Choose a supported account activity and outcome.")
    identity = name = ""
    if account is not None:
        if not isinstance(account, dict):
            raise ValueError("Use an authenticated post account for this activity.")
        identity = account.get("id", "")
        if not isinstance(identity, str) or not _IDENTITY.fullmatch(identity):
            raise ValueError("Use an authenticated post account for this activity.")
        _, name = normalize_username(account.get("username", ""))
    with closing(store.connect()) as db, db:
        db.execute("INSERT INTO account_activity(at_ms,account_id,account_name,action,outcome,client_ip) VALUES (?,?,?,?,?,?)",
                   (time.time_ns() // 1_000_000, identity, name, action, outcome, _client_ip(client_ip)))
        db.execute("DELETE FROM account_activity WHERE id<=(SELECT max(id)-? FROM account_activity)", (ACTIVITY_LIMIT,))


def activity_page(store, page: int = 1, size: int = 50) -> tuple[list[dict], int, int]:
    if type(page) is not int or page < 1 or type(size) is not int or not 1 <= size <= 100:
        raise ValueError("Choose a valid account activity page.")
    with closing(store.connect()) as db:
        total = db.execute("SELECT count(*) FROM account_activity").fetchone()[0]
        page = min(page, max(1, (total + size - 1) // size))
        rows = db.execute("SELECT * FROM account_activity ORDER BY id DESC LIMIT ? OFFSET ?", (size, (page - 1) * size))
        return [dict(row) for row in rows], total, page
