"""Packed-photo recovery coverage and real legacy-layout compatibility."""

import copy
import hashlib
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

from platelog import archives, backup_receipts, backups
from tests import test_backups as backup_fixture


MAGIC = b"PLATELOG-PHOTOS\x00\x02\n"
HEADER = struct.Struct(">16sQ")
NOW = backup_fixture.NOW


def unpack_photos(content):
    """Independent fixture decoder; never substitutes for production validation."""
    assert content.startswith(MAGIC)
    cursor = len(MAGIC)
    result = []
    while cursor < len(content):
        identity, length = HEADER.unpack_from(content, cursor)
        cursor += HEADER.size
        image = content[cursor:cursor + length]
        assert len(image) == length
        cursor += length
        result.append((identity.hex(), image))
    assert cursor == len(content)
    return result


def pack_photos(records):
    return MAGIC + b"".join(HEADER.pack(bytes.fromhex(identity), len(image)) + image
                             for identity, image in records)


class BackupFormat2Tests(unittest.TestCase):
    # Reuse the existing synthetic recovery setup without inheriting its tests.
    setUp = backup_fixture.BackupTests.setUp
    event = backup_fixture.BackupTests.event
    artifact = backup_fixture.BackupTests.artifact
    run_backup = backup_fixture.BackupTests.run_backup

    def make_backup(self, count=3, *, archived=False):
        for number in range(count):
            self.event(age=200 if archived and number == 0 else 0,
                       plate=f"PACK{number:03d}")
        if archived:
            self.assertEqual(archives.archive_now(self.store, now_ms=NOW)["passages"], 1)
        result = self.run_backup()
        artifact = self.artifact(result)
        with ZipFile(artifact) as archive:
            content = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(content["manifest.json"])
        self.assertEqual(manifest["format"], 2)
        return artifact, manifest, content

    def write_fixture(self, manifest, content, name="changed.zip"):
        artifact = self.root / name
        with ZipFile(artifact, "x", compression=ZIP_STORED) as archive:
            for member, value in content.items():
                if member != "manifest.json":
                    archive.writestr(member, value)
            archive.writestr("manifest.json", json.dumps(manifest, separators=(",", ":")).encode())
        return artifact

    def replace_pack(self, manifest, content, value):
        member = manifest["components"]["photo_packs"][0]["member"]
        content[member] = value
        manifest["files"][member].update(sha256=hashlib.sha256(value).hexdigest(), bytes=len(value))

    def assert_rejected_before_extract(self, artifact):
        target = self.root / (artifact.stem + "-extracted")
        with self.assertRaises(backups.BackupUnavailable):
            backups.extract_backup(artifact, target)
        self.assertFalse(target.exists(), "Invalid photo packs must fail before target creation")

    def legacy_fixture(self, manifest, content):
        """Convert actual small fixture JPEGs to the complete format-1 layout."""
        manifest, content = copy.deepcopy(manifest), dict(content)
        photos = []
        for item in manifest["components"].pop("photo_packs"):
            for identity, image in unpack_photos(content.pop(item["member"])):
                member = "data/images/" + identity + ".jpg"
                digest = hashlib.sha256(image).hexdigest()
                photos.append({"id": identity, "member": member, "sha256": digest, "bytes": len(image)})
                content[member] = image
                manifest["files"][member] = {"sha256": digest, "bytes": len(image), "role": "photo"}
            del manifest["files"][item["member"]]
        manifest["format"] = 1
        manifest["components"]["images"] = photos
        return manifest, content

    def test_format2_roundtrip_preserves_snapshot_and_every_photo(self):
        artifact, manifest, content = self.make_backup(3, archived=True)
        self.assertEqual(manifest["components"]["images"], [])
        self.assertEqual(manifest["counts"], {"passages": 3, "photos": 3, "archives": 1})
        self.assertEqual(backups.validate_backup(artifact), manifest)
        records = [record for item in manifest["components"]["photo_packs"]
                   for record in unpack_photos(content[item["member"]])]
        self.assertEqual([identity for identity, _ in records], sorted(identity for identity, _ in records))
        self.assertEqual(len({identity for identity, _ in records}), 3)
        target = self.root / "restored-format2"
        self.assertEqual(backups.extract_backup(artifact, target), manifest)
        for identity, image in records:
            self.assertEqual((target / "data/images" / (identity + ".jpg")).read_bytes(), image)
        self.assertFalse(any(name.startswith("data/images/") for name in content))
        with closing(sqlite3.connect(target / "data/platelog.sqlite3")) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT count(*) FROM archive_passages").fetchone()[0], 1)
        with self.assertRaises(backups.BackupUnavailable):
            backups.extract_backup(artifact, target)

    def test_empty_photo_snapshot_uses_no_packs_and_remains_recoverable(self):
        self.event(image=False)
        result = self.run_backup()
        manifest = backups.validate_backup(self.artifact(result))
        self.assertEqual(manifest["format"], 2)
        self.assertEqual(manifest["components"]["images"], [])
        self.assertEqual(manifest["components"]["photo_packs"], [])
        self.assertEqual(manifest["counts"]["photos"], 0)
        self.assertEqual(backups.extract_backup(self.artifact(result), self.root / "no-photo-restore"), manifest)

    def test_pack_photo_count_and_byte_limits_create_multiple_complete_packs(self):
        with patch.object(backups, "MAX_PHOTOS_PER_PACK", 2):
            artifact, manifest, content = self.make_backup(5)
            self.assertEqual([item["photos"] for item in manifest["components"]["photo_packs"]], [2, 2, 1])
            self.assertEqual(backups.validate_backup(artifact), manifest)
        records = [record for item in manifest["components"]["photo_packs"]
                   for record in unpack_photos(content[item["member"]])]
        self.assertEqual(len(records), 5)

    def test_pack_byte_limit_is_enforced_without_dropping_a_photo(self):
        image = (Path(__file__).parents[1] / "platelog/fixtures/entry.jpg").read_bytes()
        bound = len(MAGIC) + HEADER.size + len(image) + 1
        with patch.object(backups, "MAX_PHOTO_PACK_BYTES", bound):
            artifact, manifest, content = self.make_backup(3)
            self.assertEqual([item["photos"] for item in manifest["components"]["photo_packs"]], [1, 1, 1])
            self.assertTrue(all(len(content[item["member"]]) <= bound for item in manifest["components"]["photo_packs"]))
            self.assertEqual(backups.validate_backup(artifact), manifest)

    def test_real_format1_layout_still_validates_and_extracts_hot_and_archived_photos(self):
        _, manifest, content = self.make_backup(3, archived=True)
        legacy, members = self.legacy_fixture(manifest, content)
        artifact = self.write_fixture(legacy, members, "legacy-format1.zip")
        self.assertEqual(backups.validate_backup(artifact), legacy)
        restored = self.root / "legacy-restored"
        self.assertEqual(backups.extract_backup(artifact, restored), legacy)
        self.assertEqual(len(list((restored / "data/images").glob("*.jpg"))), 3)
        for item in legacy["components"]["images"]:
            self.assertEqual(hashlib.sha256((restored / item["member"]).read_bytes()).hexdigest(), item["sha256"])

    def test_corrupt_legacy_photo_is_not_accepted_by_compatibility_dispatch(self):
        _, manifest, content = self.make_backup(1)
        legacy, members = self.legacy_fixture(manifest, content)
        member = legacy["components"]["images"][0]["member"]
        members[member] = b"x" + members[member][1:]
        self.assert_rejected_before_extract(self.write_fixture(legacy, members, "legacy-corrupt.zip"))

    def test_inner_photo_digest_is_checked_even_when_pack_digest_matches(self):
        _, manifest, content = self.make_backup(2)
        records = unpack_photos(content[manifest["components"]["photo_packs"][0]["member"]])
        identity, image = records[0]
        records[0] = identity, bytes([image[0] ^ 1]) + image[1:]
        self.replace_pack(manifest, content, pack_photos(records))
        self.assert_rejected_before_extract(self.write_fixture(manifest, content))

    def test_missing_photo_cannot_be_hidden_by_self_consistent_manifest_totals(self):
        _, manifest, content = self.make_backup(3)
        records = unpack_photos(content[manifest["components"]["photo_packs"][0]["member"]])[:-1]
        self.replace_pack(manifest, content, pack_photos(records))
        manifest["components"]["photo_packs"][0]["photos"] = 2
        manifest["counts"]["photos"] = 2
        self.assert_rejected_before_extract(self.write_fixture(manifest, content))

    def test_extra_photo_cannot_be_hidden_by_self_consistent_manifest_totals(self):
        _, manifest, content = self.make_backup(2)
        records = unpack_photos(content[manifest["components"]["photo_packs"][0]["member"]])
        extra = next(value for value in ("0" * 32, "f" * 32) if value not in {item[0] for item in records})
        records.append((extra, records[0][1]))
        records.sort()
        self.replace_pack(manifest, content, pack_photos(records))
        manifest["components"]["photo_packs"][0]["photos"] = 3
        manifest["counts"]["photos"] = 3
        self.assert_rejected_before_extract(self.write_fixture(manifest, content))

    def test_duplicate_and_reordered_photo_ids_are_rejected(self):
        _, original, original_content = self.make_backup(3)
        member = original["components"]["photo_packs"][0]["member"]
        records = unpack_photos(original_content[member])
        for label, changed in (("duplicate", [records[0], records[0], records[2]]), ("reordered", list(reversed(records)))):
            with self.subTest(label=label):
                manifest, content = copy.deepcopy(original), dict(original_content)
                self.replace_pack(manifest, content, pack_photos(changed))
                self.assert_rejected_before_extract(self.write_fixture(manifest, content, label + ".zip"))

    def test_pack_magic_partial_headers_truncated_images_and_trailing_bytes_are_rejected(self):
        _, original, original_content = self.make_backup(1)
        member = original["components"]["photo_packs"][0]["member"]
        valid = original_content[member]
        malformed = {"magic": b"x" + valid[1:], "header": MAGIC + b"\x00",
                     "image": valid[:-1], "trailing": valid + b"x",
                     "oversized": MAGIC + HEADER.pack(bytes.fromhex("a" * 32), 3 * 1024 * 1024 + 1)}
        for label, value in malformed.items():
            with self.subTest(label=label):
                manifest, content = copy.deepcopy(original), dict(original_content)
                self.replace_pack(manifest, content, value)
                self.assert_rejected_before_extract(self.write_fixture(manifest, content, label + ".zip"))

    def test_declared_photo_totals_and_pack_counts_are_strict_and_match_snapshot(self):
        _, original, content = self.make_backup(2)
        for number, value in enumerate((0, 3, True, "2", 2.0)):
            with self.subTest(value=value):
                manifest = copy.deepcopy(original)
                manifest["counts"]["photos"] = value
                self.assert_rejected_before_extract(self.write_fixture(manifest, content, f"count-{number}.zip"))
        for number, value in enumerate((0, -1, True, "2", 2.0)):
            with self.subTest(pack_count=value):
                manifest = copy.deepcopy(original)
                manifest["components"]["photo_packs"][0]["photos"] = value
                self.assert_rejected_before_extract(self.write_fixture(manifest, content, f"pack-count-{number}.zip"))

    def test_null_scalar_and_list_count_structures_are_rejected_before_extraction(self):
        _, original, content = self.make_backup(1)
        for number, value in enumerate((None, "one", [], [1], True, 1)):
            with self.subTest(counts=value):
                manifest = copy.deepcopy(original)
                manifest["counts"] = value
                self.assert_rejected_before_extract(self.write_fixture(manifest, content, f"counts-structure-{number}.zip"))

    def test_pack_paths_roles_and_unreferenced_members_are_rejected(self):
        _, original, original_content = self.make_backup(1)
        old_member = original["components"]["photo_packs"][0]["member"]
        for number, member in enumerate(("../outside.bin", "photos/../00000000.bin", "photos\\00000000.bin", "photos/00000000.BIN", "photos/0.bin")):
            with self.subTest(member=member):
                manifest, content = copy.deepcopy(original), dict(original_content)
                manifest["components"]["photo_packs"][0]["member"] = member
                manifest["files"][member] = manifest["files"].pop(old_member)
                content[member] = content.pop(old_member)
                self.assert_rejected_before_extract(self.write_fixture(manifest, content, f"path-{number}.zip"))
        manifest, content = copy.deepcopy(original), dict(original_content)
        manifest["files"][old_member]["role"] = "photo"
        self.assert_rejected_before_extract(self.write_fixture(manifest, content, "role.zip"))
        manifest, content = copy.deepcopy(original), dict(original_content)
        content["photos/99999999.bin"] = MAGIC
        self.assert_rejected_before_extract(self.write_fixture(manifest, content, "extra-member.zip"))

    def test_duplicate_pack_references_and_case_aliases_are_rejected(self):
        _, original, original_content = self.make_backup(1)
        manifest = copy.deepcopy(original)
        manifest["components"]["photo_packs"].append(copy.deepcopy(manifest["components"]["photo_packs"][0]))
        self.assert_rejected_before_extract(self.write_fixture(manifest, original_content, "duplicate-pack.zip"))
        manifest, content = copy.deepcopy(original), dict(original_content)
        member = manifest["components"]["photo_packs"][0]["member"]
        alias = member.upper()
        content[alias] = content[member]
        manifest["files"][alias] = copy.deepcopy(manifest["files"][member])
        self.assert_rejected_before_extract(self.write_fixture(manifest, content, "case-alias.zip"))

    def test_format2_cannot_mix_unpacked_photos_with_packs(self):
        _, manifest, content = self.make_backup(1)
        member = manifest["components"]["photo_packs"][0]["member"]
        identity, image = unpack_photos(content[member])[0]
        unpacked = "data/images/" + identity + ".jpg"
        digest = hashlib.sha256(image).hexdigest()
        manifest["components"]["images"] = [{"id": identity, "member": unpacked, "sha256": digest, "bytes": len(image)}]
        manifest["files"][unpacked] = {"role": "photo", "sha256": digest, "bytes": len(image)}
        content[unpacked] = image
        self.assert_rejected_before_extract(self.write_fixture(manifest, content))


