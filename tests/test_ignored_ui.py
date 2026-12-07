"""Ignored-vehicle input safety, revision fields and Admin guidance."""
import unittest
from html.parser import HTMLParser

from platelog.ignored import ADMIN_URL, IgnoredChanged, MAX_ENTRIES, admin_panel, validate_entry


class Inputs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.values = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.values.append((tag, dict(attrs)))


class IgnoredUITests(unittest.TestCase):
    def test_normalisation_preserves_leading_zeroes_and_bounds_registration_and_reason(self):
        self.assertEqual(validate_entry(' ００１ Abc ', '  Synthetic\r\nreason  '), ('001ABC', '001abc', 'Synthetic\nreason'))
        for plate in ('', 'ABC*', 'ABC/123', 'A' * 33, 'ABC-123'):
            with self.subTest(plate=plate), self.assertRaises(ValueError):
                validate_entry(plate, '')
        for reason in ('x' * 241, 'bad\x00reason'):
            with self.assertRaises(ValueError):
                validate_entry('DEMO01', reason)
        self.assertTrue(issubclass(IgnoredChanged, ValueError))

    def test_list_escapes_admin_values_and_preserves_revision_and_csrf_for_actions(self):
        entry = {'id': 'id"&value', 'revision': 'revision"&value', 'plate': 'DEMO01',
                 'reason': '<img src=x onerror=alert(1)>', 'enabled': True}
        html = admin_panel('csrf"&value', [entry], selected=entry)
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', html)
        values = Inputs(html).values
        self.assertEqual([attrs['value'] for tag, attrs in values if tag == 'input' and attrs.get('name') == 'revision'], [entry['revision']] * 2)
        self.assertEqual([attrs['value'] for tag, attrs in values if tag == 'input' and attrs.get('name') == 'csrf'], ['csrf"&value'] * 2)
        self.assertIn('ignored_entry=id%22%26value', html)
        self.assertIn('ignored_remove=true', html)
        self.assertIn(f'{len([entry]):,} of {MAX_ENTRIES:,} entries', html)
        self.assertIn('An enabled blacklist entry overrides Ignore.', html)
        self.assertIn('Changing this list does not replay earlier alerts.', html)
        self.assertNotIn('name="camera"', html)

    def test_removal_requires_confirmation_and_describes_retained_data(self):
        entry = {'id': 'synthetic-id', 'revision': 'synthetic-revision', 'plate': 'DEMO01', 'reason': '', 'enabled': False}
        html = admin_panel('csrf', [entry], selected=entry, removing=True)
        inputs = Inputs(html).values
        confirmation = [attrs for tag, attrs in inputs if tag == 'input' and attrs.get('name') == 'confirm']
        self.assertEqual(len(confirmation), 1)
        self.assertIn('required', confirmation[0])
        self.assertIn('retained vehicle passages, site registration and blacklist entry are unchanged', html)
        self.assertIn(f'href="{ADMIN_URL}"', html)
        self.assertIn('value="enable"', html)

    def test_failed_draft_keeps_values_and_disabled_state(self):
        html = admin_panel('csrf', [], draft={'plate': 'DEMO01', 'reason': '</textarea><script>bad()</script>', 'enabled': False})
        self.assertNotIn('<script>bad()', html)
        self.assertIn('&lt;/textarea&gt;&lt;script&gt;bad()&lt;/script&gt;', html)
        enabled = [attrs for tag, attrs in Inputs(html).values if tag == 'input' and attrs.get('name') == 'enabled']
        self.assertEqual(len(enabled), 1)
        self.assertNotIn('checked', enabled[0])
        self.assertIn('name="plate" value="DEMO01"', html)


if __name__ == '__main__':
    unittest.main()
