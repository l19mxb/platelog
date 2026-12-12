"""Account management must keep secrets out of HTML and preserve guarded forms."""

import unittest
from html.parser import HTMLParser

from platelog.post_accounts_ui import panel


class Forms(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.forms = []
        self.current = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.current = {"attrs": attrs, "controls": []}
            self.forms.append(self.current)
        elif tag in {"input", "button"} and self.current is not None:
            self.current["controls"].append(attrs)

    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


class PostAccountsUITests(unittest.TestCase):
    def test_draft_and_selected_verifiers_passwords_and_tokens_are_never_echoed(self):
        account = {"id": "account-one", "revision": "revision-one", "username": "Main Gate", "enabled": True,
                   "verifier": "DO_NOT_RENDER_VERIFIER", "password": "DO_NOT_RENDER_PASSWORD", "session": "DO_NOT_RENDER_SESSION"}
        draft = {**account, "confirmation": "DO_NOT_RENDER_CONFIRMATION"}
        for html in (panel("csrf-token", [account], [], draft=draft),
                     panel("csrf-token", [account], [], selected=account, draft=draft)):
            self.assertNotIn("DO_NOT_RENDER", html)
            fields = Forms(html)
            for form in fields.forms:
                self.assertEqual(form["attrs"]["method"], "post")
                self.assertEqual(form["attrs"]["action"], "/admin/post-accounts")
                csrf = [field for field in form["controls"] if field.get("name") == "csrf"]
                self.assertEqual(len(csrf), 1)
                self.assertEqual(csrf[0].get("value"), "csrf-token")
                for field in form["controls"]:
                    if field.get("type") == "password":
                        self.assertNotIn("value", field)
                        self.assertEqual(field["autocomplete"], "new-password")

    def test_selected_changes_bind_revision_and_require_confirmation_for_session_disruption(self):
        account = {"id": "account-one", "revision": "revision-one", "username": "Reception", "enabled": True}
        forms = Forms(panel("csrf-token", [account], [], selected=account)).forms
        self.assertEqual(len(forms), 3)
        actions = {}
        for form in forms:
            fields = {field["name"]: field for field in form["controls"] if field.get("name")}
            self.assertEqual(fields["id"]["value"], "account-one")
            self.assertEqual(fields["revision"]["value"], "revision-one")
            actions[fields["action"]["value"]] = fields
        self.assertEqual(set(actions), {"password", "enabled", "revoke"})
        for action in ("enabled", "revoke"):
            self.assertEqual(actions[action]["confirm"]["type"], "checkbox")
            self.assertEqual(actions[action]["confirm"]["value"], "yes")
            self.assertIn("required", actions[action]["confirm"])
        self.assertEqual(actions["enabled"]["enabled"]["value"], "no")

    def test_user_controlled_labels_and_activity_are_escaped_and_extra_metadata_is_ignored(self):
        account = {"id": "account-one", "revision": "revision-one", "username": '<script>alert("name")</script>', "enabled": False}
        activity = [{"at_ms": 1_800_000_000_000, "account_name": '<img src=x onerror="bad">', "action": "search",
                     "outcome": "success", "client_ip": '<svg onload="bad">', "payload": "NEVER_RENDER_RAW_SEARCH"}]
        html = panel('csrf"<>', [account], activity, selected=account)
        self.assertNotIn("<script>", html)
        self.assertNotIn("<img src=x", html)
        self.assertNotIn("<svg onload", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&lt;img src=x", html)
        self.assertNotIn("NEVER_RENDER_RAW_SEARCH", html)
        self.assertIn("name=\"enabled\" value=\"yes\"", html)


if __name__ == "__main__":
    unittest.main()
