"""Shared vehicle terminology remains clear, escaped and accessible on real UI surfaces."""

from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from platelog.admin_ui import SITE_REGISTRATION_HELP, TERMINOLOGY_HELP, TERM_LABELS, term_tip
from platelog.axis import parse_event
from platelog.directory_admin import directory_page, render_directory
from platelog.import_review import review_content
from platelog.preview import make_preview, registered_vehicles_form
from platelog.simulator import payload
from platelog.store import Store
from platelog.vehicle_import import parse_plate_import
from test_tester import request


class HelpHTML(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.nodes = []
        self.ids = {}
        self.stack = []
        self.feed(text)

    def handle_starttag(self, tag, attributes):
        node = {"tag": tag, "attrs": dict(attributes), "text": []}
        self.nodes.append(node)
        identity = node["attrs"].get("id")
        if identity is not None:
            self.ids.setdefault(identity, []).append(node)
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for number in range(len(self.stack) - 1, -1, -1):
            if self.stack[number]["tag"] == tag:
                del self.stack[number:]
                break

    def handle_data(self, data):
        for node in self.stack:
            node["text"].append(data)

    @property
    def tooltip_text(self):
        return " ".join("".join(node["text"]) for node in self.nodes
                        if node["attrs"].get("role") == "tooltip")

    @property
    def titles(self):
        return [node["attrs"]["title"] for node in self.nodes if "title" in node["attrs"]]


def assert_accessible_help(case, text):
    parsed = HelpHTML(text)
    buttons = [node for node in parsed.nodes if "data-help" in node["attrs"]]
    case.assertTrue(buttons, "The rendered surface has help controls")
    for button in buttons:
        attrs = button["attrs"]
        case.assertEqual(button["tag"], "button")
        case.assertEqual(attrs.get("type"), "button", "Help inside a form must not submit it")
        case.assertTrue(attrs.get("aria-label", "").startswith("Help: "))
        case.assertTrue(attrs["aria-label"][6:].strip())
        references = attrs.get("aria-describedby", "").split()
        case.assertEqual(len(references), 1)
        targets = parsed.ids.get(references[0], [])
        case.assertEqual(len(targets), 1, f"Help target must resolve uniquely: {references[0]}")
        target = targets[0]
        case.assertEqual(target["attrs"].get("role"), "tooltip")
        case.assertIn("hidden", target["attrs"])
        case.assertTrue("".join(target["text"]).strip())
    for identity, nodes in parsed.ids.items():
        if any(node["attrs"].get("role") == "tooltip" for node in nodes):
            case.assertEqual(len(nodes), 1, f"Tooltip ID must not repeat: {identity}")
    return parsed


class TerminologyDefinitionTests(unittest.TestCase):
    def test_definitions_distinguish_identifiers_authorisation_and_site_status(self):
        required = {"name", "psf", "authorised", "plate", "registered", "offboarded", "unregistered", "blacklisted"}
        self.assertTrue(required <= TERMINOLOGY_HELP.keys())
        self.assertTrue(required <= TERM_LABELS.keys())
        meanings = {key: TERMINOLOGY_HELP[key].casefold() for key in required}
        self.assertIn("recorded", meanings["name"])
        self.assertIn("cardholder", meanings["name"])
        self.assertIn("does not identify the driver", meanings["name"])
        self.assertIn("several linked people", meanings["name"])
        self.assertIn("unique user identifier", meanings["psf"])
        self.assertIn("leading zeros", meanings["psf"])
        for word in ("supplied site record", "yes", "no"):
            self.assertIn(word, meanings["authorised"])
        for word in ("commas", "spaces", "removed"):
            self.assertIn(word, meanings["plate"])
        for word in ("manually assigned team", "at least one imported authorised = yes",
                     "takes priority over authorised = no", "blacklisting"):
            self.assertIn(word, meanings["registered"])
        self.assertIn("no linked yes record", meanings["offboarded"])
        self.assertIn("no team vehicle assignment", meanings["offboarded"])
        self.assertIn("absent", meanings["unregistered"])
        self.assertIn("does not refer to road registration", meanings["unregistered"])
        self.assertIn("independent of site registration", meanings["blacklisted"])
        for key in ("registered", "offboarded", "unregistered", "blacklisted"):
            self.assertIn(TERM_LABELS[key], SITE_REGISTRATION_HELP)
            self.assertIn(TERMINOLOGY_HELP[key], SITE_REGISTRATION_HELP)

    def test_each_term_has_a_labelled_keyboard_button_and_unique_hidden_description(self):
        html = "".join(term_tip("term-" + key, key) for key in TERMINOLOGY_HELP)
        parsed = assert_accessible_help(self, html)
        for key, definition in TERMINOLOGY_HELP.items():
            self.assertIn(definition, parsed.tooltip_text)
            self.assertEqual(parsed.ids["help-term-" + key][0]["attrs"]["role"], "tooltip")

    def test_help_label_and_definition_are_escaped_as_text(self):
        label = 'PSF "><img src=x onerror="bad">&'
        definition = '<svg onload="bad">Synthetic & quoted "definition"</svg>'
        with patch.dict(TERMINOLOGY_HELP, {"psf": definition}):
            html = term_tip("escaped-psf", "psf", label)
        parsed = assert_accessible_help(self, html)
        self.assertNotIn("<img", html)
        self.assertNotIn("<svg", html)
        self.assertEqual({node["tag"] for node in parsed.nodes}, {"span", "button"})
        button = next(node for node in parsed.nodes if node["tag"] == "button")
        self.assertEqual(button["attrs"]["aria-label"], "Help: " + label)
        self.assertEqual(parsed.tooltip_text, definition)


class TemporaryDirectoryFixture:
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)

    def import_people(self):
        body = (b"Cardholder Name,PSF #,Vehicle,Cardholder Authorised\r\n"
                b"First Synthetic,000001,TERMACTIVE1,Yes\r\n"
                b"Second Synthetic,000002,TERMACTIVE1,No\r\n"
                b"Former Synthetic,000003,TERMFORMER1,No\r\n")
        imported = parse_plate_import(body, "csv")
        review = self.store.registration_import(imported.plates, True, imported=imported)
        return self.store.registration_import(imported.plates, True, review["revision"], imported=imported)


