"""Relative/custom boundaries, site timezone, pagination snapshots and exports."""
import asyncio
import json
import re
import tempfile
import unittest
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from platelog.axis import parse_event
from platelog.preview import ReportTooLarge, make_preview
from platelog.simulator import payload
from platelog.store import Store
from platelog.time_ranges import PRESETS, form_controls, resolve_window, time_bound
from test_registration_filter import get
from test_tester import request

ZONE=ZoneInfo('Australia/Sydney')
NOW=int(datetime(2026,12,7,12,30,tzinfo=ZONE).timestamp()*1000)
DAY=86_400_000


def resolve(period='', start='', end='', duration='24', unit='hours', as_of=None, now=NOW):
    return resolve_window(period,start,end,duration,unit,as_of,now,ZONE)


class TimeRangeTests(unittest.TestCase):
    def test_all_default_retains_unbounded_history(self):
        window=resolve()
        self.assertEqual((window.period,window.lower,window.upper,window.anchor),('all',None,None,None))

    def test_all_presets_are_rolling_with_inclusive_current_millisecond(self):
        for preset,span in PRESETS.items():
            with self.subTest(preset=preset):
                window=resolve(preset)
                self.assertEqual((window.lower,window.upper,window.anchor),(NOW-span,NOW+1,NOW))

    def test_relative_amount_supports_units_and_bounds(self):
        for unit,span in (('minutes',60_000),('hours',3_600_000),('days',DAY)):
            self.assertEqual(resolve('relative',duration='3',unit=unit).lower,NOW-3*span)
        self.assertEqual(resolve('relative',duration='3650',unit='days').lower,NOW-3650*DAY)
        self.assertEqual(resolve('15m',now=1000).lower,0)
        self.assertEqual(resolve('relative',duration='1').label,'Last 1 hour')
        for duration,unit in (('0','hours'),('-1','hours'),('1.5','hours'),('3651','days'),('1','years'),('','hours')):
            with self.subTest(duration=duration,unit=unit),self.assertRaises(HTTPException):
                resolve('relative',duration=duration,unit=unit)

    def test_today_and_yesterday_use_site_local_calendar_not_utc(self):
        today=resolve('today');yesterday=resolve('yesterday')
        midnight=int(datetime(2026,12,7,tzinfo=ZONE).timestamp()*1000)
        self.assertEqual((today.lower,today.upper),(midnight,NOW+1))
        self.assertEqual((yesterday.lower,yesterday.upper),(midnight-DAY,midnight))

    def test_yesterday_observes_dst_23_and_25_hour_days(self):
        for date,hours in ((datetime(2026,10,5,12,tzinfo=ZONE),23),(datetime(2026,4,6,12,tzinfo=ZONE),25)):
            window=resolve('yesterday',now=int(date.timestamp()*1000))
            self.assertEqual(window.upper-window.lower,hours*3_600_000)

    def test_custom_and_legacy_urls_keep_inclusive_minute_and_open_bounds(self):
        window=resolve(start='2026-12-07T12:30',end='2026-12-07T12:30')
        self.assertEqual((window.period,window.lower,window.upper),('custom',NOW,NOW+60_000))
        self.assertIsNone(resolve('custom',start='2026-12-07T12:30').upper)
        self.assertIsNone(resolve('custom',end='2026-12-07T12:30').lower)
        with self.assertRaises(HTTPException):resolve('custom',start='2026-12-07T12:31',end='2026-12-07T12:30')

    def test_custom_dst_gap_is_rejected_and_repeated_minute_is_preserved(self):
        with self.assertRaises(HTTPException):time_bound('2026-10-04T02:30',ZONE)
        self.assertEqual(time_bound('2026-04-05T02:30',ZONE,end=True)-time_bound('2026-04-05T02:30',ZONE),61*60_000)

    def test_snapshot_is_frozen_but_unanchored_relative_moves(self):
        self.assertEqual(resolve('24h',as_of=NOW,now=NOW+DAY),resolve('24h',now=NOW))
        self.assertEqual(resolve('24h',now=NOW+DAY).lower,NOW)
        for kwargs in ({'period':'unknown'},{'period':'24h','start':'2026-12-01T00:00'},
                       {'period':'today','as_of':NOW+120_000},{'period':'24h','as_of':-1}):
            with self.subTest(kwargs=kwargs),self.assertRaises(HTTPException):resolve(**kwargs)