class BackupRetentionIntegrationTests(unittest.TestCase):
    setUp = backup_fixture.BackupTests.setUp
    event = backup_fixture.BackupTests.event
    artifact = backup_fixture.BackupTests.artifact
    run_backup = backup_fixture.BackupTests.run_backup
    make_backup = BackupFormat2Tests.make_backup
    write_fixture = BackupFormat2Tests.write_fixture
    legacy_fixture = BackupFormat2Tests.legacy_fixture

    def test_second_backup_registers_private_receipt_without_revalidating_old_zip(self):
        self.event()
        first = self.run_backup()
        old = self.artifact(first)
        with patch.object(backups, "validate_backup", wraps=backups.validate_backup) as verify, \
                patch.object(backups, "_hash", wraps=backups._hash) as digest, \
                patch.object(backup_receipts, "perform_retention", wraps=backup_receipts.perform_retention) as retention:
            second = self.run_backup(1000)
        self.assertNotIn(old, [Path(call.args[0]) for call in verify.call_args_list])
        self.assertNotIn(old, [Path(call.args[0]) for call in digest.call_args_list])
        self.assertIn(self.artifact(second), [Path(call.args[0]) for call in digest.call_args_list])
        self.assertEqual(second["retention"], dict(registered=1, retained=2, deleted=0, invalid=0))
        self.assertEqual(retention.call_count, 1)
        self.assertEqual(retention.call_args.args[3], self.store.database.parent / ".backup-receipts")
        self.assertEqual(retention.call_args.args[4]["format"], 2)
        self.assertEqual(retention.call_args.args[5], second["sha256"])

    def test_third_backup_hashes_only_retiring_old_copy_and_keeps_two_verified_copies(self):
        self.event()
        first, second = self.run_backup(), self.run_backup(1000)
        first_path, second_path = self.artifact(first), self.artifact(second)
        backups.save_backup_schedule(self.store, enabled=False, run_time="03:00",
                                     folder=str(self.destination), keep_count=2)
        with patch.object(backups, "validate_backup", wraps=backups.validate_backup) as verify, \
                patch.object(backups, "_hash", wraps=backups._hash) as digest:
            third = self.run_backup(2000)
        old_hashes = [Path(call.args[0]) for call in digest.call_args_list if Path(call.args[0]) in {first_path, second_path}]
        self.assertEqual(old_hashes, [first_path])
        self.assertFalse(any(Path(call.args[0]) in {first_path, second_path} for call in verify.call_args_list))
        self.assertFalse(first_path.exists())
        self.assertTrue(second_path.exists())
        self.assertTrue(self.artifact(third).exists())
        self.assertEqual(third["retention"], dict(registered=1, retained=2, deleted=1, invalid=0))
        catalogues = list((self.store.database.parent / ".backup-receipts").glob("*.json"))
        self.assertEqual(len(catalogues), 1)
        retained = json.loads(catalogues[0].read_bytes())["records"]
        self.assertEqual({item["name"] for item in retained}, {second_path.name, self.artifact(third).name})

    def test_valid_unreceipted_legacy_backup_is_preserved_without_automatic_adoption(self):
        first, manifest, content = self.make_backup(1)
        legacy, content = self.legacy_fixture(manifest, content)
        legacy.update(backup_id="f" * 32, created_utc="2030-01-01T00:00:00+00:00",
                      backup_name="platelog-full-20300101T000000Z-" + "f" * 32 + ".zip")
        temporary = self.write_fixture(legacy, content, "legacy-unreceipted.zip")
        unknown = first.parent / legacy["backup_name"]
        temporary.rename(unknown)
        self.assertEqual(backups.validate_backup(unknown), legacy)
        backups.save_backup_schedule(self.store, enabled=False, run_time="03:00",
                                     folder=str(self.destination), keep_count=1)
        with patch.object(backups, "validate_backup", wraps=backups.validate_backup) as verify, \
                patch.object(backups, "_hash", wraps=backups._hash) as digest:
            second = self.run_backup(1000)
        self.assertNotIn(unknown, [Path(call.args[0]) for call in verify.call_args_list])
        self.assertNotIn(unknown, [Path(call.args[0]) for call in digest.call_args_list])
        self.assertTrue(unknown.exists())
        self.assertFalse(first.exists())
        self.assertEqual(second["retention"], dict(registered=1, retained=1, deleted=1, invalid=0))

    @staticmethod
    def damage_completed_copy(target):
        before = target.stat()
        raw = target.read_bytes()
        target.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        # Ensure observed identity drift even on a coarse filesystem clock.
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))

    def assert_previous_copy_is_preserved(self, first, result, damaged):
        self.assertEqual(result["result"], "error", result)
        self.assertEqual(result["last_success"], first["last_success"])
        self.assertTrue(self.artifact(first).exists())
        self.assertEqual(backups._hash(self.artifact(first)), first["sha256"])
        self.assertEqual(len(damaged), 1, "The completion fault must actually run")
        catalogues = list((self.store.database.parent / ".backup-receipts").glob("*.json"))
        self.assertEqual(len(catalogues), 1)
        records = json.loads(catalogues[0].read_bytes())["records"]
        self.assertEqual({item["name"] for item in records}, {first["backup_name"]})
        self.assertNotIn(damaged[0].name, {item["name"] for item in records})

    def test_completion_changed_during_status_save_is_not_advertised_or_counted(self):
        self.event()
        first = self.run_backup()
        backups.save_backup_schedule(self.store, enabled=False, run_time="03:00",
                                     folder=str(self.destination), keep_count=1)
        original_save = backups._save
        damaged = []

        def changed_after_hash(store, name, value):
            original_save(store, name, value)
            if (name == "backup_status" and value.get("result") == "verifying"
                    and value.get("message") == "Saving verified backup record and applying retention."
                    and not damaged):
                target = self.artifact(value)
                self.damage_completed_copy(target)
                damaged.append(target)

        with patch.object(backups, "_save", side_effect=changed_after_hash):
            result = backups.backup_now(self.store, self.profile, now_ms=NOW + 1000)
        self.assert_previous_copy_is_preserved(first, result, damaged)

    def test_completion_changed_at_retention_admission_keeps_previous_success(self):
        self.event()
        first = self.run_backup()
        backups.save_backup_schedule(self.store, enabled=False, run_time="03:00",
                                     folder=str(self.destination), keep_count=1)
        original_retention = backups._retention
        damaged = []

        def changed_before_admission(folder, source_id, keep_count, **options):
            target = folder / options["completed_manifest"]["backup_name"]
            self.damage_completed_copy(target)
            damaged.append(target)
            return original_retention(folder, source_id, keep_count, **options)

        with patch.object(backups, "_retention", side_effect=changed_before_admission):
            result = backups.backup_now(self.store, self.profile, now_ms=NOW + 1000)
        self.assert_previous_copy_is_preserved(first, result, damaged)


class NativeBackupFormatDispatchTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("powershell.exe"), "Native PowerShell bootstrap guard")
    def test_native_bootstrap_accepts_only_integer_format1_or_format2(self):
        source = Path(__file__).parents[1] / "deploy/windows-server/Restore-PlateLog.ps1"
        if not source.exists():
            source = Path(__file__).parents[2] / "Restore-PlateLog.ps1"
        lines = source.read_text(encoding="utf-8-sig").splitlines()
        guard = next(line.strip() for line in lines if "throw 'Unsupported full recovery backup.'" in line)
        values = "1", "2", "0", "3", '"1"', '"2"', "true", "false", "1.0", "2.0", "null"
        script = "function Test-Guard($manifest) { $backupFormat=$manifest.format; " + guard + "; return $true }; $results=@();"
        for value in values:
            raw = '{"kind":"platelog-full-recovery","format":' + value + ',"backup_id":"' + "a" * 32 + '"}'
            script += "try {$null=Test-Guard ('" + raw + "'|ConvertFrom-Json);$results+=$true}catch{$results+=$false};"
        script += "ConvertTo-Json -InputObject $results -Compress"
        completed = subprocess.run([shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", script],
                                   capture_output=True, timeout=20, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr.decode(errors="replace"))
        self.assertEqual(json.loads(completed.stdout.decode("utf-8-sig")), [True, True] + [False] * (len(values) - 2))
