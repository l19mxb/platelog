"""Authorised batch photo paths and ordered, bounded export preparation."""
import base64
import hashlib
import json
import stat
import tempfile
import threading
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from platelog.axis import MAX_PIXELS, parse_event
from platelog.export_media import (PhotoPreparationCancelled, export_thumbnail,
                                   prepare_photos)
from platelog.simulator import payload
from platelog.store import Store


def jpeg():
    stream = BytesIO()
    Image.new('RGB', (800, 400), '#356a8c').save(stream, format='JPEG')
    return stream.getvalue()


class BatchImagePathsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name); self.store = Store(self.root)
        body = payload(1_800_000_000_000, 1, 'DEMO01', 'new')
        body['ImageArray'] = [{'BinaryImage': base64.b64encode(jpeg()).decode()}]
        self.saved = self.store.save('entry', parse_event('application/json', json.dumps(body).encode()))
        with closing(self.store.connect()) as db:
            self.image_id = db.execute('SELECT id FROM images').fetchone()[0]
        self.path = self.store.images / (self.image_id + '.jpg')

    def test_known_ids_only_and_no_duplicate_connections(self):
        unknown = 'f' * 32
        (self.store.images / (unknown + '.jpg')).write_bytes(jpeg())
        with patch.object(self.store, 'connect', wraps=self.store.connect) as connections:
            paths = self.store.image_paths([self.image_id, self.image_id, unknown, '../outside', None, 3])
        self.assertEqual(paths, {self.image_id: self.path})
        self.assertEqual(connections.call_count, 1)

    def test_deleted_metadata_or_original_never_becomes_an_export_path(self):
        self.path.unlink()
        self.assertEqual(self.store.image_paths([self.image_id]), {})
        self.path.write_bytes(jpeg())
        with closing(self.store.connect()) as db, db:
            db.execute('DELETE FROM images WHERE id=?', (self.image_id,))
        self.assertEqual(self.store.image_paths([self.image_id]), {})

    def test_link_reparse_and_nonregular_photos_are_rejected(self):
        for mode, attributes in ((stat.S_IFLNK, 0), (stat.S_IFREG, 0x400), (stat.S_IFDIR, 0)):
            with self.subTest(mode=mode, attributes=attributes):
                info = SimpleNamespace(st_mode=mode, st_file_attributes=attributes)
                with patch.object(Path, 'lstat', return_value=info):
                    self.assertEqual(self.store.image_paths([self.image_id]), {})

    def test_multiple_query_chunks_share_one_connection(self):
        original = self.store.connect; statements = []
        def connected():
            db = original(); db.set_trace_callback(statements.append); return db
        ids = [format(index, '032x') for index in range(1001)] + [self.image_id]
        with patch.object(self.store, 'connect', side_effect=connected) as connections:
            self.assertEqual(self.store.image_paths(ids), {self.image_id: self.path})
        self.assertEqual(connections.call_count, 1)
        self.assertEqual(sum(s.startswith('SELECT id FROM images') for s in statements), 2)

    def test_lookup_size_is_bounded_and_invalid_ids_do_not_open_database(self):
        with patch.object(self.store, 'connect', wraps=self.store.connect) as connections:
            self.assertEqual(self.store.image_paths(['../escape', 'A' * 32, '', None]), {})
            with self.assertRaises(ValueError):
                self.store.image_paths(format(index, '032x') for index in range(10_001))
        self.assertEqual(connections.call_count, 0)


class PhotoPreparationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name); self.path = self.root / 'source.jpg'
        self.path.write_bytes(jpeg())

    def test_thumbnail_and_repeated_missing_corrupt_rows_preserve_order(self):
        corrupt = self.root / 'corrupt.jpg'; corrupt.write_bytes(b'not a JPEG')
        source_hash = hashlib.sha256(self.path.read_bytes()).hexdigest()
        ids = ['good', None, 'unknown', 'corrupt', 'good', 'deleted']
        paths = {'good': self.path, 'corrupt': corrupt, 'deleted': self.root / 'deleted.jpg'}
        values = list(prepare_photos(ids, paths))
        self.assertEqual([key for key, photo in values], ids)
        self.assertEqual([photo is not None for key, photo in values], [True, False, False, False, True, False])
        for key, photo in (values[0], values[4]):
            data, width, height = photo
            self.assertEqual((width, height), (144, 72))
            with Image.open(BytesIO(data)) as image:
                self.assertEqual(image.format, 'JPEG'); image.verify()
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), source_hash)

    def test_retention_removal_after_batch_lookup_is_a_missing_photo(self):
        paths = {'known': self.path}; self.path.unlink()
        self.assertEqual(list(prepare_photos(['known'], paths)), [('known', None)])

    def test_concurrency_queue_and_delivery_are_bounded_and_ordered(self):
        first = threading.Event(); second = threading.Event(); prefilled = threading.Event(); lock = threading.Lock()
        pulled = []; active = 0; peak = 0; first_result = []; errors = []
        def source():
            for index in range(20):
                pulled.append(str(index))
                if len(pulled) == 4: prefilled.set()
                yield str(index)
        def make(path):
            nonlocal active, peak
            number = int(path.stem)
            with lock: active += 1; peak = max(peak, active)
            try:
                if number == 0:
                    if not first.wait(5): raise RuntimeError('Test gate timed out')
                if number == 1: second.set()
                return bytes([number]), 1, 1
            finally:
                with lock: active -= 1
        def consume_one(iterator):
            try: first_result.append(next(iterator))
            except Exception as error: errors.append(error)
        with patch('platelog.export_media.export_thumbnail', side_effect=make):
            iterator = prepare_photos(source(), {str(i): Path(str(i)+'.jpg') for i in range(20)})
            thread = threading.Thread(target=consume_one, args=(iterator,)); thread.start()
            try:
                self.assertTrue(prefilled.wait(5)); self.assertTrue(second.wait(5)); self.assertEqual(len(pulled), 4)
                self.assertEqual(first_result, []); self.assertLessEqual(peak, 2)
            finally: first.set(); thread.join(5)
            self.assertFalse(thread.is_alive()); self.assertFalse(errors)
            rest = list(iterator)
        self.assertEqual([key for key, _ in first_result + rest], [str(i) for i in range(20)])
        self.assertLessEqual(peak, 2)

    def test_cancel_before_preparation_produces_no_partial_success(self):
        event = threading.Event(); event.set()
        with patch('platelog.export_media.export_thumbnail') as make:
            with self.assertRaises(PhotoPreparationCancelled):
                list(prepare_photos(['known'], {'known': self.path}, cancel_event=event))
        make.assert_not_called()

    def test_cancel_in_flight_stops_queued_work_and_closes_workers(self):
        gate = threading.Event(); ready = threading.Event(); cancel = threading.Event(); errors = []; calls = []
        def make(path):
            calls.append(path.stem)
            if path.stem == '0':
                ready.set()
                if not gate.wait(5): raise RuntimeError('Test gate timed out')
            return b'jpeg', 1, 1
        def consume():
            try: list(prepare_photos([str(i) for i in range(30)], {str(i): Path(str(i)+'.jpg') for i in range(30)}, cancel_event=cancel))
            except Exception as error: errors.append(error)
        with patch('platelog.export_media.export_thumbnail', side_effect=make):
            thread = threading.Thread(target=consume); thread.start()
            try:
                self.assertTrue(ready.wait(5)); cancel.set()
            finally: gate.set(); thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1); self.assertIsInstance(errors[0], PhotoPreparationCancelled)
        self.assertLessEqual(len(calls), 4)

    def test_early_consumer_close_limits_input_and_does_not_start_the_rest(self):
        pulled = []
        def source():
            for index in range(100): pulled.append(index); yield str(index)
        with patch('platelog.export_media.export_thumbnail', return_value=(b'jpeg', 1, 1)) as make:
            iterator = prepare_photos(source(), {str(i): self.path for i in range(100)})
            next(iterator); iterator.close()
        self.assertEqual(len(pulled), 4); self.assertLessEqual(make.call_count, 4)

    def test_worker_and_buffer_limits_cannot_be_widened_by_caller(self):
        for kwargs in ({'workers': 0}, {'workers': 3}, {'workers': True}, {'buffer_size': 1}, {'buffer_size': 5}, {'buffer_size': True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                list(prepare_photos([], {}, **kwargs))

    def test_oversized_legacy_image_is_rejected_before_decoding(self):
        source = SimpleNamespace(width=MAX_PIXELS+1, height=1)
        with patch('platelog.export_media.Image.open') as opened:
            opened.return_value.__enter__.return_value = source
            with self.assertRaises(Image.DecompressionBombError): export_thumbnail(self.path)


if __name__ == '__main__':
    unittest.main()
