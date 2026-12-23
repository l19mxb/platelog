"""Exercise the Windows PowerShell launcher with inert, locally generated media."""

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from zipfile import ZipFile


SOURCE = Path(__file__).resolve().parents[1]
LAUNCHER = "Start-PlateLog-Setup.cmd"
WIZARD = "Setup-PlateLog-Wizard.ps1"
RESTORE = "Restore-PlateLog.ps1"
ZIP_NAME = "PlateLog-Setup-Wizard-v3.zip"
DOWNLOAD_MARK = ":Zone.Identifier"
CHECKSUM_PROMPT = '    "        $approved = (& {"'
CHECKSUM_END = '    "        });"'
ERROR_DIALOG = "[void][Windows.Forms.MessageBox]::Show($_.Exception.Message, 'PlateLog Setup', 'OK', 'Error')"


@unittest.skipUnless(os.name == "nt", "requires Windows PowerShell and NTFS streams")
class SetupLauncherTests(unittest.TestCase):
    def setUp(self):
        # Under Windows PowerShell, this must be on a local NTFS volume.
        scratch = tempfile.TemporaryDirectory(prefix="platelog launcher ")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.extracted = self.root / "PlateLog's copied setup (1)"
        self.extracted.mkdir()
        self.zip = self.root / ZIP_NAME
        self.receipt = self.root / "wizard-started.txt"

    def prepare_media(self, *, mock_prompt=False):
        launch = (SOURCE / LAUNCHER).read_text(encoding="ascii")
        if mock_prompt:
            # Change only the two dialog calls in this disposable fixture.
            self.assertEqual(launch.count(CHECKSUM_PROMPT), 1)
            self.assertEqual(launch.count(ERROR_DIALOG), 1)
            start = launch.index(CHECKSUM_PROMPT)
            end = launch.index(CHECKSUM_END, start) + len(CHECKSUM_END)
            launch = launch[:start] + '    "$approved = ([string]$env:PLATELOG_FIXTURE_APPROVED_SHA).Trim();"' + launch[end:]
            launch = launch.replace(ERROR_DIALOG, "[Console]::Error.WriteLine($_.Exception.Message)")

        scripts = {
            path.name: b"# inert setup helper\r\n" for path in SOURCE.glob("*.ps1")
        }
        scripts[RESTORE] = b"# inert restore helper\r\n"
        scripts[WIZARD] = b"Set-Content -LiteralPath $env:PLATELOG_FIXTURE_RECEIPT -Value 'started'\r\n"
        scripts[LAUNCHER] = launch.replace("\n", "\r\n").encode("ascii")
        scripts["Uninstall PlateLog.cmd"] = b"@exit /b 0\r\n"
        scripts["PlateLog-Windows-Offline.zip"] = b"inert offline application archive"
        with ZipFile(self.zip, "w") as archive:
            for name, body in scripts.items():
                archive.writestr(name, body)
                (self.extracted / name).write_bytes(body)
        self.approved_hash = hashlib.sha256(self.zip.read_bytes()).hexdigest()

    def mark(self, name):
        Path(str(self.extracted / name) + DOWNLOAD_MARK).write_text("[ZoneTransfer]\nZoneId=3\n", encoding="ascii")

    def has_mark(self, name):
        return Path(str(self.extracted / name) + DOWNLOAD_MARK).exists()

    def launch(self, *, policy="RemoteSigned", approved_hash=None):
        env = dict(os.environ, PLATELOG_FIXTURE_RECEIPT=str(self.receipt), PSExecutionPolicyPreference=policy,
                   PLATELOG_FIXTURE_APPROVED_SHA=self.approved_hash if approved_hash is None else approved_hash)
        launcher = self.extracted / LAUNCHER
        command = f'"{os.environ["SystemRoot"]}\\System32\\cmd.exe" /d /s /c ""{launcher}""'
        return subprocess.run(command, input="\n", capture_output=True, text=True, env=env, timeout=30)

    def test_unmarked_setup_starts_without_the_original_zip(self):
        self.prepare_media()
        self.zip.unlink()
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.receipt.is_file())

    def test_verified_zip_allows_running_a_marked_wizard_and_worker(self):
        self.prepare_media(mock_prompt=True)
        self.mark(WIZARD)
        self.mark("Install-PlateLogOffline.ps1")
        self.mark(RESTORE)
        self.mark("PlateLog-Windows-Offline.zip")
        result = self.launch(approved_hash=f"sha256:{self.approved_hash.upper()}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.receipt.is_file())
        for name in (WIZARD, "Install-PlateLogOffline.ps1", RESTORE, "PlateLog-Windows-Offline.zip"):
            self.assertFalse(self.has_mark(name), name)

    def test_tampered_archive_does_not_unblock_any_setup_file(self):
        self.prepare_media(mock_prompt=True)
        self.mark(WIZARD)
        with self.zip.open("ab") as stream:
            stream.write(b"unexpected bytes")
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match the approved SHA-256", result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertTrue(self.has_mark(WIZARD))

    def test_tampered_restore_helper_blocks_setup(self):
        self.prepare_media(mock_prompt=True)
        self.mark(RESTORE)
        with (self.extracted / RESTORE).open("ab") as stream:
            stream.write(b"# edited helper\r\n")
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{RESTORE} differs from the approved ZIP", result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertTrue(self.has_mark(RESTORE))

    def test_tampered_extracted_helper_does_not_unblock_the_wizard(self):
        self.prepare_media(mock_prompt=True)
        self.mark(WIZARD)
        with (self.extracted / "PlateLogFirewall.ps1").open("ab") as stream:
            stream.write(b"# edited helper\r\n")
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PlateLogFirewall.ps1 differs from the approved ZIP", result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertTrue(self.has_mark(WIZARD))

    def test_tampered_recovery_helper_blocks_setup(self):
        self.prepare_media(mock_prompt=True)
        helper = "PlateLogSetupRecovery.ps1"
        self.mark(helper)
        with (self.extracted / helper).open("ab") as stream:
            stream.write(b"# edited recovery helper\r\n")
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{helper} differs from the approved ZIP", result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertTrue(self.has_mark(helper))

    def test_declining_verification_keeps_the_marker(self):
        self.prepare_media(mock_prompt=True)
        self.mark(WIZARD)
        result = self.launch(approved_hash="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertTrue(self.has_mark(WIZARD))

    def test_allsigned_still_rejects_unsigned_setup_scripts(self):
        self.prepare_media(mock_prompt=True)
        self.mark(WIZARD)
        result = self.launch(policy="AllSigned")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Windows requires signed PowerShell scripts", result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertTrue(self.has_mark(WIZARD))

    def test_invalid_checksum_keeps_the_marker(self):
        self.prepare_media(mock_prompt=True)
        self.mark(WIZARD)
        result = self.launch(approved_hash="not-a-digest")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("64-character SHA-256", result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertTrue(self.has_mark(WIZARD))

    def test_retry_folder_uses_the_original_zip_with_matching_name(self):
        self.prepare_media(mock_prompt=True)
        self.zip.rename(self.root / (self.extracted.name + ".zip"))
        self.zip.write_bytes(b"stale copy with the default filename")
        self.mark(WIZARD)
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.receipt.is_file())


if __name__ == "__main__":
    unittest.main()
