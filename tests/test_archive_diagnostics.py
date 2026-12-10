import io
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from platelog.diagnostics import build_support_bundle, record_event
from platelog.store import Store


class ArchiveDiagnosticsTests(unittest.TestCase):
    def test_support_bundle_reports_archive_outcomes_without_private_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            store = Store(data)
            private = "PRIVATE-ARCHIVE-PATH-AND-REGISTRATION"
            store.set_setting("archive_schedule", json.dumps({"enabled": True, "live_days": 90,
                "run_time": "02:00", "folder": str(data / private)}), "Archive schedule changed")
            store.set_setting("archive_status", json.dumps({"result": "error", "passages": 23, "files": 2,
                "message": private, "path": private, "plate": private}), "Archive job failed")
            record_event(data, "archive.failed", "archive", outcome="error", passages=23)
            with ZipFile(io.BytesIO(build_support_bundle(data, "all"))) as archive:
                values = {name: archive.read(name) for name in archive.namelist()}
            self.assertNotIn(private.encode(), b"\n".join(values.values()))
            configuration = json.loads(values["configuration.json"])
            self.assertEqual(configuration["archives"], {"enabled": True, "live_days": 90, "run_time": "02:00",
                "custom_folder_configured": True, "automatic_archive_deletion": False})
            self.assertEqual(configuration["latest_archive_result"], "error")
            self.assertEqual(configuration["latest_archive_counts"], {"passages": 23, "files": 2})
            events = [json.loads(line) for line in values["events.jsonl"].splitlines()]
            self.assertTrue(any(row["event"] == "archive.failed" and row["component"] == "archive" for row in events))
