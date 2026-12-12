"""Fresh-install bootstrap and explicit pilot startup authorization."""

import contextlib
import base64
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from platelog import __main__ as command
from platelog.credentials import INITIAL_ADMIN_PREFIX, password_matches, password_verifier
from platelog.store import Store


APP = Path(__file__).resolve().parents[1]
SOURCE = APP / "deploy/pilot"
if not (SOURCE / "bootstrap_admin.py").is_file():
    SOURCE = APP.parent / "setup"
PILOT_ROOT = SOURCE if (SOURCE / "Setup.ps1").is_file() else APP.parent


class InitialAdminBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="platelog-initial-admin-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def bootstrap(self, data, *, initial=False, payload=None):
        args = [sys.executable, "-I", "-B", str(SOURCE / "bootstrap_admin.py"),
                "--app-dir", str(APP), "--data-dir", str(data)]
        if initial:
            args.append("--initial-admin")
        raw = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return subprocess.run(args, input=raw, capture_output=True, timeout=30)

    def assert_initial(self, data, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(json.loads(result.stdout)["result"], "Passed")
        self.assertIs(json.loads(result.stdout)["password_change_required"], True)
        store = Store(data)
        verifier = store.setting("admin_password")
        self.assertTrue(verifier.startswith(INITIAL_ADMIN_PREFIX))
        self.assertTrue(password_matches("admin", verifier.removeprefix(INITIAL_ADMIN_PREFIX)))
        self.assertFalse(password_matches("different", verifier.removeprefix(INITIAL_ADMIN_PREFIX)))
        self.assertIsNone(store.setting("staff_password"))
        self.assertNotIn(b"initial:", result.stdout + result.stderr)

    def test_explicit_initial_mode_creates_absent_data_directory(self):
        data = self.root / "new-data"
        self.assert_initial(data, self.bootstrap(data, initial=True))

    def test_explicit_initial_mode_accepts_owned_empty_directory(self):
        data = self.root / "owned-data"
        data.mkdir()
        self.assert_initial(data, self.bootstrap(data, initial=True))

    def test_initial_mode_rejects_existing_database_before_any_changes(self):
        for name, contents in (("empty", b""), ("invalid", b"existing database sentinel")):
            with self.subTest(name=name):
                data = self.root / name
                data.mkdir()
                database = data / "platelog.sqlite3"
                database.write_bytes(contents)
                result = self.bootstrap(data, initial=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(database.read_bytes(), contents)
                self.assertEqual(sorted(path.name for path in data.iterdir()), ["platelog.sqlite3"])

    def test_initial_mode_rejects_valid_unconfigured_database_without_migrating_it(self):
        data = self.root / "existing-sqlite"
        data.mkdir()
        database = data / "platelog.sqlite3"
        with contextlib.closing(sqlite3.connect(database)) as db:
            with db:
                db.execute("CREATE TABLE sentinel (value TEXT)")
                db.execute("INSERT INTO sentinel VALUES ('must remain untouched')")
        original = database.read_bytes()
        result = self.bootstrap(data, initial=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(database.read_bytes(), original)
        with contextlib.closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_schema WHERE type='table'").fetchall(), [("sentinel",)])

    def test_initial_mode_rejects_orphaned_sqlite_sidecars_without_creating_database(self):
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                data = self.root / suffix.removeprefix("-")
                data.mkdir()
                artifact = data / ("platelog.sqlite3" + suffix)
                original = b"existing recovery artifact"
                artifact.write_bytes(original)
                result = self.bootstrap(data, initial=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(artifact.read_bytes(), original)
                self.assertEqual(sorted(path.name for path in data.iterdir()), [artifact.name])

    def test_initial_mode_never_replaces_configured_credentials(self):
        data = self.root / "configured"
        store = Store(data)
        original = password_verifier("Existing synthetic Admin password!")
        store.initialize_admin_password(original)
        store.set_setting("preserved-setting", "unchanged", "Synthetic setting")
        before = {path.relative_to(data): path.read_bytes() for path in data.rglob("*") if path.is_file()}
        result = self.bootstrap(data, initial=True)
        self.assertNotEqual(result.returncode, 0)
        after = {path.relative_to(data): path.read_bytes() for path in data.rglob("*") if path.is_file()}
        self.assertEqual(after, before)
        self.assertEqual(store.setting("admin_password"), original)

    def test_strong_password_stdin_keeps_normal_verifier_and_utf8_transport(self):
        data = self.root / "strong-password"
        password = 'Synthetic Admin passphrase "quoted" \\ Unicode \u00e9!'
        first = self.bootstrap(data, payload={"password": password})
        self.assertEqual(first.returncode, 0, first.stderr.decode("utf-8", errors="replace"))
        self.assertIs(json.loads(first.stdout)["password_change_required"], False)
        verifier = Store(data).setting("admin_password")
        self.assertFalse(verifier.startswith(INITIAL_ADMIN_PREFIX))
        self.assertTrue(password_matches(password, verifier))
        self.assertFalse(password_matches("admin", verifier))
        second = self.bootstrap(data, payload={"password": "A different synthetic passphrase!"})
        self.assertNotEqual(second.returncode, 0)
        self.assertEqual(Store(data).setting("admin_password"), verifier)
        self.assertNotIn(password.encode("utf-8"), first.stdout + first.stderr + second.stdout + second.stderr)

    def test_normal_mode_does_not_default_to_initial_password(self):
        for index, payload in enumerate((None, {"password": "admin"}, {"password": 42})):
            with self.subTest(payload=payload):
                data = self.root / f"invalid-{index}"
                result = self.bootstrap(data, payload=payload)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((data / "platelog.sqlite3").exists())


class InitialAdminPilotGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.strong_verifier = password_verifier("Synthetic configured Admin password!")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="platelog-initial-pilot-")
        self.addCleanup(self.temporary.cleanup)
        self.data = Path(self.temporary.name) / "data"

    def launch(self, verifier, *, allow=False):
        if verifier is not None:
            Store(self.data).initialize_admin_password(verifier)
        args = ["platelog", "pilot", "--allowed-host", "platelog.example.internal",
                "--data-dir", str(self.data), "--timezone", "UTC",
                "--tls-cert", "synthetic-cert.pem", "--tls-key", "synthetic-key.pem"]
        if allow:
            args.append("--allow-initial-admin")
        stderr = io.StringIO()
        with patch.object(sys, "argv", args), patch.object(command.ssl, "SSLContext") as tls, \
                patch.object(command, "run_preview") as run, patch.object(command, "record_event"), \
                contextlib.redirect_stderr(stderr):
            try:
                command.main()
            except SystemExit as error:
                return error.code, run.call_count, stderr.getvalue()
            tls.return_value.load_cert_chain.assert_called_once_with(Path("synthetic-cert.pem"), Path("synthetic-key.pem"))
            return 0, run.call_count, stderr.getvalue()

    def test_pilot_rejects_initial_admin_without_explicit_flag(self):
        # A marked verifier is sufficient here: this test covers the launch
        # guard, while bootstrap tests verify the salted password itself.
        code, calls, _ = self.launch(INITIAL_ADMIN_PREFIX + self.strong_verifier)
        self.assertEqual(code, 2)
        self.assertEqual(calls, 0)

    def test_pilot_accepts_initial_admin_only_with_explicit_flag(self):
        code, calls, errors = self.launch(INITIAL_ADMIN_PREFIX + self.strong_verifier, allow=True)
        self.assertEqual(code, 0, errors)
        self.assertEqual(calls, 1)

    def test_missing_admin_is_rejected_even_with_explicit_flag(self):
        for allow in (False, True):
            with self.subTest(allow=allow):
                code, calls, _ = self.launch(None, allow=allow)
                self.assertEqual(code, 2)
                self.assertEqual(calls, 0)

    def test_normal_configured_password_accepts_either_launch_mode(self):
        for allow in (False, True):
            with self.subTest(allow=allow):
                code, calls, errors = self.launch(self.strong_verifier, allow=allow)
                self.assertEqual(code, 0, errors)
                self.assertEqual(calls, 1)

    def test_initial_admin_flag_is_not_a_preview_option(self):
        with patch.object(sys, "argv", ["platelog", "preview", "--allow-initial-admin"]), \
                patch.object(command, "run_preview") as run, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                command.main()
        self.assertEqual(error.exception.code, 2)
        run.assert_not_called()


class InitialAdminSetupContractTests(unittest.TestCase):
    def test_installer_and_launcher_keep_initial_mode_explicit_and_typed(self):
        setup = PILOT_ROOT / "Setup.ps1"
        launcher = PILOT_ROOT / "Start-PlateLog.ps1"
        setup_source = setup.read_text(encoding="utf-8-sig")
        launcher_source = launcher.read_text(encoding="utf-8-sig")
        self.assertIn("[switch]$UseInitialAdmin", setup_source)
        self.assertIn("AllowInitialAdminSetup=[bool]$UseInitialAdmin", setup_source)
        self.assertIn("$UseInitialAdmin -and $AdminPassword", setup_source)
        self.assertIn("--initial-admin", setup_source)
        self.assertIn("$settings.AllowInitialAdminSetup -isnot [bool]", launcher_source)
        self.assertIn("--allow-initial-admin", launcher_source)
        if os.name != "nt":
            return
        powershell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        # Parse both production scripts, then exercise only the actual saved-
        # permission and conflicting-option statements. No installer, process,
        # certificate, ACL or UAC operation is executed by this harness.
        script = r'''
$Setup = $env:PLATELOG_TEST_SETUP
$Launcher = $env:PLATELOG_TEST_LAUNCHER
$ErrorActionPreference = 'Stop'
$parsed = @{}
foreach ($entry in @(@('setup',$Setup),@('launcher',$Launcher))) {
    $tokens = $null; $errors = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile($entry[1],[ref]$tokens,[ref]$errors)
    if ($errors.Count) { throw ($errors | Out-String) }
    $parsed[$entry[0]] = $ast
}
$guard = @($parsed.launcher.EndBlock.Statements | Where-Object {
    $_ -is [Management.Automation.Language.IfStatementAst] -and $_.Extent.Text.Contains('AllowInitialAdminSetup')
})
if ($guard.Count -ne 1) { throw 'Expected one initial Admin permission guard.' }
$guardBlock = [scriptblock]::Create($guard[0].Extent.Text)
$outcomes = @{}
foreach ($entry in @(@('absent',$null),@('false',$false),@('true',$true),@('string-true','true'),@('string-false','false'),@('number',1),@('null',$null))) {
    $settings = if ($entry[0] -eq 'absent') { [pscustomobject]@{} } else { [pscustomobject]@{AllowInitialAdminSetup=$entry[1]} }
    $arguments = @()
    try {
        . $guardBlock
        $outcomes[$entry[0]] = if ($arguments -contains '--allow-initial-admin') { 'allowed' } else { 'default' }
    } catch { $outcomes[$entry[0]] = 'rejected' }
}
$conflict = @($parsed.setup.EndBlock.Statements | Where-Object {
    $_ -is [Management.Automation.Language.IfStatementAst] -and $_.Extent.Text.Contains('$UseInitialAdmin -and $AdminPassword')
})
if ($conflict.Count -ne 1) { throw 'Expected one conflicting-option guard.' }
$UseInitialAdmin = [switch]$true; $AdminPassword = ConvertTo-SecureString 'Synthetic passphrase!' -AsPlainText -Force
try { . ([scriptblock]::Create($conflict[0].Extent.Text)); $outcomes.conflict = 'allowed' }
catch { $outcomes.conflict = 'rejected' }
finally { $AdminPassword.Dispose() }
$outcomes | ConvertTo-Json -Compress
'''
        environment = {key: value for key, value in os.environ.items() if key.casefold() != "psmodulepath"}
        environment.update(PLATELOG_TEST_SETUP=str(setup), PLATELOG_TEST_LAUNCHER=str(launcher))
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        result = subprocess.run([str(powershell), "-NoProfile", "-EncodedCommand", encoded],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=environment)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "absent": "default", "false": "default", "true": "allowed",
            "string-true": "rejected", "string-false": "rejected", "number": "rejected", "null": "rejected",
            "conflict": "rejected",
        })


if __name__ == "__main__":
    unittest.main()
