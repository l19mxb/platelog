"""Admin discovery must use public labels while retaining guarded settings forms."""

import unittest
from html.parser import HTMLParser

from platelog.admin_ui import SECTIONS, admin_shell, section_url


class Controls(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.search_links = []
        self.search_inputs = []
        self.current_form = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'form':
            self.current_form = attributes
        if tag == 'a' and 'data-admin-search-link' in attributes:
            self.search_links.append(attributes)
        if tag == 'input' and 'data-admin-search' in attributes:
            self.search_inputs.append((attributes, self.current_form))

    def handle_endtag(self, tag):
        if tag == 'form':
            self.current_form = None


class AdminSettingsSearchTests(unittest.TestCase):
    def test_search_discovers_all_sections_without_changing_current_route(self):
        html = admin_shell('archives', '<section>Existing settings</section>', 'csrf-example', show_updates=True)
        controls = Controls(html)
        self.assertEqual({link['href'] for link in controls.search_links},
                         {section_url(key) for key in SECTIONS})
        selected = [link for link in controls.search_links if link.get('aria-current') == 'page']
        self.assertEqual([link['href'] for link in selected], ['/admin?section=archives'])
        self.assertIn('id="admin-settings-search-status"', html)
        self.assertIn('aria-live="polite"', html)
        self.assertIn('>User accounts<', html)
        self.assertNotIn('>Post accounts<', html)

    def test_updates_section_is_hidden_on_other_installations(self):
        html = admin_shell('archives', '', 'csrf-example')
        self.assertNotIn('/admin?section=updates', html)

    def test_setting_search_index_covers_common_admin_tasks_and_legacy_account_name(self):
        controls = Controls(admin_shell('system', '', 'csrf-example', show_updates=True))
        index = {link['href']: link['data-search'] for link in controls.search_links}
        examples = {
            '/admin/alarms': ('smtp', 'vapix', 'relay'),
            '/admin?section=backups': ('restore', 'rebuild', 'folder'),
            '/admin?section=archives': ('90', 'nightly', 'quarterly'),
            '/admin?section=retention': ('purge', 'photo'),
            '/admin?section=post-accounts': ('user', 'post', 'password', 'sessions'),
            '/admin?section=system': ('version', 'release', 'revision', 'history', 'site', 'unregistered', 'days', 'previous', 'visits'),
            '/admin?section=axis-cameras': ('regstat', 'kiosk', 'endpoint', 'name', 'psf'),
            '/admin?section=registered-vehicles': ('replace', 'paste', 'manual', 'current', 'name', 'psf'),
            '/admin?section=updates': ('version', 'patch', 'rollback', 'checksum'),
        }
        for target, words in examples.items():
            for word in words:
                self.assertIn(word, index[target], (target, word))

    def test_history_and_legacy_daily_report_queries_find_the_right_controls(self):
        controls = Controls(admin_shell('system', '', 'csrf-example'))
        index = {link['href']: link['data-search'] for link in controls.search_links}
        for query in ('history', 'unregistered history', 'site unregistered history days'):
            self.assertTrue(all(word in index['/admin?section=system'] for word in query.split()))
        for query in ('daily reports', 'scheduled day report'):
            self.assertTrue(all(word in index['/admin?section=csv-reports'] for word in query.split()))
        self.assertEqual(SECTIONS['csv-reports'][0], 'Scheduled day report')

    def test_search_never_indexes_content_or_submits_a_settings_form(self):
        secret = 'PRIVATE_CONFIGURATION_VALUE_51ed'
        content = f'<form method="post"><input value="{secret}"></form>'
        controls = Controls(admin_shell('system', content, 'csrf-example'))
        self.assertEqual(len(controls.search_inputs), 1)
        search, enclosing_form = controls.search_inputs[0]
        self.assertIsNone(enclosing_form)
        self.assertEqual(search['type'], 'search')
        self.assertNotIn('name', search)
        self.assertNotIn('value', search)
        for link in controls.search_links:
            self.assertNotIn(secret, link['data-search'])
            self.assertNotIn('csrf-example', link['data-search'])


if __name__ == '__main__':
    unittest.main()
