"""The time-zone selector retains valid choices without allowing unsafe defaults."""

from html.parser import HTMLParser
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from platelog.admin_ui import field
from platelog.timezone_ui import TIMEZONE_HELP, timezone_select


class Options(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.select = {}
        self.groups = []
        self.options = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'select':
            self.select = attributes
        elif tag == 'optgroup':
            self.groups.append(attributes.get('label'))
        elif tag == 'option':
            self.options.append(attributes)


class TimezoneSelectorTests(unittest.TestCase):
    def test_complete_catalogue_is_grouped_and_selected_zone_remains_unique(self):
        rendered = timezone_select('Australia/Sydney')
        choices = Options(field('timezone', 'Time zone', rendered, TIMEZONE_HELP))
        self.assertEqual(choices.select['id'], 'field-timezone')
        self.assertEqual(choices.select['name'], 'timezone')
        self.assertIn('required', choices.select)
        self.assertEqual(choices.groups[0], 'Common time zones')
        self.assertIn('America', choices.groups)
        values = [item['value'] for item in choices.options]
        self.assertEqual(len(values), len(set(values)))
        self.assertIn('UTC', values)
        self.assertIn('Asia/Kolkata', values)
        self.assertEqual([item['value'] for item in choices.options if 'selected' in item], ['Australia/Sydney'])
        for name in values:
            ZoneInfo(name)

    def test_saved_alias_is_preserved_even_if_catalogue_omits_it(self):
        with patch('platelog.timezone_ui._zone_names', return_value=('UTC', 'Australia/Sydney')):
            choices = Options(timezone_select('US/Eastern'))
        self.assertEqual([item['value'] for item in choices.options if 'selected' in item], ['US/Eastern'])
        self.assertEqual(len([item for item in choices.options if item['value'] == 'US/Eastern']), 1)

    def test_fixed_runtime_offset_requires_an_explicit_iana_choice(self):
        rendered = timezone_select('UTC+11:00')
        choices = Options(rendered)
        selected = [item for item in choices.options if 'selected' in item]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]['value'], '')
        self.assertIn('disabled', selected[0])
        self.assertIn('Current runtime offset: UTC+11:00', rendered)
        self.assertNotIn('value="UTC+11:00"', rendered)

    def test_invalid_or_script_content_never_becomes_a_selectable_choice(self):
        for name in ('<img src=x onerror=alert(1)>', 'UTC+24:00', 'Not/A_Timezone', '../../private', None):
            with self.subTest(name=name):
                rendered = timezone_select(name)
                self.assertNotIn('<img', rendered)
                choices = Options(rendered)
                selected = [item for item in choices.options if 'selected' in item]
                self.assertEqual([item['value'] for item in selected], [''])
                self.assertIn('disabled', selected[0])
                self.assertNotIn(str(name), [item['value'] for item in choices.options])


if __name__ == '__main__':
    unittest.main()
