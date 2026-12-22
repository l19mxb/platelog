"""Offline update compatibility, media verification and protected extraction."""

from hashlib import sha256
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from platelog import updates


CURRENT = "1" * 40
TARGET = "5" * 40
EARLIER = "2" * 40
BRIDGE = "3" * 40


def release(commit=CURRENT, version="1.2.0"):
    return {"commit": commit, "distribution": "windows-server", "launch_command": "run", "release_version": version,
            "python_reference": "3.15.3", "sqlite_reference": "3.53.4", "openssl_reference": "3.5.10"}


def policy(supported=(CURRENT,), bridges=None):
    return {"schema_version": 1, "data_policy": "cold-copy", "from_commits": list(supported),
            "bridge_commits": {} if bridges is None else bridges}


def checksum(data):
    return sha256(data).hexdigest()


class OfflineUpdateTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.zip_path = self.root / "PlateLog-Windows-Offline.zip"
        self.extracted = self.root / "candidate"

    def test_application_identity_reads_each_package_without_recovery_configuration(self):
        for name, metadata, expected in (
            ("earlier", {"commit": EARLIER}, (None, EARLIER)),
            ("current", release(), ("1.2.0", CURRENT)),
            ("invalid-version", dict(release(TARGET), release_version="<invalid>"), (None, TARGET)),
            ("invalid-commit", {"commit": "<invalid>", "release_version": "1.2.0"}, (None, None)),
            ("unrecorded", None, (None, None)),
        ):
            with self.subTest(package=name):
                app = self.root / name / "app"
                app.mkdir(parents=True)
                if metadata is not None:
                    (app.parent / updates.REVISION).write_text(json.dumps(metadata), encoding="utf-8")
                self.assertEqual(updates.application_identity(app), expected)

    def test_source_identity_reads_the_checkout_commit_only_when_git_metadata_exists(self):
        source = self.root / "source"
        source.mkdir()
        (source / ".git").write_text("gitdir: path-to-worktree-metadata\n", encoding="utf-8")
        with patch("platelog.updates.subprocess.check_output", return_value=f"{CURRENT}\n".encode("ascii")) as git:
            self.assertEqual(updates.application_identity(source), (None, CURRENT))
            self.assertEqual(git.call_args.args[0], ["git", "-C", str(source), "rev-parse", "--verify", "HEAD"])

    def make_zip(self, target=None, *, additions=None, extra_unlisted=None, change_after_manifest=None, remove=None):
        files = {name: (name + "\n").encode("ascii") for name in updates.REQUIRED - {updates.REVISION}}
        files["wheels/reviewed_dependency.whl"] = b"test fixture"
        if remove:
            del files[remove]
        if additions:
            files.update(additions)
        target = dict(release(TARGET, "1.5.0"), update=policy()) if target is None else dict(target)
        target["application_files_sha256"] = {name: checksum(data) for name, data in files.items() if name.startswith("app/")}
        files[updates.REVISION] = json.dumps(target).encode("ascii")
        files[updates.HASHES] = "".join(f"{checksum(data)}  {name}\n" for name, data in sorted(files.items())).encode("ascii")
        if extra_unlisted:
            files.update(extra_unlisted)
        if change_after_manifest:
            files.update(change_after_manifest)
        with ZipFile(self.zip_path, "w") as archive:
            for info, data in files.items():
                if isinstance(info, str) and "\\" in info:
                    raw_name = info
                    info = ZipInfo(raw_name)
                    # Windows' ZipInfo constructor normally normalises this separator.
                    info.filename = raw_name
                archive.writestr(info, data)
        return checksum(self.zip_path.read_bytes())

    def test_supported_version_jump_and_atomic_extraction(self):
        digest = self.make_zip(dict(release(TARGET, "1.5.0"), update=policy((CURRENT,))))
        result = updates.inspect_update(self.zip_path, digest.upper(), release())
        self.assertEqual(result, {"status": "ready", "current_commit": CURRENT, "target_commit": TARGET,
                                 "current_version": "1.2.0", "target_version": "1.5.0", "bridge_commit": None,
                                 "message": "The package supports a direct update from this release."})
        self.assertFalse(self.extracted.exists())
        self.assertEqual(updates.unpack_update(self.zip_path, digest, release(), self.extracted), result)
        self.assertEqual(updates.read_release(self.extracted)["commit"], TARGET)
        self.assertEqual((self.extracted / "Setup.ps1").read_text(encoding="ascii"), "Setup.ps1\n")

    def test_unlisted_source_cannot_be_extracted(self):
        digest = self.make_zip()
        decision = updates.inspect_update(self.zip_path, digest, release(EARLIER))
        self.assertEqual(decision["status"], "unsupported")
        with self.assertRaisesRegex(ValueError, "does not support"):
            updates.unpack_update(self.zip_path, digest, release(EARLIER), self.extracted)
        self.assertFalse(self.extracted.exists())

    def test_required_bridge_rejects_extraction_and_identifies_release(self):
        digest = self.make_zip(dict(release(TARGET), update=policy(bridges={EARLIER: BRIDGE})))
        decision = updates.inspect_update(self.zip_path, digest, release(EARLIER))
        self.assertEqual(decision["status"], "bridge_required")
        self.assertEqual(decision["bridge_commit"], BRIDGE)
        with self.assertRaisesRegex(ValueError, f"Install release {BRIDGE[:12]} first"):
            updates.unpack_update(self.zip_path, digest, release(EARLIER), self.extracted)
        self.assertFalse(self.extracted.exists())

    def test_same_commit_install_only_and_runtime_change(self):
        cases = [
            (dict(release(CURRENT), update=policy((EARLIER,))), "already installed"),
            (release(TARGET), "fresh installation"),
            (dict(release(TARGET, "1.1.9"), update=policy()), "older than the installed release"),
            (dict(release(TARGET), update=policy(), sqlite_reference="3.54.0"), "different runtime"),
        ]
        for target, message in cases:
            with self.subTest(message=message):
                digest = self.make_zip(target)
                result = updates.inspect_update(self.zip_path, digest, release())
                self.assertEqual(result["status"], "unsupported")
                self.assertIn(message, result["message"])

    def test_invalid_compatibility_graph(self):
        for invalid in (policy((TARGET,)), policy((CURRENT, CURRENT)), policy(bridges={CURRENT: BRIDGE}),
                        policy(bridges={EARLIER: EARLIER}), policy(bridges={EARLIER: TARGET}),
                        dict(policy(), schema_version=True)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                updates.validate_update_policy(invalid, TARGET)

    def test_approved_archive_digest_is_required(self):
        self.make_zip()
        with self.assertRaisesRegex(ValueError, "does not match"):
            updates.inspect_update(self.zip_path, "0" * 64, release())
        with self.assertRaisesRegex(ValueError, "approved SHA-256"):
            updates.inspect_update(self.zip_path, "", release())

    def test_file_changed_after_manifest_does_not_publish_candidate(self):
        digest = self.make_zip(change_after_manifest={"Setup.ps1": b"different bytes"})
        with self.assertRaisesRegex(ValueError, "file failed SHA-256"):
            updates.unpack_update(self.zip_path, digest, release(), self.extracted)
        self.assertFalse(self.extracted.exists())
        self.assertEqual(list(self.root.glob(".platelog-update-*")), [])

    def test_missing_required_and_unlisted_member_are_rejected(self):
        missing = self.make_zip(remove="Start-PlateLog.ps1")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            updates.inspect_update(self.zip_path, missing, release())
        unlisted = self.make_zip(extra_unlisted={"untracked.txt": b"unlisted"})
        with self.assertRaisesRegex(ValueError, "does not match its members"):
            updates.inspect_update(self.zip_path, unlisted, release())

    def test_unsafe_and_case_conflicting_paths_are_rejected(self):
        for name in ("../outside.txt", "setup\\escape.txt", "docs/CON.txt", "docs/trailing.", "setup.ps1"):
            with self.subTest(name=name):
                digest = self.make_zip(additions={name: b"fixture"})
                with self.assertRaisesRegex(ValueError, "unsafe or duplicate"):
                    updates.unpack_update(self.zip_path, digest, release(), self.extracted)
                self.assertFalse(self.extracted.exists())

    def test_member_with_link_metadata_is_rejected(self):
        info = ZipInfo("linked.txt")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        digest = self.make_zip(extra_unlisted={info: b"destination"})
        with self.assertRaisesRegex(ValueError, "unsafe or duplicate"):
            updates.inspect_update(self.zip_path, digest, release())

    def test_extraction_preserves_existing_target(self):
        digest = self.make_zip()
        self.extracted.mkdir()
        marker = self.extracted / "keep.txt"
        marker.write_text("original", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "new update extraction directory"):
            updates.unpack_update(self.zip_path, digest, release(), self.extracted)
        self.assertEqual(marker.read_text(encoding="ascii"), "original")

    def test_zip_size_and_directory_metadata_are_bounded(self):
        digest = self.make_zip()
        with patch.object(updates, "MAX_UPDATE_ZIP_BYTES", 32), self.assertRaisesRegex(ValueError, "allowed ZIP size"):
            updates.inspect_update(self.zip_path, digest, release())
        with patch.object(updates, "MAX_ZIP_DIRECTORY_BYTES", 8), self.assertRaisesRegex(ValueError, "oversized offline ZIP directory"):
            updates.inspect_update(self.zip_path, digest, release())


if __name__ == "__main__":
    unittest.main()