class Controls(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.nodes = []
        self.parents = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        self.nodes.append((tag, attributes, tuple(self.parents)))
        if tag not in {'input', 'br', 'hr', 'img', 'meta', 'link'}:
            self.parents.append((tag, attributes.get('id'), attributes.get('class')))

    def handle_endtag(self, tag):
        for index in range(len(self.parents) - 1, -1, -1):
            if self.parents[index][0] == tag:
                del self.parents[index:]
                return

    def field(self, name):
        return next(attrs for _, attrs, _ in self.nodes if attrs.get('name') == name)


class TimeRangeFormTests(unittest.TestCase):
    def controls(self, **changes):
        values = dict(period='relative', duration='10', unit='minutes', as_of=NOW,
                      start='', end='', zone=ZONE, time_label='Last 10 minutes')
        values.update(changes)
        html = form_controls(SimpleNamespace(**values), now_ms=NOW)
        return html, Controls(html)

    def test_last_is_first_option_and_search_and_reset_are_inside_time_panel(self):
        html, controls = self.controls()
        tag, panel, _ = next(node for node in controls.nodes if node[1].get('id') == 'timed-search')
        self.assertEqual(tag, 'fieldset')
        self.assertNotIn('<details', html)
        option = next(attrs for tag, attrs, _ in controls.nodes if tag == 'option')
        self.assertEqual(option['value'], 'relative')
        self.assertIn('selected', option)
        self.assertEqual(controls.field('duration')['value'], '10')
        self.assertEqual(controls.field('as_of')['value'], str(NOW))
        self.assertEqual(controls.field('apply')['value'], 'now')
        for tag, attrs, parents in controls.nodes:
            if tag == 'button' or 'data-clear-search' in attrs:
                self.assertIn(('fieldset', 'timed-search', 'time-filter'), parents)
                self.assertIn(('div', None, 'time-filter-fields'), parents)
        self.assertIn('href="/search" data-clear-search>Reset search', html)
        self.assertIn('Press Search to apply or update', html)

    def test_hidden_custom_defaults_are_site_midnight_without_applying_bounds(self):
        _, controls = self.controls()
        for name in ('start', 'end'):
            field = controls.field(name)
            self.assertEqual(field['value'], '2026-12-07T00:00')
            self.assertEqual(field['data-default-midnight'], field['value'])
            self.assertIn('disabled', field)
        self.assertNotIn('disabled', controls.field('duration'))

    def test_default_midnight_uses_snapshot_site_date_before_current_server_date(self):
        anchor = int(datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc).timestamp() * 1000)
        _, controls = self.controls(as_of=anchor)
        self.assertEqual(controls.field('start')['value'], '2026-12-08T00:00')
        _, controls = self.controls(as_of=None)
        self.assertEqual(controls.field('start')['value'], '2026-12-07T00:00')

    def test_custom_times_and_intentional_blank_bounds_survive_rendering(self):
        for start, end in (('2026-12-06T13:07', '2026-12-07T23:45'),
                           ('2026-12-06T00:00', ''), ('', '2026-12-07T00:00'), ('', '')):
            with self.subTest(start=start, end=end):
                html, controls = self.controls(period='custom', start=start, end=end,
                                               as_of=None, time_label='Custom dates')
                for name, value in (('start', start), ('end', end)):
                    self.assertEqual(controls.field(name)['value'], value)
                    self.assertNotIn('disabled', controls.field(name))
                self.assertIn('disabled', controls.field('as_of'))
                self.assertIn('disabled', controls.field('duration'))
                self.assertIn('not the whole day', html)


class TimeRangeRouteTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name));self.store.save_camera('entry','none','','')
        self.app=make_preview(Path(temp.name),'platelog.example.internal',ZONE,persistent=True)
        for index,(plate,stamp) in enumerate((('OLD1',NOW-DAY-1),('LOWER1',NOW-DAY),('MID1',NOW-1000),('NOW1',NOW),('FUTURE1',NOW+1)),1):
            event=payload(stamp,index,plate,'new');event['carID']=str(index)
            self.store.save('entry',parse_event('application/json',json.dumps(event).encode()))

    def call(self,url,now=NOW):
        with patch('platelog.preview.time.time_ns',return_value=now*1_000_000):return get(self.app,url)

    def test_preset_rows_and_export_use_identical_boundaries(self):
        status,body=self.call('/register/results?range=24h')
        self.assertEqual(status,200)
        for plate in (b'LOWER1',b'MID1',b'NOW1'):self.assertIn(plate,body)
        for plate in (b'OLD1',b'FUTURE1'):self.assertNotIn(plate,body)
        status,data=self.call('/register/export?range=24h&photos=false')
        self.assertEqual(status,200)
        with ZipFile(BytesIO(data)) as book:
            rows=book.read('xl/worksheets/sheet2.xml');summary=book.read('xl/worksheets/sheet1.xml')
        for plate in (b'LOWER1',b'MID1',b'NOW1'):self.assertIn(plate,rows)
        for plate in (b'OLD1',b'FUTURE1'):self.assertNotIn(plate,rows)
        self.assertIn(b'Last 24 hours',summary);self.assertIn(b'To (exclusive)',summary)
        self.assertIn(b'+11:00',summary)
        with patch('platelog.preview.excel_report',side_effect=ReportTooLarge('Photo limit reached.')):
            status,fallback=self.call('/register/export?range=24h&as_of='+str(NOW))
        self.assertEqual(status,400)
        self.assertIn(('as_of='+str(NOW)+'&amp;photos=false').encode(),fallback)

    def test_search_pagination_retains_snapshot_including_first_page(self):
        with patch('platelog.preview.REGISTER_PAGE_SIZE',1):
            status,body=self.call('/register/results?view=search&range=24h')
            links=re.findall(rb'href="([^"]+)" data-page="2"',body)
            self.assertTrue(links)
            url=links[0].decode().replace('&amp;','&')
            self.assertEqual(urlsplit(url).path, '/search')
            self.assertEqual(parse_qs(urlsplit(url).query)['as_of'],[str(NOW)])
            status,second=self.call(url,now=NOW+2*DAY)
            self.assertEqual(status,200);self.assertIn(b'data-register-page="2"',second)
            self.assertIn(b'MID1',second)
            first=re.search(rb'href="([^"]+)" data-page="1"',second).group(1).decode().replace('&amp;','&')
            self.assertEqual(urlsplit(first).path, '/search')
            self.assertEqual(parse_qs(urlsplit(first).query)['as_of'],[str(NOW)])
            status,original=self.call(first,now=NOW+2*DAY)
            self.assertEqual(status,200);self.assertIn(b'NOW1',original)
            status,current=self.call('/search?range=24h',now=NOW+2*DAY)
            self.assertEqual(status,200);self.assertIn(b'No matching passages',current)

    def test_relative_range_composes_with_plate_camera_and_status(self):
        preview=self.store.registration_import({'mid1':'MID1'},True)
        self.store.registration_import({'mid1':'MID1'},True,preview['revision'])
        status,body=self.call('/register/results?range=relative&duration=2&unit=hours&plate=MID&camera=entry&registration=registered')
        self.assertEqual(status,200);self.assertIn(b'MID1',body);self.assertNotIn(b'LOWER1',body)
        self.assertIn(b'Last 2 hours',body)

    def test_search_all_keeps_explicit_unbounded_selection_across_pagination(self):
        with patch('platelog.preview.REGISTER_PAGE_SIZE',1):
            status,body=self.call('/search?range=all')
            self.assertEqual(status,200)
            link=re.search(rb'href="([^"]+)" data-page="2"',body).group(1).decode().replace('&amp;','&')
            self.assertEqual(urlsplit(link).path,'/search')
            self.assertEqual(parse_qs(urlsplit(link).query)['range'],['all'])
            status,second=self.call(link,now=NOW+2*DAY)
            self.assertEqual(status,200)
            self.assertIn(b'All retained data',second)
            self.assertNotIn(b'No matching passages',second)

    def test_native_search_apply_refreshes_anchor_but_plain_reload_preserves_it(self):
        path='/search?range=relative&duration=10&unit=minutes&as_of='+str(NOW)
        status,original=self.call(path,now=NOW+DAY)
        self.assertEqual(status,200);self.assertIn(b'MID1',original)
        status,rerun=self.call(path+'&apply=now',now=NOW+DAY)
        self.assertEqual(status,200)
        self.assertIn(b'No matching passages',rerun)
        self.assertIn(('data-time-anchor="'+str(NOW+DAY)+'"').encode(),rerun)

    def test_rejected_search_export_back_link_preserves_applied_window(self):
        query='view=search&range=24h&as_of='+str(NOW)+'&camera=entry&photos=false'
        with patch('platelog.preview.REPORT_LIMIT',1):
            status,body=self.call('/register/export?'+query)
        self.assertEqual(status,400)
        back=re.search(rb'<a href="([^"]+)">Back to Search results</a>',body).group(1).decode().replace('&amp;','&')
        self.assertEqual(urlsplit(back).path,'/search')
        values=parse_qs(urlsplit(back).query)
        self.assertEqual(values['view'],['search'])
        self.assertEqual(values['range'],['24h'])
        self.assertEqual(values['as_of'],[str(NOW)])
        self.assertEqual(values['camera'],['entry'])
        status,restored=self.call(back,now=NOW+2*DAY)
        self.assertEqual(status,200)
        for plate in (b'LOWER1',b'MID1',b'NOW1'):self.assertIn(plate,restored)
        for plate in (b'OLD1',b'FUTURE1'):self.assertNotIn(plate,restored)

    def test_bad_and_conflicting_time_queries_are_rejected_for_rows_and_export(self):
        for query in ('range=nope','range=relative&duration=0','range=24h&start=2026-12-01T00:00',
                      'range=custom&start=2026-12-07T12:31&end=2026-12-07T12:30','range=relative&unit=years'):
            for route in ('/register/results','/register/export'):
                with self.subTest(route=route,query=query):self.assertEqual(self.call(route+'?'+query)[0],400)

    def test_live_and_search_have_distinct_time_defaults(self):
        status,body=self.call('/')
        self.assertEqual(status,200);self.assertNotIn(b'id="time-range"',body)
        self.assertNotIn(b'id="timed-search"',body)
        self.assertIn(b'OLD1',body)
        status,search=self.call('/search')
        self.assertEqual(status,200);self.assertIn(b'value="relative" selected',search)
        controls=Controls(search.decode())
        self.assertEqual(controls.field('duration')['value'],'10')
        self.assertIn('selected', next(attrs for tag,attrs,_ in controls.nodes
                                      if tag=='option' and attrs.get('value')=='minutes'))
        self.assertIn(b'MID1',search);self.assertIn(b'NOW1',search)
        self.assertNotIn(b'LOWER1',search);self.assertNotIn(b'FUTURE1',search)
        self.assertIn(b'data-custom-fields hidden',search)

    def test_legacy_custom_url_redirects_to_search_without_changing_bounds(self):
        original='/?start=2026-12-07T12:30&end=2026-12-07T12:30'
        with patch('platelog.preview.time.time_ns',return_value=NOW*1_000_000):
            status,headers,_=asyncio.run(request(self.app,'GET',original))
        self.assertIn(status,(303,307))
        destination=headers[b'location'].decode()
        self.assertEqual(urlsplit(destination).path,'/search')
        self.assertEqual(parse_qs(urlsplit(destination).query)['start'],['2026-12-07T12:30'])
        self.assertEqual(parse_qs(urlsplit(destination).query)['end'],['2026-12-07T12:30'])
        status,custom=self.call(destination)
        self.assertEqual(status,200);self.assertIn(b'value="custom" selected',custom)
        self.assertIn(b'NOW1',custom);self.assertNotIn(b'MID1',custom)
        self.assertIn(b'data-time-anchor=""',custom)
