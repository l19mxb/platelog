"""Post credentials identify operator accounts without rewriting existing data."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from platelog import post_accounts as accounts
from platelog.credentials import password_verifier
from platelog.store import Store

PASSWORD = 'Synthetic Main Gate passphrase!'
REPLACEMENT = 'Synthetic replacement passphrase!'


class PostAccountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.verifier = password_verifier(PASSWORD)
        cls.replacement_verifier = password_verifier(REPLACEMENT)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        with closing(self.store.connect()) as db, db:
            accounts.initialize_schema(db)

    def create(self, username='Main Gate'):
        with patch('platelog.post_accounts.password_verifier', return_value=self.verifier):
            return accounts.create_account(self.store, username, PASSWORD)

    def snapshot(self):
        with closing(self.store.connect()) as db:
            names = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT IN ('post_accounts','account_activity') ORDER BY name")]
            return {name: [tuple(row) for row in db.execute('SELECT rowid,* FROM "' + name.replace('"', '""') + '" ORDER BY rowid')] for name in names}

    def test_schema_upgrade_preserves_existing_rows_and_settings_without_seeding(self):
        self.store.set_setting('synthetic-preservation', 'retain this value', 'Synthetic configuration')
        self.store.save_camera('entry', 'none', '', '')
        before = self.snapshot()
        with closing(self.store.connect()) as db, db:
            db.execute('DROP TABLE account_activity')
            db.execute('DROP TABLE post_accounts')
            accounts.initialize_schema(db)
            accounts.initialize_schema(db)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(accounts.list_accounts(self.store), [])
        self.assertEqual(accounts.account_count(self.store), 0)
        self.assertEqual(accounts.activity_page(self.store), ([], 0, 1))

    def test_schema_initialization_does_not_commit_its_callers_transaction(self):
        with closing(self.store.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("INSERT INTO settings VALUES ('uncommitted-synthetic','not committed')")
            accounts.initialize_schema(db)
            db.rollback()
        self.assertIsNone(self.store.setting('uncommitted-synthetic'))

    def test_unicode_case_and_spaces_have_one_account_identity(self):
        saved = self.create('  Main   Gate  ')
        self.assertEqual(saved['username'], 'Main Gate')
        self.assertEqual(accounts.normalize_username('ＭＡＩＮ\u00a0GATE'), ('main gate', 'MAIN GATE'))
        for duplicate in ('main gate', 'MAIN GATE', 'Ｍａｉｎ Gate'):
            with self.subTest(duplicate=duplicate), self.assertRaisesRegex(ValueError, 'already exists'):
                self.create(duplicate)
        self.assertEqual(accounts.account_count(self.store), 1)

    def test_invalid_and_reserved_names_are_rejected_without_creating_accounts(self):
        for invalid in ('', ' ', 'admin', 'Administrator', ' STAFF ', 'ＡＤＭＩＮ', 'x' * 65,
                        'Main\nGate', 'Main\tGate', 'Main\x00Gate', 'Main/ Gate', '../', '---', 'x\u200by'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                accounts.create_account(self.store, invalid, PASSWORD)
        self.assertEqual(accounts.account_count(self.store), 0)
        self.assertEqual(accounts.normalize_username('Operations_2.East-Post'), ('operations_2.east-post', 'Operations_2.East-Post'))

    def test_real_password_is_hashed_public_rows_never_include_credentials(self):
        saved = accounts.create_account(self.store, 'Reception', PASSWORD)
        self.assertEqual(saved['role'], 'operator')
        self.assertTrue(saved['enabled'])
        self.assertEqual(set(saved), {'id', 'username', 'enabled', 'revision', 'created_ms', 'role'})
        with closing(self.store.connect()) as db:
            stored = db.execute('SELECT verifier FROM post_accounts WHERE id=?', (saved['id'],)).fetchone()[0]
        self.assertNotIn(PASSWORD, stored)
        self.assertIn(':', stored)
        self.assertEqual(accounts.authenticate(self.store, ' reception ', PASSWORD), saved)
        self.assertIsNone(accounts.authenticate(self.store, 'Reception', 'Wrong synthetic password!'))
        self.assertNotIn(stored, json.dumps(accounts.list_accounts(self.store)))

    def test_password_policy_failure_does_not_change_data_or_audit(self):
        for password in ('short', 'x' * 1025):
            with self.subTest(password_length=len(password)), self.assertRaises(ValueError):
                accounts.create_account(self.store, 'Main Gate', password)
        saved = self.create()
        with closing(self.store.connect()) as db:
            before = [tuple(row) for row in db.execute('SELECT * FROM admin_audit ORDER BY id')]
        with self.assertRaises(ValueError):
            accounts.reset_password(self.store, saved['id'], saved['revision'], 'short')
        self.assertEqual(accounts.session_account(self.store, saved['id'], saved['revision']), saved)
        with closing(self.store.connect()) as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM admin_audit ORDER BY id')], before)

    def test_disabled_accounts_count_as_named_accounts_and_stale_forms_cannot_reenable_them(self):
        saved = self.create()
        disabled = accounts.set_enabled(self.store, saved['id'], saved['revision'], False)
        self.assertEqual((accounts.account_count(self.store), accounts.enabled_count(self.store)), (1, 0))
        self.assertEqual(disabled['id'], saved['id'])
        self.assertNotEqual(disabled['revision'], saved['revision'])
        self.assertIsNone(accounts.session_account(self.store, saved['id'], saved['revision']))
        self.assertIsNone(accounts.session_account(self.store, disabled['id'], disabled['revision']))
        with self.assertRaises(accounts.AccountChanged):
            accounts.set_enabled(self.store, saved['id'], saved['revision'], True)
        enabled = accounts.set_enabled(self.store, disabled['id'], disabled['revision'], True)
        self.assertTrue(enabled['enabled'])
        self.assertEqual(accounts.set_enabled(self.store, enabled['id'], enabled['revision'], True), enabled)
        self.assertEqual(accounts.enabled_count(self.store), 1)

    def test_account_can_be_created_disabled_atomically_without_a_usable_session(self):
        with patch('platelog.post_accounts.password_verifier', return_value=self.verifier):
            saved = accounts.create_account(self.store, 'Unstaffed Post', PASSWORD, enabled=False)
        self.assertFalse(saved['enabled'])
        self.assertEqual((accounts.account_count(self.store), accounts.enabled_count(self.store)), (1, 0))
        self.assertIsNone(accounts.authenticate(self.store, 'Unstaffed Post', PASSWORD))
        self.assertIsNone(accounts.session_account(self.store, saved['id'], saved['revision']))
        with self.assertRaises(ValueError):
            accounts.create_account(self.store, 'Invalid Status', PASSWORD, enabled=0)
        self.assertEqual(accounts.account_count(self.store), 1)

    def test_unknown_disabled_and_invalid_credentials_use_one_dummy_check_and_never_authenticate(self):
        saved = self.create()
        accounts.set_enabled(self.store, saved['id'], saved['revision'], False)
        for username, password in (('Unknown Post', PASSWORD), ('Main Gate', PASSWORD), ('ADMIN', PASSWORD), ('Main Gate', ''), ('Main Gate', 'x' * 1025)):
            with self.subTest(username=username, length=len(password)), patch('platelog.post_accounts.password_matches', return_value=True) as verify:
                self.assertIsNone(accounts.authenticate(self.store, username, password))
                self.assertEqual(verify.call_count, 1)
                self.assertLessEqual(len(verify.call_args.args[0].encode()), 1024)

    def test_reset_and_revoke_keep_identity_and_invalidate_prior_sessions(self):
        saved = self.create()
        with patch('platelog.post_accounts.password_verifier', return_value=self.replacement_verifier):
            reset = accounts.reset_password(self.store, saved['id'], saved['revision'], REPLACEMENT)
        self.assertEqual(reset['id'], saved['id'])
        self.assertIsNone(accounts.session_account(self.store, saved['id'], saved['revision']))
        self.assertIsNone(accounts.authenticate(self.store, 'Main Gate', PASSWORD))
        self.assertEqual(accounts.authenticate(self.store, 'Main Gate', REPLACEMENT), reset)
        revoked = accounts.revoke_sessions(self.store, reset['id'], reset['revision'])
        self.assertEqual(revoked['id'], saved['id'])
        self.assertIsNone(accounts.session_account(self.store, reset['id'], reset['revision']))
        with self.assertRaises(accounts.AccountChanged):
            accounts.revoke_sessions(self.store, reset['id'], reset['revision'])

    def test_authentication_rechecks_account_after_concurrent_disable_reset_or_revoke(self):
        for action in ('disable', 'reset', 'revoke'):
            saved = self.create('Post ' + action)

            def change_during_verification(password, verifier):
                if action == 'disable':
                    accounts.set_enabled(self.store, saved['id'], saved['revision'], False)
                elif action == 'reset':
                    with patch('platelog.post_accounts.password_verifier', return_value=self.replacement_verifier):
                        accounts.reset_password(self.store, saved['id'], saved['revision'], REPLACEMENT)
                else:
                    accounts.revoke_sessions(self.store, saved['id'], saved['revision'])
                return True

            with self.subTest(action=action), patch('platelog.post_accounts.password_matches', side_effect=change_during_verification):
                self.assertIsNone(accounts.authenticate(self.store, saved['username'], PASSWORD))

    def test_admin_changes_log_only_validated_post_names_and_never_verifiers_or_passwords(self):
        saved = self.create()
        disabled = accounts.set_enabled(self.store, saved['id'], saved['revision'], False)
        accounts.revoke_sessions(self.store, disabled['id'], disabled['revision'])
        with closing(self.store.connect()) as db:
            rows = [row[0] for row in db.execute('SELECT activity FROM admin_audit ORDER BY id')]
        audit = '\n'.join(rows)
        self.assertIn('Main Gate created (Operator)', audit)
        self.assertIn('Main Gate disabled; sessions revoked', audit)
        self.assertNotIn(PASSWORD, audit)
        self.assertNotIn(self.verifier, audit)

    def test_activity_contains_only_fixed_metadata_and_preserves_account_snapshot(self):
        saved = self.create()
        accounts.record_activity(self.store, {**saved, 'password': PASSWORD, 'verifier': self.verifier,
                                           'token': 'secret session token', 'raw_search': 'private plate'}, 'search', 'success', '2001:0db8::1')
        accounts.record_activity(self.store, None, 'sign_in', 'failed', '192.0.2.9')
        accounts.set_enabled(self.store, saved['id'], saved['revision'], False)
        rows, total, page = accounts.activity_page(self.store)
        self.assertEqual((total, page), (2, 1))
        self.assertEqual(rows[0]['account_id'], '')
        self.assertEqual(rows[0]['account_name'], '')
        self.assertEqual(rows[1]['account_id'], saved['id'])
        self.assertEqual(rows[1]['account_name'], 'Main Gate')
        self.assertEqual(rows[1]['client_ip'], '2001:db8::1')
        rendered = json.dumps(rows)
        for secret in (PASSWORD, self.verifier, 'secret session token', 'private plate'):
            self.assertNotIn(secret, rendered)
        self.assertEqual(set(rows[0]), {'id', 'at_ms', 'account_id', 'account_name', 'action', 'outcome', 'client_ip'})

    def test_activity_bounds_and_ip_validation_do_not_preserve_untrusted_text(self):
        with patch('platelog.post_accounts.ACTIVITY_LIMIT', 3):
            for address in ('192.0.2.1', 'hostname', '127.0.0.1\nAuthorization: secret', 'x' * 100,
                            'fe80::1%SecretSessionToken', '192.0.2.5'):
                accounts.record_activity(self.store, None, 'sign_in', 'failed', address)
        first, total, page = accounts.activity_page(self.store, size=2)
        last, _, final = accounts.activity_page(self.store, page=99, size=2)
        self.assertEqual((total, page, len(first), final, len(last)), (3, 1, 2, 2, 1))
        self.assertEqual([row['client_ip'] for row in first + last], ['192.0.2.5', '', ''])
        with self.assertRaises(ValueError):
            accounts.record_activity(self.store, None, 'private unbounded data', 'success')
        with self.assertRaises(ValueError):
            accounts.record_activity(self.store, None, 'export', 'unknown result')
        with self.assertRaises(ValueError):
            accounts.activity_page(self.store, size=101)


if __name__ == '__main__':
    unittest.main()
