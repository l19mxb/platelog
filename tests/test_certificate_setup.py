import importlib.util
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path


APP = Path(__file__).resolve().parents[1]
SOURCE = APP / "deploy/windows-server"
if not (SOURCE / "check_certificate.py").is_file():
    SOURCE = APP.parent / "setup"
PS51 = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"


@unittest.skipUnless(os.name == "nt" and PS51.is_file(), "Windows certificate setup uses Windows PowerShell 5.1 / .NET")
class CertificateSetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="platelog TLS test ")
        cls.root = Path(cls.temporary.name).resolve()
        def cleanup():
            assert cls.root.is_relative_to(Path(tempfile.gettempdir()).resolve()) and cls.root.name.startswith("platelog TLS test ")
            cls.temporary.cleanup()
        cls.addClassCleanup(cleanup)
        runner = APP / "tests/certificate_setup_cases.ps1"
        # A Python child of PowerShell 7 otherwise inherits Core-only module paths.
        environment = {key: value for key, value in os.environ.items() if key.casefold() != "psmodulepath"}
        result = subprocess.run([str(PS51), "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(runner),
                                 "-Source", str(SOURCE), "-Python", sys.executable, "-Root", str(cls.root)],
                                capture_output=True, encoding="utf-8", errors="replace", timeout=120, env=environment)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        cls.cases = json.loads((cls.root / "cases.json").read_text(encoding="utf-8-sig"))

    def test_default_choice_is_it_managed_and_lifetime_is_selectable(self):
        self.assertEqual(self.cases["default_menu"], "ITManaged")
        self.assertEqual(self.cases["fallback_menu"], "PlateLogGenerated")
        self.assertEqual(self.cases["chosen_days"], 90)
        self.assertEqual(self.cases["default"]["LifetimeDays"], 365)
        self.assertEqual(self.cases["generated"]["LifetimeDays"], 180)
        expires = datetime.fromisoformat(self.cases["generated"]["ExpiresUtc"])
        self.assertAlmostEqual((expires - datetime.now(timezone.utc)).total_seconds() / 86400, 180, delta=.02)

    def test_it_managed_mode_uses_supplied_expiry_and_preserves_files(self):
        self.assertEqual(self.cases["managed"]["Mode"], "ITManaged")
        self.assertEqual(self.cases["managed"]["ExpiresUtc"], self.cases["generated"]["ExpiresUtc"])
        self.assertIsNone(self.cases["managed"]["LifetimeDays"])
        self.assertEqual(self.cases["managed"]["PrivateKeyPath"], self.cases["generated"]["PrivateKeyPath"])

    def test_validation_rejects_wrong_name_untrusted_certificate_and_key(self):
        case = self.cases["generated"]
        command = [sys.executable, "-I", "-B", str(SOURCE / "check_certificate.py"), "--certificate", case["CertificatePath"],
                   "--private-key", case["PrivateKeyPath"], "--server-name"]
        for name, trust in (("wrong.example.internal", case["TrustBundlePath"]), ("platelog.example.internal", None)):
            with self.subTest(name=name, trusted=bool(trust)):
                args = command + [name] + (["--trust-ca", trust] if trust else [])
                result = subprocess.run(args, capture_output=True, timeout=20)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stderr)["error_type"], "SSLCertVerificationError")
        self.assertTrue(self.cases["failed_validation_preserved"])

    def test_renewal_keeps_previous_material_and_changes_public_certificate(self):
        self.assertEqual(self.cases["renewed"]["LifetimeDays"], 90)
        self.assertNotEqual(self.cases["renewed"]["CertificateSHA256"], self.cases["generated"]["CertificateSHA256"])
        self.assertTrue(self.cases["old_key_preserved"])

    def test_keys_are_restricted_and_windows_trust_store_is_unchanged(self):
        self.assertEqual(self.cases["rsa_bits"], 3072)
        self.assertTrue(self.cases["key_runtime_read_only"])
        self.assertTrue(self.cases["windows_store_unchanged"])

    def test_unsafe_server_names_are_rejected(self):
        self.assertEqual(self.cases["invalid_names_rejected"], 5)

    def test_launcher_allows_informational_stderr_and_rejects_failed_exit(self):
        result = self.cases["launcher_logging"]
        self.assertTrue(result["stderr_survived"], result["error"])
        self.assertTrue(result["completed"])
        self.assertTrue(result["nonzero_exit_rejected"])

    def test_expired_future_missing_san_and_wrong_purpose_are_rejected(self):
        self.assertEqual(self.cases["invalid_certificates"], {name: True for name in ("expired", "future", "missing-san", "wrong-purpose")})

    def test_admin_bootstrap_accepts_stdin_and_refuses_to_reset_credentials(self):
        from platelog.credentials import password_matches
        from platelog.store import Store
        data = self.root / "bootstrap-data"
        password = "Synthetic setup passphrase \"quoted\" \\ unicode \u00e9!"
        args = [sys.executable, "-I", "-B", str(SOURCE / "bootstrap_admin.py"), "--app-dir", str(APP), "--data-dir", str(data)]
        first = subprocess.run(args, input=json.dumps({"password": password}).encode(), capture_output=True, timeout=20)
        self.assertEqual(first.returncode, 0, first.stderr.decode())
        original = Store(data).setting("admin_password")
        self.assertTrue(password_matches(password, original))
        second = subprocess.run(args, input=json.dumps({"password": "Different synthetic passphrase!"}).encode(), capture_output=True, timeout=20)
        self.assertNotEqual(second.returncode, 0)
        self.assertEqual(Store(data).setting("admin_password"), original)
        self.assertNotIn(password.encode(), first.stdout + first.stderr + second.stdout + second.stderr)

    def test_manifest_verification_needs_no_python_and_installation_rejects_missing_python_before_writes(self):
        setup = SOURCE / 'Setup.ps1'
        if not setup.is_file():
            setup = APP.parent / 'Setup.ps1'
        production = setup.read_text(encoding='utf-8-sig')
        elevation = '#Requires -RunAsAdministrator\n'
        self.assertEqual(production.count(elevation), 1)
        # Exercise the unmodified installer body without a host UAC prompt.
        # Production retains its elevation requirement; the exact packaged
        # script is exercised by the elevated offline Windows acceptance run.
        body = production.replace(elevation, '', 1)
        package = self.root / 'verify-without-runtime'
        package.mkdir()
        members = {'Setup.ps1': body.encode(), 'Start-PlateLog.ps1': b'# synthetic placeholder\n',
            'Set-PlateLogCertificate.ps1': b'# synthetic placeholder\n',
            'setup/CertificateSetup.ps1': b'# synthetic placeholder\n',
            'setup/check_certificate.py': b'# synthetic placeholder\n',
            'setup/bootstrap_admin.py': b'# synthetic placeholder\n',
            'app/platelog/__main__.py': b'# synthetic placeholder\n',
            'app/platelog/runtime_policy.py': b'# synthetic placeholder\n',
            'Install-PlateLogTask.ps1': b'# synthetic placeholder\n',
            'SOURCE-REVISION.json': json.dumps({'distribution':'windows-server','launch_command':'run','python_reference':'3.15.3'}).encode(),
            'requirements.offline.txt': b'# no runtime installed\n'}
        for name, value in members.items():
            destination = package / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(value)
        manifest = ''.join(f'{hashlib.sha256(value).hexdigest()}  {name}\n' for name, value in sorted(members.items()))
        (package / 'SHA256SUMS.txt').write_text(manifest, encoding='ascii')
        environment = {key: value for key, value in os.environ.items() if key.casefold() != 'psmodulepath'}
        command = [str(PS51), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned', '-File', str(package / 'Setup.ps1')]
        before = {str(path.relative_to(package)): hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in package.rglob('*') if path.is_file()}
        for suffix in (['-VerifyOnly'], ['-VerifyOnly', '-PythonPath', str(self.root / 'not-installed/python.exe')]):
            with self.subTest(suffix=suffix):
                result = subprocess.run(command + suffix, capture_output=True, text=True, timeout=20, env=environment)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('Verified 11 package files.', result.stdout)
        data, config = self.root / 'must-not-create-data', self.root / 'must-not-create-config'
        result = subprocess.run(command + ['-NonInteractive', '-SiteName', 'synthetic.example.internal',
            '-DataDirectory', str(data), '-ConfigurationDirectory', str(config)],
            capture_output=True, text=True, timeout=20, env=environment)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Supply -PythonPath for installation', result.stdout + result.stderr)
        self.assertNotIn('mandatory parameters', result.stdout + result.stderr)
        self.assertFalse(data.exists())
        self.assertFalse(config.exists())
        after = {str(path.relative_to(package)): hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in package.rglob('*') if path.is_file()}
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
