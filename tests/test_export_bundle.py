"""Selection-complete, ordered and bounded photo workbook delivery."""
import json
import unittest
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile

from platelog.export_bundle import ExportLimitError, XLSX_MEDIA_TYPE, ZIP_MEDIA_TYPE, build_export


def rows(count, *, photos=True):
    return [{"passage": index, "photo_id": str(index) if photos else None,
             "plate": "PRIVATE-DEMO", "name": "PRIVATE-NAME"} for index in range(count)]


def prepared(selected, *, data=b'jpeg'):
    for row in selected:
        yield row['photo_id'], (data, 144, 96) if row['photo_id'] is not None else None


class WorkbookBundleTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def render(self, selected, images, index, count, total):
        value = {"rows": [row['passage'] for row in selected], "images": len([p for p in images.values() if p]),
                 "part": index, "parts": count, "total": total, "filters": "original snapshot"}
        self.calls.append(value)
        return json.dumps(value).encode()

    def test_no_photos_10000_rows_is_one_file_without_preparation(self):
        selected = rows(10_000)
        def forbidden():
            raise AssertionError('No-photo export should not prepare images')
            yield
        result = build_export(selected, self.render, prepared_photos=forbidden())
        self.assertEqual((result.parts, result.filename, result.media_type), (1, 'platelog-report.xlsx', XLSX_MEDIA_TYPE))
        self.assertEqual(json.loads(result.data)['rows'], list(range(10_000)))
        self.assertEqual(result.workbooks[0].photos, 0)

    def test_over_10000_rejected_before_preparation_or_render(self):
        with self.assertRaises(ExportLimitError):
            build_export(rows(10_001), self.render, include_photos=True, prepared_photos=())
        self.assertEqual(self.calls, [])

    def test_exact_5000_photos_is_one_workbook(self):
        selected = rows(5000)
        result = build_export(selected, self.render, include_photos=True, prepared_photos=prepared(selected))
        self.assertEqual((result.parts, result.workbooks[0].passages, result.workbooks[0].photos), (1, 5000, 5000))
        self.assertEqual(self.calls[0]['parts'], 1)

    def test_5001_photos_split_and_zip_manifest_has_only_counts(self):
        selected = rows(5001)
        result = build_export(selected, self.render, include_photos=True, prepared_photos=prepared(selected))
        self.assertEqual((result.parts, result.media_type, result.filename), (2, ZIP_MEDIA_TYPE, 'platelog-report.zip'))
        with ZipFile(BytesIO(result.data)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertTrue(all(info.compress_type == ZIP_STORED for info in archive.infolist()))
            manifest_bytes = archive.read('export-summary.json')
            self.assertNotIn(b'PRIVATE', manifest_bytes)
            manifest = json.loads(manifest_bytes)
            self.assertEqual([p['passages'] for p in manifest['workbooks']], [5000, 1])
            self.assertEqual(manifest['total_passages'], 5001)
            actual = [row for part in manifest['workbooks'] for row in json.loads(archive.read(part['file']))['rows']]
            self.assertEqual(actual, list(range(5001)))

    def test_10000_photos_two_complete_workbooks_with_consistent_context(self):
        selected = rows(10_000)
        result = build_export(selected, self.render, include_photos=True, prepared_photos=prepared(selected))
        self.assertEqual(result.parts, 2)
        self.assertEqual([p.photos for p in result.workbooks], [5000, 5000])
        self.assertEqual([(v['part'], v['parts'], v['total'], v['filters']) for v in self.calls],
                         [(1, 2, 10_000, 'original snapshot'), (2, 2, 10_000, 'original snapshot')])

    def test_actual_image_byte_budget_splits_without_losing_unpictured_rows(self):
        selected = rows(7)
        for index in (2, 5):
            selected[index]['photo_id'] = None
        result = build_export(selected, self.render, include_photos=True, prepared_photos=prepared(selected), photo_budget=8)
        self.assertEqual([p.passages for p in result.workbooks], [3, 3, 1])
        self.assertEqual([p.photos for p in result.workbooks], [2, 2, 1])
        self.assertEqual([row for value in self.calls for row in value['rows']], list(range(7)))

    def test_unavailable_photos_do_not_consume_embedded_photo_limit(self):
        selected = rows(10_000)
        result = build_export(selected, self.render, include_photos=True,
                              prepared_photos=((row['photo_id'], None) for row in selected))
        self.assertEqual((result.parts, result.workbooks[0].photos), (1, 0))

    def test_prepared_length_and_identity_must_match_before_any_render(self):
        selected = rows(2)
        for values in ([], [('0', (b'a', 1, 1))],
                       [('wrong', None), ('1', None)], [('0', None), ('1', None), ('2', None)]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                build_export(selected, self.render, include_photos=True, prepared_photos=values)
        self.assertEqual(self.calls, [])

    def test_photo_and_aggregate_guards_fail_without_rendering(self):
        selected = rows(4)
        for options in ({'photo_budget': 3}, {'max_photo_bytes': 12}):
            with self.subTest(options=options), self.assertRaises(ExportLimitError):
                build_export(selected, self.render, include_photos=True, prepared_photos=prepared(selected), **options)
        self.assertEqual(self.calls, [])

    def test_repeated_photo_ids_count_every_embedded_occurrence(self):
        selected = rows(2)
        selected[1]['photo_id'] = selected[0]['photo_id']
        result = build_export(selected, self.render, include_photos=True,
                              prepared_photos=prepared(selected), photo_limit=1)
        self.assertEqual([part.photos for part in result.workbooks], [1, 1])
        self.assertEqual([part.thumbnail_bytes for part in result.workbooks], [4, 4])
        with self.assertRaises(ExportLimitError):
            build_export(selected, self.render, include_photos=True,
                         prepared_photos=prepared(selected), max_photo_bytes=7)

    def test_invalid_thumbnail_and_inconsistent_duplicate_ids_are_rejected(self):
        selected = rows(2)
        for photo in ((b'', 1, 1), (b'a', 145, 1), (b'a', 1, 97), (b'a', True, 1)):
            with self.subTest(photo=photo), self.assertRaises(ValueError):
                build_export(selected, self.render, include_photos=True, prepared_photos=[('0', photo), ('1', None)])
        selected[1]['photo_id'] = '0'
        with self.assertRaises(ValueError):
            build_export(selected, self.render, include_photos=True,
                         prepared_photos=[('0', (b'a', 1, 1)), ('0', (b'b', 1, 1))])
        self.assertEqual(self.calls, [])

    def test_cancelled_preparation_closes_generator_and_never_renders(self):
        selected = rows(4);closed = [];checks = []
        def images():
            try:
                yield from prepared(selected)
            finally:
                closed.append(True)
        def cancel():
            checks.append(True)
            if len(checks) == 4:
                raise RuntimeError('cancelled')
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            build_export(selected, self.render, include_photos=True, prepared_photos=images(), check_cancelled=cancel)
        self.assertEqual((closed, self.calls), ([True], []))

    def test_render_failure_or_output_limit_never_returns_a_partial_download(self):
        selected = rows(2)
        def fail_later(part_rows, images, index, count, total):
            if index == 2:
                raise OSError('workbook failed')
            return b'first'
        with self.assertRaisesRegex(OSError, 'workbook failed'):
            build_export(selected, fail_later, include_photos=True, prepared_photos=prepared(selected), photo_limit=1)
        with self.assertRaises(ExportLimitError):
            build_export(selected, self.render, max_output_bytes=1)

    def test_empty_selection_is_a_single_valid_renderer_call(self):
        result = build_export([], self.render, include_photos=True, prepared_photos=[])
        self.assertEqual((result.parts, result.workbooks[0].passages, result.workbooks[0].photos), (1, 0, 0))
        self.assertEqual(json.loads(result.data)['rows'], [])
