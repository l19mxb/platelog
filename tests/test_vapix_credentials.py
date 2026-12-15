"""Direct VAPIX password custody, legacy references and portable recovery."""
import base64
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from platelog import vapix_credentials as credentials
from platelog.alarm_admin import rule_editor
from platelog.alarms import parse_rule, pulse_axis
from platelog.backups import BackupUnavailable, _secret_values
from platelog.credentials import password_verifier
from platelog.diagnostics import build_support_bundle
from platelog.preview import make_preview
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from test_blacklist import cookie_value
from test_tester import request

PASSWORD = 'Synthetic Axis password!'
COMMAND = 'https://axis.example.internal/axis-cgi/virtualinput/activate.cgi?schemaversion=1&port=2&duration=1'
FIELDS = {'mode': 'log', 'trigger': 'unregistered', 'command': COMMAND, 'username': 'operator'}
LEGACY = 'PLATELOG_AXIS_RELAY_PASSWORD_LEGACY'


@contextmanager
def storage_fixture():
    """Test transaction/custody behavior independently of the OS codec below."""
    def transform(data, reference, *, protect):
        binding = hashlib.sha256(reference.encode()).digest()
        if protect:
            return binding + data[::-1]
        if not data.startswith(binding):
            raise credentials.CredentialStorageError('Synthetic reference mismatch')
        return data[len(binding):][::-1]
    with patch.object(credentials, '_is_windows', return_value=True), patch.object(credentials, '_crypt', side_effect=transform):
        yield


class VapixCredentialTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)
        self.store.save_camera('entry', 'disabled', '', '')
        self.store.save_camera('exit', 'disabled', '', '')

    def rule(self):
        return dict(self.store.alarm_overview()[0][0])

    def test_windows_dpapi_roundtrip_and_reference_binding_or_unsupported_platform(self):
        reference = credentials.new_reference()
        if os.name != 'nt':
            with self.assertRaisesRegex(credentials.CredentialStorageError, 'Windows protected storage'):
                credentials.protect_vapix_password(reference, PASSWORD)
            return
        encrypted = credentials.protect_vapix_password(reference, PASSWORD)
        self.assertNotIn(PASSWORD, encrypted)
        self.assertEqual(credentials._unprotect(reference, encrypted), PASSWORD)
        self.assertNotEqual(encrypted, credentials.protect_vapix_password(reference, PASSWORD))
        with self.assertRaises(credentials.CredentialStorageError):
            credentials._unprotect(credentials.new_reference(), encrypted)

    def test_password_limits_do_not_trim_or_disclose_input(self):
        self.assertEqual(credentials.validate_vapix_password('  short  '), '  short  ')
        self.assertEqual(credentials.validate_vapix_password(''), '')
        for value in ('x' * 1025, 'é' * 513, 'private\0password', '\ud800', None):
            with self.subTest(kind=type(value).__name__), self.assertRaises(ValueError) as caught:
                credentials.validate_vapix_password(value)
            self.assertNotIn('private', str(caught.exception))

    def test_direct_password_is_ciphertext_only_and_blank_edit_preserves_it(self):
        with storage_fixture():
            self.store.save_alarm_rule('entry', parse_rule(FIELDS), password=PASSWORD)
            first = self.rule()
            self.assertTrue(credentials.managed_reference(first['secret_name']))
            encrypted = self.store.setting(credentials.setting_name(first['secret_name']))
            self.assertTrue(encrypted.startswith(credentials.CIPHERTEXT_PREFIX))
            self.assertNotIn(PASSWORD, encrypted)
            self.assertEqual(credentials.resolve_vapix_password(first['secret_name'], data_dir=self.data), PASSWORD)
            self.store.save_alarm_rule('entry', parse_rule({**FIELDS, 'trigger': 'registered'}), password='')
            self.assertEqual(self.rule()['secret_name'], first['secret_name'])
            self.assertEqual(self.store.setting(credentials.setting_name(first['secret_name'])), encrypted)
        with closing(self.store.connect()) as db:
            saved_text = json.dumps(db.execute('SELECT name,value FROM settings').fetchall(), default=list)
            audit = json.dumps(db.execute('SELECT activity FROM admin_audit').fetchall(), default=list)
        self.assertNotIn(PASSWORD, saved_text + audit + json.dumps(self.rule()))

    def test_rotation_is_unique_and_does_not_change_another_rules_credentials(self):
        with storage_fixture():
            self.store.save_alarm_rule('entry', parse_rule(FIELDS), password=PASSWORD)
            old = self.rule()['secret_name']
            self.store.save_alarm_rule('exit', parse_rule({**FIELDS, 'secret_name': old}))
            self.store.save_alarm_rule('entry', parse_rule(FIELDS), password='replacement')
            rules = {row['camera']: dict(row) for row in self.store.alarm_overview()[0]}
            self.assertNotEqual(rules['entry']['secret_name'], old)
            self.assertEqual(rules['exit']['secret_name'], old)
            self.assertEqual(credentials.resolve_vapix_password(old, data_dir=self.data), PASSWORD)
            self.assertEqual(credentials.resolve_vapix_password(rules['entry']['secret_name'], data_dir=self.data), 'replacement')

    def test_source_change_keeps_existing_password_and_legacy_blank_edit_keeps_environment_reference(self):
        with patch.dict(os.environ, {LEGACY: PASSWORD}), storage_fixture():
            self.store.save_alarm_rule('entry', parse_rule({**FIELDS, 'secret_name': LEGACY}))
            self.store.save_alarm_rule('exit', parse_rule({**FIELDS, 'mode': 'live'}), original_camera='entry', password='')
            self.assertEqual(self.rule()['camera'], 'exit')
            self.assertEqual(self.rule()['secret_name'], LEGACY)
            self.assertEqual(credentials.resolve_vapix_password(LEGACY), PASSWORD)
            with closing(self.store.connect()) as db:
                self.assertFalse(any(row['name'].startswith(credentials.SETTING_PREFIX) for row in db.execute('SELECT name FROM settings')))

    def test_failed_live_validation_rolls_back_encrypted_password_and_rule(self):
        with storage_fixture(), self.assertRaises(ValueError):
            self.store.save_alarm_rule('entry', parse_rule({**FIELDS, 'mode': 'live', 'username': ''}), password=PASSWORD)
        self.assertEqual(self.store.alarm_overview()[0], [])
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM settings WHERE name LIKE ?', (credentials.SETTING_PREFIX + '%',)).fetchone()[0], 0)

    def test_non_windows_has_no_managed_plaintext_fallback_and_no_partial_save(self):
        reference = credentials.new_reference()
        with patch.object(credentials, '_is_windows', return_value=False), patch.dict(os.environ, {reference: PASSWORD}):
            self.assertIsNone(credentials.resolve_vapix_password(reference, data_dir=self.data))
            with self.assertRaisesRegex(credentials.CredentialStorageError, 'Windows protected storage'):
                self.store.save_alarm_rule('entry', parse_rule(FIELDS), password=PASSWORD)
        self.assertEqual(self.store.alarm_overview()[0], [])

    def test_backup_uses_snapshot_reference_and_restore_fallback_is_portable(self):
        with storage_fixture():
            self.store.save_alarm_rule('entry', parse_rule({**FIELDS, 'mode': 'live'}), password=PASSWORD)
            reference = self.rule()['secret_name']
            with closing(self.store.connect()) as db:
                exported, refs = _secret_values(db)
            self.assertEqual(exported['values'], {reference: PASSWORD})
            self.assertEqual(refs, [{'name': reference, 'present': True, 'required': True}])
            with patch.object(credentials, '_crypt', side_effect=credentials.CredentialStorageError('Synthetic other machine')):
                self.assertIsNone(credentials.resolve_vapix_password(reference, data_dir=self.data))
                with closing(self.store.connect()) as db, self.assertRaises(BackupUnavailable):
                    _secret_values(db)
                with patch.dict(os.environ, exported['values']):
                    self.assertEqual(credentials.resolve_vapix_password(reference, data_dir=self.data), PASSWORD)
                    with closing(self.store.connect()) as db:
                        self.assertEqual(_secret_values(db)[0]['values'], exported['values'])

    def test_successful_local_decryption_wins_over_stale_environment(self):
        with storage_fixture():
            self.store.save_alarm_rule('entry', parse_rule(FIELDS), password=PASSWORD)
            reference = self.rule()['secret_name']
            with patch.dict(os.environ, {reference: 'stale value'}):
                self.assertEqual(credentials.resolve_vapix_password(reference, data_dir=self.data), PASSWORD)

    def test_backup_resolves_the_same_database_snapshot_during_rotation(self):
        with storage_fixture():
            self.store.save_alarm_rule('entry', parse_rule({**FIELDS, 'mode': 'live'}), password=PASSWORD)
            reference = self.rule()['secret_name']
            with closing(self.store.connect()) as snapshot:
                snapshot.execute('BEGIN')
                snapshot.execute('SELECT secret_name FROM alarm_rules').fetchall()
                self.store.save_alarm_rule('entry', parse_rule({**FIELDS, 'mode': 'live'}), password='new password')
                exported, _ = _secret_values(snapshot)
            self.assertEqual(exported['values'], {reference: PASSWORD})
            with closing(self.store.connect()) as current:
                current_values, _ = _secret_values(current)
            self.assertEqual(list(current_values['values'].values()), ['new password'])
            self.assertNotIn(reference, current_values['values'])

    def test_delivery_reads_managed_password_without_changing_environment(self):
        with storage_fixture():
            self.store.save_alarm_rule('entry', parse_rule(FIELDS), password=PASSWORD)
            reference = self.rule()['secret_name']
            response = MagicMock(status=200)
            response.read.return_value = (b'<VirtualInputResponse xmlns="http://www.axis.com/vapix/http_cgi/virtualinput1">'
                b'<Success><ActivateSuccess><StateChanged>true</StateChanged></ActivateSuccess></Success></VirtualInputResponse>')
            axis = MagicMock()
            axis.getresponse.return_value.__enter__.return_value = response
            with patch('platelog.alarms.http.client.HTTPSConnection', return_value=axis):
                result, _ = pulse_axis('axis.example.internal', 2, 1, 'operator', reference, data_dir=self.data)
            self.assertEqual(result, 'accepted')
            expected = base64.b64encode(('operator:' + PASSWORD).encode()).decode()
            self.assertEqual(axis.request.call_args.kwargs['headers']['Authorization'], 'Basic ' + expected)
            self.assertNotIn(reference, os.environ)

    def test_form_has_plain_labels_empty_password_and_no_credential_placeholders(self):
        html = rule_editor('synthetic', '<input name="camera" value="entry">',
                           {**FIELDS, 'password': PASSWORD, 'secret_name': LEGACY}, editing=True)
        self.assertIn('>Password', html)
        self.assertIn('type="password" name="password"', html)
        self.assertNotIn('Password variable', html)
        self.assertNotIn(LEGACY, html)
        self.assertNotIn(PASSWORD, html)
        for name in ('username', 'password'):
            tag = re.search(r'<input[^>]*name="' + name + '"[^>]*>', html).group()
            self.assertNotIn('placeholder=', tag)


class VapixCredentialAdminTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin_password = 'Synthetic administrator password!'
        cls.admin_verifier = password_verifier(cls.admin_password)
        cls.tester_verifier = password_verifier('t' * 43)

    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)
        self.store.initialize_admin_password(self.admin_verifier)
        (self.data / 'tester-credentials.json').write_text(json.dumps({
            'username': TESTER_CAMERA, 'password': 't' * 43, 'verifier': self.tester_verifier}))
        self.store.save_camera('entry', 'disabled', '', '')
        self.app = make_preview(self.data, 'platelog.example.internal', persistent=True, production=True)
        status, headers, _ = await request(self.app, 'POST', '/login',
            fields={'username': 'admin', 'password': self.admin_password})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)
        status, _, html = await request(self.app, 'GET', '/admin/alarms?camera=entry', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.csrf = re.search(rb'name="csrf" value="([^"]+)"', html).group(1).decode()

    async def test_admin_save_blank_edit_and_error_never_echo_plaintext(self):
        fields = {'csrf': self.csrf, 'camera': 'entry', **FIELDS, 'password': PASSWORD}
        for cookie, csrf in (('', self.csrf), (self.cookie, 'wrong')):
            self.assertEqual((await request(self.app, 'POST', '/admin/alarms', cookie=cookie,
                fields={**fields, 'csrf': csrf}))[0], 403)
        with storage_fixture():
            self.assertEqual((await request(self.app, 'POST', '/admin/alarms', cookie=self.cookie, fields=fields))[0], 303)
            first = dict(self.store.alarm_overview()[0][0])
            self.assertEqual((await request(self.app, 'POST', '/admin/alarms', cookie=self.cookie,
                fields={**fields, 'original_camera': 'entry', 'password': ''}))[0], 303)
            self.assertEqual(self.store.alarm_overview()[0][0]['secret_name'], first['secret_name'])
            status, _, html = await request(self.app, 'POST', '/admin/alarms', cookie=self.cookie,
                fields={**fields, 'command': 'invalid', 'password': 'SENSITIVE<&>INPUT'})
            self.assertEqual(status, 400)
            self.assertNotIn(b'SENSITIVE', html)
        status, _, html = await request(self.app, 'GET', '/admin/alarms?camera=entry', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertNotIn(PASSWORD.encode(), html)
        self.assertNotIn(first['secret_name'].encode(), html)

    async def test_oversized_password_is_rejected_and_diagnostics_excludes_secret_material(self):
        status, _, html = await request(self.app, 'POST', '/admin/alarms', cookie=self.cookie,
            fields={'csrf': self.csrf, 'camera': 'entry', **FIELDS, 'password': 'LEAKMARKER' * 150})
        self.assertEqual(status, 400)
        self.assertNotIn(b'LEAKMARKER', html)
        with storage_fixture():
            self.store.save_alarm_rule('entry', parse_rule(FIELDS), password=PASSWORD)
        from zipfile import ZipFile
        import io
        with ZipFile(io.BytesIO(build_support_bundle(self.data))) as bundle:
            data = b'\n'.join(bundle.read(name) for name in bundle.namelist())
        self.assertNotIn(PASSWORD.encode(), data)
        self.assertNotIn(credentials.CIPHERTEXT_PREFIX.encode(), data)
        self.assertNotIn(credentials.SETTING_PREFIX.encode(), data)


if __name__ == '__main__':
    unittest.main()
