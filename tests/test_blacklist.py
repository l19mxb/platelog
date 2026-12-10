"""Blacklist isolation, current OCR matching, stale edits and access control."""
import asyncio
import json
import re
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.cookies import SimpleCookie
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from platelog.axis import parse_event
from platelog.blacklist import ADMIN_URL, BlacklistChanged, validate_entry
from platelog.credentials import password_verifier
from platelog.diagnostics import build_support_bundle
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from test_tester import request

NOW = 1_800_000_000_000


def cookie_value(headers):
    cookie = SimpleCookie()
    cookie.load(headers[b'set-cookie'].decode())
    return '; '.join(f'{name}={item.value}' for name, item in cookie.items())


def capture(store, plate, counter=1, *, state='new', at=NOW, track=None):
    body = payload(at, counter, plate, state)
    body['carID'] = track or str(counter)
    return store.save('entry', parse_event('application/json', json.dumps(body).encode()))['passage_id']


class BlacklistStoreTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)

    def entry(self, plate='ABC123', reason='Contact the duty supervisor.'):
        identity = self.store.save_blacklist_entry(plate, reason, True)
        return next(row for row in self.store.blacklist_entries() if row['id'] == identity)

    def test_legacy_schema_migration_is_additive_and_reopens_without_data_loss(self):
        passage = capture(self.store, 'ABC123')
        self.store.set_setting('test_setting', 'retained', 'Synthetic setup')
        with closing(self.store.connect()) as db, db:
            db.execute('DROP TABLE blacklisted_plates')
        reopened = Store(self.data)
        self.assertEqual(reopened.blacklist_entries(), [])
        self.assertEqual(reopened.detail(passage)['plate'], 'ABC123')
        self.assertEqual(reopened.setting('test_setting'), 'retained')
        self.entry()
        self.assertEqual(len(Store(self.data).blacklist_entries()), 1)

    def test_normalisation_duplicates_and_csv_replacement_leave_blacklist_independent(self):
        entry = self.entry(' aBc 123 ')
        self.assertEqual((entry['plate'], entry['plate_key']), ('ABC123', 'abc123'))
        with self.assertRaisesRegex(ValueError, 'already on the blacklist'):
            self.entry('ABC123')
        for plates in ({'abc123': 'ABC123'}, {'other2': 'OTHER2'}):
            review = self.store.registration_import(plates, True)
            self.store.registration_import(plates, True, review['revision'])
            self.assertEqual(self.store.blacklist_entries(), [entry])
        self.assertEqual(Store(self.data).blacklist_entries(), [entry])

    def test_rename_duplicate_conflicts_and_stale_actions_cannot_overwrite_an_entry(self):
        entry = self.entry()
        other = self.entry('OTHER2')
        with self.assertRaisesRegex(ValueError, 'already on the blacklist'):
            self.store.save_blacklist_entry('OTHER2', 'Changed', True, entry_id=entry['id'], revision=entry['revision'])
        self.store.save_blacklist_entry('NEW456', 'Updated reason', True, entry_id=entry['id'], revision=entry['revision'])
        for action in ('enable', 'disable', 'remove'):
            with self.subTest(action=action), self.assertRaises(BlacklistChanged):
                self.store.change_blacklist_entry(entry['id'], entry['revision'], action)
        self.assertEqual({row['plate'] for row in self.store.blacklist_entries()}, {'NEW456', other['plate']})
        with self.assertRaises(BlacklistChanged):
            self.store.save_blacklist_entry('OLD123', '', True, entry_id=entry['id'], revision=entry['revision'])

    def test_latest_ocr_and_enabled_state_control_rows_and_details(self):
        passage = capture(self.store, 'WRONG1', track='one')
        capture(self.store, 'ABC-123', 2, state='update', track='one', at=NOW + 1)
        entry = self.entry()
        self.assertTrue(self.store.detail(passage)['blacklisted'])
        rows, _, _ = self.store.passage_page('WRONG', '', 1, 50)
        self.assertEqual((rows[0]['plate'], rows[0]['blacklisted']), ('ABC-123', True))
        self.store.change_blacklist_entry(entry['id'], entry['revision'], 'disable')
        self.assertFalse(self.store.detail(passage)['blacklisted'])
        self.assertEqual(self.store.detail(passage)['blacklist_reason'], '')
        current = self.store.blacklist_entries()[0]
        self.store.change_blacklist_entry(current['id'], current['revision'], 'enable')
        self.assertTrue(self.store.detail(passage)['blacklisted'])

    def test_concurrent_edits_have_one_winner_and_no_lost_update(self):
        entry = self.entry()
        def save(reason):
            try:
                self.store.save_blacklist_entry('ABC123', reason, True, entry_id=entry['id'], revision=entry['revision'])
                return True
            except BlacklistChanged:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(save, ('First operator instruction', 'Second operator instruction')))
        self.assertEqual(sorted(outcomes), [False, True])
        self.assertIn(self.store.blacklist_entries()[0]['reason'], {'First operator instruction', 'Second operator instruction'})

    def test_validation_and_bounded_list_fail_without_partial_writes(self):
        for plate in ('', 'A/B', 'A' * 33, "x'; DROP TABLE passages;--"):
            with self.subTest(plate=plate), self.assertRaises(ValueError):
                self.entry(plate)
        for reason in ('x' * 241, 'bad\x00instruction'):
            with self.assertRaises(ValueError):
                self.entry(reason=reason)
        with patch('platelog.store.BLACKLIST_LIMIT', 1):
            self.entry()
            with self.assertRaisesRegex(ValueError, 'limited'):
                self.entry('NEXT2')
        self.assertEqual(len(self.store.blacklist_entries()), 1)
        self.assertEqual(validate_entry('001 2', '  Keep leading zeros.  '), ('0012', '0012', 'Keep leading zeros.'))

    def test_retention_and_removal_preserve_other_data_and_write_audit(self):
        entry = self.entry()
        passage = capture(self.store, 'ABC123')
        with patch('platelog.alarms.pulse_axis') as pulse, patch('platelog.alarms.send_alarm_email') as email:
            self.assertEqual(self.store.apply_retention(NOW + 361 * 86_400_000), (0, 0))
            pulse.assert_not_called()
            email.assert_not_called()
        self.assertEqual(self.store.blacklist_entries(), [entry])
        self.assertIsNotNone(self.store.detail(passage))
        self.assertTrue(self.store.detail(passage)['blacklisted'])
        fresh = capture(self.store, 'ABC123', 2)
        self.store.change_blacklist_entry(entry['id'], entry['revision'], 'remove')
        self.assertIsNotNone(self.store.detail(fresh))
        self.assertFalse(self.store.detail(fresh)['blacklisted'])
        self.assertEqual(self.store.blacklist_entries(), [])
        with closing(self.store.connect()) as db:
            activities = [row[0] for row in db.execute('SELECT activity FROM admin_audit')]
            self.assertIn('Blacklisted vehicle ABC123 added', activities)
            self.assertIn('Blacklisted vehicle ABC123 removed', activities)
            self.assertEqual(db.execute('SELECT count(*) FROM alarm_rules').fetchone()[0], 0)

    def test_support_bundle_includes_count_but_excludes_plate_and_free_text_reason(self):
        self.entry('PRIVATE9', 'CONFIDENTIAL_OPERATOR_REASON')
        with ZipFile(BytesIO(build_support_bundle(self.data, 'all'))) as archive:
            body = b'\n'.join(archive.read(name) for name in archive.namelist())
        self.assertIn(b'blacklisted_plates', body)
        self.assertIn(b'blacklist.settings_changed', body)
        self.assertNotIn(b'PRIVATE9', body)
        self.assertNotIn(b'CONFIDENTIAL_OPERATOR_REASON', body)


class BlacklistAdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)
        self.password = 'Synthetic blacklist administrator password!'
        self.store.initialize_admin_password(password_verifier(self.password))
        self.app = make_preview(self.data, 'platelog.example.internal', persistent=True, allow_http_admin=False)
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': self.password})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)
        status, _, body = await request(self.app, 'GET', ADMIN_URL, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()

    async def post(self, **fields):
        return await request(self.app, 'POST', '/admin/blacklist', fields={'csrf': self.csrf, **fields}, cookie=self.cookie)

    async def test_anonymous_staff_and_invalid_csrf_cannot_manage_blacklist(self):
        fields = {'csrf': self.csrf, 'action': 'save', 'plate': 'ABC123', 'reason': 'Private admin reason', 'enabled': 'yes'}
        for action in ('save', 'enable', 'disable', 'remove'):
            status, _, _ = await request(self.app, 'POST', '/admin/blacklist', fields={**fields, 'action': action})
            self.assertEqual(status, 403)
        self.assertEqual((await self.post(**{**fields, 'csrf': 'wrong'}))[0], 403)
        self.store.set_register_access(True, password_verifier('Synthetic staff password for blacklist!'))
        status, headers, _ = await request(self.app, 'POST', '/login', fields={'password': 'Synthetic staff password for blacklist!'})
        self.assertEqual(status, 303)
        staff_cookie = cookie_value(headers)
        status, _, body = await request(self.app, 'GET', ADMIN_URL, cookie=staff_cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'Administrator password', body)
        self.assertNotIn(b'Blacklist updated', body)
        self.assertEqual((await request(self.app, 'POST', '/admin/blacklist', fields=fields, cookie=staff_cookie))[0], 403)
        self.assertEqual(self.store.blacklist_entries(), [])

    async def test_admin_add_edit_validation_and_stale_edit_keep_the_draft(self):
        status, _, _ = await self.post(action='save', plate=' aBc 123 ', reason='Contact duty supervisor.', enabled='yes')
        self.assertEqual(status, 303)
        entry = self.store.blacklist_entries()[0]
        status, _, body = await request(self.app, 'GET', ADMIN_URL + '&blacklist_entry=' + entry['id'], cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertNotIn(b'type="date"', body)
        self.assertNotIn(b'Expiry', body)
        self.assertIn(b'Reason / operator instructions', body)
        self.assertEqual((await self.post(action='save', plate='ABC123', reason='duplicate', enabled='yes'))[0], 400)
        reason = '<script>alert("unsafe")</script>\nContact security.'
        status, _, _ = await self.post(action='save', id=entry['id'], revision=entry['revision'], plate='ABC123', reason=reason, enabled='yes')
        self.assertEqual(status, 303)
        status, _, body = await self.post(action='save', id=entry['id'], revision=entry['revision'], plate='ABC123', reason='stale draft', enabled='yes')
        self.assertEqual(status, 409)
        self.assertIn(b'stale draft', body)
        self.assertEqual(self.store.blacklist_entries()[0]['reason'], reason)
        status, _, body = await request(self.app, 'GET', ADMIN_URL, cookie=self.cookie)
        self.assertNotIn(b'<script>alert', body)
        self.assertIn(b'&lt;script&gt;alert', body)

    async def test_live_rows_and_passage_details_show_reason_without_changing_site_status(self):
        passage = capture(self.store, 'ABC123')
        other = capture(self.store, 'OTHER2', 2)
        plates = {'abc123': 'ABC123'}
        review = self.store.registration_import(plates, True)
        self.store.registration_import(plates, True, review['revision'])
        await self.post(action='save', plate='ABC123', reason='Call the duty supervisor.', enabled='yes')
        status, _, body = await request(self.app, 'GET', '/register/results?registration=registered')
        self.assertEqual(status, 200)
        self.assertIn(b'data-registered="true" data-blacklisted="true"', body)
        self.assertIn(b'Site Registered</span>', body)
        self.assertIn(b'Blacklisted</span>', body)
        status, _, detail = await request(self.app, 'GET', '/passages/' + passage)
        self.assertEqual(status, 200)
        self.assertIn(b'Call the duty supervisor.', detail)
        self.assertIn(b'Blacklist reason and operator instructions', detail)
        self.assertNotIn(b'Blacklist reason and operator instructions', (await request(self.app, 'GET', '/passages/' + other))[2])
        entry = self.store.blacklist_entries()[0]
        await self.post(action='disable', id=entry['id'], revision=entry['revision'])
        self.assertNotIn(b'data-blacklisted="true"', (await request(self.app, 'GET', '/register/results'))[2])
        self.assertNotIn(b'Call the duty supervisor.', (await request(self.app, 'GET', '/passages/' + passage))[2])

    async def test_removal_requires_confirmation_and_current_revision(self):
        await self.post(action='save', plate='ABC123', reason='Contact security.', enabled='yes')
        entry = self.store.blacklist_entries()[0]
        fields = {'action': 'remove', 'id': entry['id'], 'revision': entry['revision']}
        self.assertEqual((await self.post(**fields))[0], 400)
        self.assertEqual(len(self.store.blacklist_entries()), 1)
        self.store.save_blacklist_entry('ABC123', 'New instructions', True, entry_id=entry['id'], revision=entry['revision'])
        self.assertEqual((await self.post(**fields, confirm='yes'))[0], 409)
        fields['revision'] = self.store.blacklist_entries()[0]['revision']
        self.assertEqual((await self.post(**fields, confirm='yes'))[0], 303)
        self.assertEqual(self.store.blacklist_entries(), [])

    async def test_reason_is_escaped_and_blank_reason_has_explicit_operator_message(self):
        passage = capture(self.store, 'ABC123')
        await self.post(action='save', plate='ABC123', reason='<img src=x onerror=alert(1)>', enabled='yes')
        _, _, body = await request(self.app, 'GET', '/passages/' + passage)
        self.assertNotIn(b'<img src=x onerror', body)
        self.assertIn(b'&lt;img src=x onerror', body)
        entry = self.store.blacklist_entries()[0]
        await self.post(action='save', id=entry['id'], revision=entry['revision'], plate='ABC123', reason='', enabled='yes')
        self.assertIn(b'No reason provided. Contact an administrator', (await request(self.app, 'GET', '/passages/' + passage))[2])

    async def test_only_admin_can_change_blacklist_audio_and_legacy_forms_preserve_it(self):
        fields = {'csrf':self.csrf,'sound_version':'2','registered':'yes','unregistered':'yes'}
        self.assertEqual((await request(self.app,'POST','/admin/audible-alerts',fields=fields))[0],403)
        self.assertEqual((await request(self.app,'POST','/admin/audible-alerts',fields={**fields,'csrf':'wrong'},cookie=self.cookie))[0],403)
        self.assertTrue(self.store.audible_settings()['blacklisted'])
        self.assertEqual((await request(self.app,'POST','/admin/audible-alerts',fields=fields,cookie=self.cookie))[0],303)
        self.assertFalse(self.store.audible_settings()['blacklisted'])
        self.assertEqual((await request(self.app,'POST','/admin/audible-alerts',fields={'csrf':self.csrf,'registered':'yes'},cookie=self.cookie))[0],303)
        self.assertFalse(self.store.audible_settings()['blacklisted'], 'Old cached forms must preserve the new setting')
        self.assertEqual((await request(self.app,'POST','/admin/audible-alerts',fields={**fields,'blacklisted':'yes'},cookie=self.cookie))[0],303)
        self.assertTrue(self.store.audible_settings()['blacklisted'])

    async def test_main_page_has_status_but_no_blacklist_mute_control(self):
        _,_,body=await request(self.app,'GET','/')
        self.assertIn(b'data-audio-channel="blacklisted"',body)
        self.assertIn(b'Admin only',body)
        self.assertNotIn(b'data-audio-toggle="blacklisted"',body)
        self.assertNotIn(b'name="blacklisted"',body)
        _,_,admin=await request(self.app,'GET','/admin?section=audible-alerts',cookie=self.cookie)
        self.assertIn(b'name="blacklisted" value="yes" checked',admin)
        self.assertIn(b'data-test-audio="blacklisted"',admin)
        await request(self.app,'GET','/register/audible-alerts?blacklisted=false&muted=true')
        self.assertTrue(self.store.audible_settings()['blacklisted'])
