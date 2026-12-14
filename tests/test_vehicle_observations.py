"""Movement and photographed side use independent, stable packet observations."""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from platelog import archives
from platelog.axis import parse_event
from platelog.simulator import payload
from platelog.store import Store
from platelog.vehicle_observations import packet_view


NOW = 1_900_000_000_000
DAY = 86_400_000


class PacketViewTests(unittest.TestCase):
    def test_normalizes_only_supported_camera_view_values(self):
        for value, expected in (("front", "front"), (" FrOnT ", "front"), (" " * 100 + "front ", "front"),
                                ("REAR", "rear"), (" back ", "rear"),
                                ("side", "unknown"), ("", "unknown"),
                                (None, "unknown"), (1, "unknown"),
                                (["front"], "unknown"), ({"front": True}, "unknown")):
            with self.subTest(value=value):
                self.assertEqual(packet_view(json.dumps({"vehicle_info": {"ViEw": value}})), expected)

    def test_missing_malformed_and_oversized_metadata_never_infer_view(self):
        for metadata in (None, b"{}", "{", "[]", "null", "1", "{}",
                         '{"vehicle_info":null}', '{"vehicle_info":"front"}',
                         '{"carMoveDirection":"in"}', '{"vehicle_info":{"view":"' + "x" * 33 + '"}}'):
            with self.subTest(metadata_type=type(metadata).__name__):
                self.assertEqual(packet_view(metadata), "unknown")
        with patch("platelog.vehicle_observations.MAX_METADATA_LENGTH", 1):
            self.assertEqual(packet_view('{"vehicle_info":{"view":"front"}}'), "unknown")


class VehicleObservationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.counter = 0

    def capture(self, *, at=NOW, state="update", direction="in", view="front",
                track=None, counter=None, received=NOW):
        self.counter += 1
        body = payload(at, self.counter if counter is None else counter, "DEMO123", state, direction)
        body["carID"] = track or f"observation-{self.counter}"
        body["vehicle_info"] = {"view": view}
        body["test_packet"] = self.counter
        with patch("platelog.store.time.time_ns", return_value=received * 1_000_000):
            return self.store.save("entry", parse_event("application/json", json.dumps(body).encode()))["passage_id"]

    def test_new_event_direction_stays_unknown_independent_of_front_view(self):
        passage = self.capture(state="new", direction="in", view=" FrOnT ")
        row = self.store.detail(passage)
        self.assertEqual((row["direction"], row["vehicle_view"]), ("unknown", "front"))
        self.assertEqual(self.store.passages("", "", 10)[0]["vehicle_view"], "front")

    def test_latest_known_view_ignores_late_arrivals_and_unknown_updates(self):
        passage = self.capture(state="new", track="same")
        self.assertEqual(self.capture(at=NOW + 20, track="same", direction="in", view="rear"), passage)
        self.assertEqual(self.capture(at=NOW + 10, track="same", direction="out", view="front"), passage)
        self.assertEqual(self.capture(at=NOW + 30, track="same", direction="sideways", view=None), passage)
        row = self.store.passage_page("", "", 1, 50)[0][0]
        self.assertEqual((row["id"], row["direction"], row["vehicle_view"]), (passage, "in", "rear"))

    def test_counter_receipt_and_rowid_ties_survive_archiving(self):
        passage = self.capture(state="new", track="ties")
        for counter, received, direction, view in ((8, NOW + 10, "out", "rear"),
                                                   (7, NOW + 20, "in", "front"),
                                                   (8, NOW + 30, "in", "front"),
                                                   (8, NOW + 30, "out", "back")):
            self.assertEqual(self.capture(at=NOW + 1, track="ties", counter=counter,
                                          received=received, direction=direction, view=view), passage)
        live = self.store.detail(passage)
        self.assertEqual((live["direction"], live["vehicle_view"]), ("out", "rear"))
        self.assertEqual(archives.archive_now(self.store, now_ms=NOW + 101 * DAY)["passages"], 1)
        archived = self.store.detail(passage)
        self.assertEqual((archived["direction"], archived["vehicle_view"]), ("out", "rear"))
        self.assertTrue(archived["archived"])

    def test_unknown_view_is_explicit_and_not_derived_from_known_direction(self):
        passage = self.capture(direction="out", view="side")
        row = self.store.detail(passage)
        self.assertEqual((row["direction"], row["vehicle_view"]), ("out", "unknown"))

    def test_archived_catalogue_retains_view_for_search_export_and_detail(self):
        cold = self.capture(at=NOW - 100 * DAY, state="new", track="cold", view="front")
        self.capture(at=NOW - 100 * DAY + 1, track="cold", direction="out", view="back")
        unknown = self.capture(at=NOW - 100 * DAY, state="new", view="side")
        self.assertEqual(archives.archive_now(self.store, now_ms=NOW)["passages"], 2)
        hot = self.capture(direction="in", view="front")
        self.assertEqual([row["id"] for row in self.store.passages("", "", 10)], [hot])
        rows, total, _ = self.store.passage_page("", "", 1, 50, include_archives=True)
        observed = {row["id"]: (row["direction"], row["vehicle_view"]) for row in rows}
        self.assertEqual((total, observed), (3, {hot: ("in", "front"), cold: ("out", "rear"), unknown: ("unknown", "unknown")}))
        exported = self.store.export_passages("", "", 3, include_archives=True)
        self.assertEqual({row["id"]: row["vehicle_view"] for row in exported}, {hot: "front", cold: "rear", unknown: "unknown"})
        with closing(self.store.connect()) as db:
            metadata = db.execute("SELECT metadata FROM archive_packets WHERE passage_id=? ORDER BY capture_ms DESC", (cold,)).fetchone()[0]
            self.assertEqual(json.loads(metadata), {"vehicle_info": {"view": "back"}})
            path = Path(db.execute("SELECT path FROM archive_files LIMIT 1").fetchone()[0])
        path.rename(path.with_suffix(".unavailable"))
        self.assertEqual(self.store.passage_page("", "", 1, 50)[1], 1)
        with self.assertRaises(archives.ArchiveUnavailable):
            self.store.passage_page("", "", 1, 50, include_archives=True)


if __name__ == "__main__":
    unittest.main()
