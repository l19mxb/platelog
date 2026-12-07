"""Relative/custom boundaries, site timezone, pagination snapshots and exports."""
import json
import re
import tempfile
import unittest
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from platelog.axis import parse_event
from platelog.preview import ReportTooLarge, make_preview
from platelog.simulator import payload
from platelog.store import Store
from platelog.time_ranges import PRESETS, resolve_window, time_bound
from test_registration_filter import get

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

    def test_pagination_retains_snapshot_and_return_to_live_drops_it(self):
        with patch('platelog.preview.REGISTER_PAGE_SIZE',1):
            status,body=self.call('/register/results?range=24h')
            links=re.findall(rb'href="([^"]+)" data-page="2"',body)
            self.assertTrue(links)
            url=links[0].decode().replace('&amp;','&')
            self.assertEqual(parse_qs(urlsplit(url).query)['as_of'],[str(NOW)])
            status,second=self.call(url,now=NOW+2*DAY)
            self.assertEqual(status,200);self.assertIn(b'data-register-page="2"',second)
            self.assertIn(b'MID1',second)
            live=re.search(rb'href="([^"]+)" data-page="1">Return to live',second).group(1).decode().replace('&amp;','&')
            self.assertNotIn('as_of',live)
            status,current=self.call(live,now=NOW+2*DAY)
            self.assertEqual(status,200);self.assertIn(b'No matching passages',current)

    def test_relative_range_composes_with_plate_camera_and_status(self):
        preview=self.store.registration_import({'mid1':'MID1'},True)
        self.store.registration_import({'mid1':'MID1'},True,preview['revision'])
        status,body=self.call('/register/results?range=relative&duration=2&unit=hours&plate=MID&camera=entry&registration=registered')
        self.assertEqual(status,200);self.assertIn(b'MID1',body);self.assertNotIn(b'LOWER1',body)
        self.assertIn(b'Last 2 hours',body)

    def test_bad_and_conflicting_time_queries_are_rejected_for_rows_and_export(self):
        for query in ('range=nope','range=relative&duration=0','range=24h&start=2026-12-01T00:00',
                      'range=custom&start=2026-12-07T12:31&end=2026-12-07T12:30','range=relative&unit=years'):
            for route in ('/register/results','/register/export'):
                with self.subTest(route=route,query=query):self.assertEqual(self.call(route+'?'+query)[0],400)

    def test_default_and_legacy_custom_form_controls_stay_compatible(self):
        status,body=self.call('/')
        self.assertEqual(status,200);self.assertIn(b'value="all" selected',body)
        self.assertIn(b'data-custom-fields hidden',body)
        status,custom=self.call('/?start=2026-12-07T12:30&end=2026-12-07T12:30')
        self.assertEqual(status,200);self.assertIn(b'value="custom" selected',custom)
        self.assertIn(b'NOW1',custom);self.assertNotIn(b'MID1',custom)
        self.assertIn(b'data-time-anchor=""',custom)