class AdminTerminologySurfaceTests(TemporaryDirectoryFixture, unittest.TestCase):
    def test_manual_fields_have_shared_meanings_and_safe_form_help(self):
        parsed = assert_accessible_help(self, registered_vehicles_form("synthetic-csrf", 0, "", view="add"))
        for key in ("plate", "name", "psf"):
            self.assertIn(TERMINOLOGY_HELP[key], parsed.tooltip_text)
        self.assertIn(SITE_REGISTRATION_HELP, parsed.tooltip_text)

    def test_paste_csv_authorisation_help_explains_yes_and_no(self):
        parsed = assert_accessible_help(self, registered_vehicles_form("synthetic-csrf", 0, "", view="import"))
        self.assertIn(TERMINOLOGY_HELP["authorised"], parsed.tooltip_text)
        self.assertIn("Paste CSV", "".join("".join(node["text"]) for node in parsed.nodes))

    def test_current_directory_explains_plate_site_status_and_linked_person_fields(self):
        self.import_people()
        parsed = assert_accessible_help(self, render_directory(self.store))
        for key in ("plate", "name", "psf", "authorised"):
            self.assertIn(TERMINOLOGY_HELP[key], parsed.tooltip_text)
        self.assertIn(SITE_REGISTRATION_HELP, parsed.tooltip_text)
        self.assertIn(TERMINOLOGY_HELP["registered"], parsed.titles)
        self.assertIn(TERMINOLOGY_HELP["offboarded"], parsed.titles)
        # A legacy Plate-only import is still registered without fabricating
        # an explicit Yes row, a cardholder identity or legal ownership.
        legacy = parse_plate_import(b"Plate\r\nLEGACY1\r\n", "csv")
        preview = self.store.registration_import(legacy.plates, False, imported=legacy)
        self.store.registration_import(legacy.plates, False, preview["revision"], imported=legacy)
        self.assertEqual(directory_page(self.store, "LEGACY1").rows[0]["status"], "registered")
        legacy_html = render_directory(self.store, "LEGACY1")
        legacy_help = assert_accessible_help(self, legacy_html)
        self.assertIn(TERMINOLOGY_HELP["registered"], legacy_help.titles)
        self.assertIn("No cardholder details provided", legacy_html)

    def test_duplicate_review_keeps_help_accessible_for_each_column(self):
        run = self.import_people()
        parsed = assert_accessible_help(self, review_content(self.store, run["import_run"], 1, ZoneInfo("UTC"), "duplicates"))
        for key in ("plate", "name", "psf", "authorised"):
            self.assertIn(TERMINOLOGY_HELP[key], parsed.tooltip_text)


class MainTerminologySurfaceTests(TemporaryDirectoryFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.import_people()
        self.store.save_blacklist_entry("TERMACTIVE1", "Synthetic test instruction", True)
        self.passages = []
        now = time.time_ns() // 1_000_000
        for counter, plate in enumerate(("TERMACTIVE1", "TERMFORMER1", "TERMUNKNOWN1"), 1):
            event = payload(now + counter, counter, plate, "new")
            event["carID"] = f"terminology-{counter}"
            saved = self.store.save("entry", parse_event("application/json", json.dumps(event).encode()))
            self.passages.append(saved["passage_id"])
        # No listener or live payload is used: requests run in-process against
        # this synthetic temporary store with optional public main access.
        self.app = make_preview(self.root, "platelog.example.internal", ZoneInfo("UTC"),
                                persistent=True, allow_http_admin=False)

    async def test_live_search_and_result_fragments_explain_headers_and_statuses(self):
        for path in ("/", "/search", "/register/results"):
            with self.subTest(path=path):
                status, _, body = await request(self.app, "GET", path)
                self.assertEqual(status, 200)
                parsed = assert_accessible_help(self, body.decode())
                for key in ("plate", "name", "psf"):
                    self.assertIn(TERMINOLOGY_HELP[key], parsed.tooltip_text)
                for key in ("registered", "offboarded", "unregistered", "blacklisted"):
                    self.assertTrue(any(TERMINOLOGY_HELP[key] in title for title in parsed.titles), key)
                if path != "/register/results":
                    self.assertTrue(any(node["tag"] == "select" and node["attrs"].get("name") == "registration"
                                        and node["attrs"].get("title") == SITE_REGISTRATION_HELP
                                        for node in parsed.nodes))

    async def test_vehicle_details_have_the_same_name_psf_authorisation_and_status_help(self):
        status, _, body = await request(self.app, "GET", "/passages/" + self.passages[0])
        self.assertEqual(status, 200)
        parsed = assert_accessible_help(self, body.decode())
        for key in ("name", "psf", "authorised", "blacklisted"):
            self.assertIn(TERMINOLOGY_HELP[key], parsed.tooltip_text)
        self.assertIn(TERMINOLOGY_HELP["registered"], parsed.tooltip_text)
        for identity, state in zip(self.passages[1:], ("offboarded", "unregistered")):
            with self.subTest(status=state):
                status, _, body = await request(self.app, "GET", "/passages/" + identity)
                self.assertEqual(status, 200)
                detail = assert_accessible_help(self, body.decode())
                self.assertIn(TERMINOLOGY_HELP[state], detail.tooltip_text)


if __name__ == "__main__":
    unittest.main()
