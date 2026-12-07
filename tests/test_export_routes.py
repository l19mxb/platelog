"""Operator export choices, bounded ZIP delivery, access and snapshot preservation."""
import base64
import asyncio
import json
import tempfile
import threading
import time
import unittest
from datetime import timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PIL import Image
from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from platelog.vehicle_import import parse_plate_import
from test_blacklist import cookie_value
from test_tester import request

NOW=1_800_000_000_000
DAY=86_400_000
NS='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


def rows(data):
    with ZipFile(BytesIO(data)) as book:
        root=ET.fromstring(book.read('xl/worksheets/sheet2.xml'))
    values=[]
    for row in list(root.find(NS+'sheetData'))[1:]:
        value=[]
        for cell in row.findall(NS+'c'):
            text=cell.find(NS+'is/'+NS+'t') if cell.get('t')=='inlineStr' else cell.find(NS+'v')
            value.append(text.text or '' if text is not None else '')
        values.append(tuple(value[1:]))
    return values


class ExportRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch=tempfile.TemporaryDirectory();self.addCleanup(scratch.cleanup)
        self.data=Path(scratch.name);self.store=Store(self.data)
        self.app=make_preview(self.data,'platelog.example.internal',timezone.utc,persistent=True,allow_http_admin=False)
        frame=BytesIO();Image.new('RGB',(24,16),'navy').save(frame,format='JPEG')
        for index,(plate,camera,at) in enumerate((('KNOWN1','entry',NOW-1000),('ABSENT2','entry',NOW-2000),
                    ('OLD3','entry',NOW-DAY-1),('KNOWN1','exit',NOW-3000),('FUTURE4','entry',NOW+1)),1):
            self.store.save_camera(camera,'none','','')
            body=payload(at,index,plate,'new');body['carID']='export-route-'+str(index)
            body['ImageArray']=[{'BinaryImage':base64.b64encode(frame.getvalue()).decode()}]
            self.store.save(camera,parse_event('application/json',json.dumps(body).encode()))
        imported=parse_plate_import(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nSynthetic Person,0007,KNOWN1,Yes\n','csv')
        review=self.store.registration_import(imported.plates,True,imported=imported)
        self.store.registration_import(imported.plates,True,review['revision'],imported=imported)

    async def call(self,url,cookie='',method='GET'):
        with patch('platelog.preview.time.time_ns',return_value=NOW*1_000_000):
            return await request(self.app,method,url,cookie=cookie)

    async def post_with_origin(self,url,origin):
        async def origin_headers(scope,receive,send):
            scope=dict(scope)
            scope['headers']=[(name,value) for name,value in scope['headers'] if name!=b'origin']
            if origin is not None:scope['headers'].append((b'origin',origin.encode()))
            await self.app(scope,receive,send)
        return await request(origin_headers,'POST',url)

    async def test_default_and_explicit_no_photos_are_small_xlsx_with_same_data(self):
        reports=[]
        for suffix in ('','?photos=false'):
            status,headers,data=await self.call('/register/export'+suffix)
            self.assertEqual(status,200)
            self.assertTrue(headers[b'content-type'].startswith(b'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'))
            self.assertEqual(headers[b'cache-control'],b'no-store')
            with ZipFile(BytesIO(data)) as book:
                self.assertFalse(any(name.startswith('xl/media/') for name in book.namelist()))
                self.assertIn(b'Omitted',book.read('xl/worksheets/sheet1.xml'))
            reports.append(rows(data))
        self.assertEqual(reports[0],reports[1]);self.assertEqual(len(reports[0]),5)
        self.assertTrue(any('0007' in row and 'Synthetic Person' in row for row in reports[0]))

    async def test_explicit_photos_single_workbook_contains_each_photo(self):
        status,headers,data=await self.call('/register/export?photos=true')
        self.assertEqual(status,200);self.assertIn(b'.xlsx',headers[b'content-disposition'])
        with ZipFile(BytesIO(data)) as book:
            self.assertEqual(len([name for name in book.namelist() if name.startswith('xl/media/')]),5)
        self.assertEqual(len(rows(data)),5)

    async def test_multipart_zip_preserves_all_rows_and_image_limits(self):
        _,_,plain=await self.call('/register/export?photos=false')
        with patch('platelog.preview.PHOTO_LIMIT',2):
            status,headers,data=await self.call('/register/export?photos=true')
        self.assertEqual(status,200)
        self.assertTrue(headers[b'content-type'].startswith(b'application/zip'))
        self.assertEqual(headers[b'cache-control'],b'no-store')
        self.assertIn(b'.zip',headers[b'content-disposition'])
        combined=[];photo_count=0
        with ZipFile(BytesIO(data)) as archive:
            books=[name for name in archive.namelist() if name.endswith('.xlsx')]
            self.assertEqual(len(books),3)
            for name in books:
                report=archive.read(name);combined.extend(rows(report))
                with ZipFile(BytesIO(report)) as book:
                    photos=[path for path in book.namelist() if path.startswith('xl/media/')]
                    self.assertLessEqual(len(photos),2);photo_count+=len(photos)
        self.assertEqual(combined,rows(plain));self.assertEqual(photo_count,5)

    async def test_zip_uses_same_camera_site_status_and_anchored_window(self):
        query='range=24h&as_of='+str(NOW)+'&camera=entry'
        _,_,plain=await self.call('/register/export?'+query+'&photos=false')
        with patch('platelog.preview.PHOTO_LIMIT',1):
            status,_,data=await self.call('/register/export?'+query+'&photos=true')
        self.assertEqual(status,200);combined=[]
        with ZipFile(BytesIO(data)) as archive:
            for name in archive.namelist():
                if not name.endswith('.xlsx'):continue
                report=archive.read(name);combined.extend(rows(report))
                with ZipFile(BytesIO(report)) as book:
                    summary=book.read('xl/worksheets/sheet1.xml')
                    self.assertIn(b'Last 24 hours',summary)
                    self.assertIn(b'To (exclusive)',summary)
        self.assertEqual(combined,rows(plain));self.assertEqual(len(combined),2)
        status,_,filtered=await self.call('/register/export?'+query+'&registration=registered&photos=true')
        self.assertEqual(status,200);self.assertEqual(len(rows(filtered)),1)
        self.assertEqual(rows(filtered)[0][0],'KNOWN1')

    async def test_over_limit_is_a_message_and_does_not_return_partial_data(self):
        with patch('platelog.preview.REPORT_LIMIT',4):
            status,headers,data=await self.call('/register/export?photos=true')
        self.assertEqual(status,400)
        self.assertTrue(headers[b'content-type'].startswith(b'text/html'))
        self.assertIn(b'More than',data);self.assertFalse(data.startswith(b'PK'))
        self.assertEqual((await self.call('/register/export?photos=false'))[0],200)

    async def test_busy_export_rejects_quickly_and_a_later_export_succeeds(self):
        from platelog.preview import _excel_export_lock
        self.assertTrue(_excel_export_lock.acquire(blocking=False))
        try:
            status,headers,_=await self.call('/register/export?photos=true')
        finally:_excel_export_lock.release()
        self.assertEqual(status,429);self.assertEqual(headers[b'retry-after'],b'5')
        self.assertEqual((await self.call('/register/export?photos=false'))[0],200)

    async def test_staff_signin_protects_xlsx_zip_and_progress(self):
        self.store.set_register_access(True,password_verifier('Synthetic export staff passphrase!'))
        for url in ('/register/export?photos=false','/register/export?photos=true',
                    '/register/export/status/'+'a'*32):
            self.assertEqual((await self.call(url))[0],401)
        self.assertEqual((await self.call('/register/export/cancel/'+'a'*32,method='POST'))[0],401)
        status,headers,_=await request(self.app,'POST','/login',fields={'password':'Synthetic export staff passphrase!'})
        self.assertEqual(status,303);cookie=cookie_value(headers)
        with patch('platelog.preview.PHOTO_LIMIT',2):
            status,headers,_=await self.call('/register/export?photos=true',cookie=cookie)
        self.assertEqual(status,200);self.assertTrue(headers[b'content-type'].startswith(b'application/zip'))
        self.assertEqual(headers[b'cache-control'],b'no-store')

    async def test_progress_is_counts_only_and_cancel_releases_lock(self):
        from platelog.export_media import PhotoPreparationCancelled
        from platelog.preview import _excel_export_lock
        started=threading.Event();finished=threading.Event();disconnected=asyncio.Event()
        export_id='b'*32
        def slow_prepare(ids,paths,*,cancel_event,**kwargs):
            started.set()
            try:
                while not cancel_event.is_set():time.sleep(.005)
                raise PhotoPreparationCancelled('Synthetic cancellation')
                yield  # Make this the same lazy iterator contract as real preparation.
            finally:finished.set()
        delivered=False;messages=[]
        async def receive():
            nonlocal delivered
            if not delivered:
                delivered=True
                return {'type':'http.request','body':b'','more_body':False}
            await disconnected.wait()
            return {'type':'http.disconnect'}
        async def send(message):messages.append(message)
        path='/register/export';query=('photos=true&export_id='+export_id).encode()
        scope={'type':'http','asgi':{'version':'3.0','spec_version':'2.4'},'http_version':'1.1','method':'GET',
               'scheme':'https','path':path,'raw_path':path.encode(),'query_string':query,'root_path':'',
               'headers':[(b'host',b'platelog.example.internal')],'server':('platelog.example.internal',443),'client':('127.0.0.1',1234)}
        with patch('platelog.preview.prepare_photos',slow_prepare):
            client=asyncio.create_task(self.app(scope,receive,send))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait,3))
                status,headers,body=await self.call('/register/export/status/'+export_id)
                self.assertEqual(status,200);self.assertEqual(headers[b'cache-control'],b'no-store')
                state=json.loads(body)
                self.assertEqual(set(state),{'stage','completed','total'})
                self.assertNotIn(b'Synthetic Person',body);self.assertNotIn(b'KNOWN1',body);self.assertNotIn(b'0007',body)
                self.assertEqual((await self.call('/register/export/status/'+'c'*32))[0],404)
                self.assertEqual((await self.call('/register/export?photos=false'))[0],429)
                cancel_url='/register/export/cancel/'+export_id
                for origin in (None,'https://untrusted.example'):
                    self.assertEqual((await self.post_with_origin(cancel_url,origin))[0],403)
                self.assertFalse(finished.is_set())
                self.assertEqual((await self.call('/register/export/cancel/'+'c'*32,method='POST'))[0],404)
                status,headers,body=await self.call(cancel_url,method='POST')
                self.assertEqual(status,200);self.assertEqual(headers[b'cache-control'],b'no-store')
                self.assertEqual(json.loads(body),{'cancelled':True})
                self.assertTrue(await asyncio.to_thread(finished.wait,3))
                await asyncio.wait_for(client,3)
                self.assertEqual(next(item['status'] for item in messages if item['type']=='http.response.start'),499)
            finally:
                disconnected.set()
                if not client.done():
                    client.cancel()
                    try:await client
                    except asyncio.CancelledError:pass
        self.assertFalse(_excel_export_lock.locked())
        self.assertEqual((await self.call('/register/export/status/'+export_id))[0],404)
        self.assertEqual((await self.call('/register/export?photos=false'))[0],200)
