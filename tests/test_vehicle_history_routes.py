"""Vehicle history navigation, thumbnail access and historical status presentation."""
import base64
import json
import re
import tempfile
import unittest
from contextlib import closing
from datetime import timezone
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image
from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from test_blacklist import cookie_value
from test_tester import request

NOW=1_800_000_000_000


class HistoryTable(HTMLParser):
    """Read visible history cells, separate from photo alt text and packet tables."""
    def __init__(self, body):
        super().__init__()
        self.active=False;self.headers=[];self.rows=[];self.row=None;self.cell=None
        self.event_handlers=[]
        self.feed(body.decode())

    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag=='table' and attrs.get('aria-label','').startswith('Vehicle history for '):
            self.active=True
        if not self.active:return
        self.event_handlers.extend(name for name in attrs if name.lower().startswith('on'))
        if tag=='tr':self.row={'id':attrs.get('data-history-id'),'cells':[]}
        elif tag in ('th','td'):self.cell={'text':'','links':[]}
        elif tag=='a' and self.cell is not None:self.cell['links'].append(attrs.get('href'))

    def handle_data(self, data):
        if self.active and self.cell is not None:self.cell['text']+=data

    def handle_endtag(self, tag):
        if not self.active:return
        if tag in ('th','td') and self.cell is not None:
            self.cell['text']=self.cell['text'].strip()
            if tag=='th':self.headers.append(self.cell['text'])
            elif self.row is not None:self.row['cells'].append(self.cell)
            self.cell=None
        elif tag=='tr' and self.row is not None:
            if self.row['id']:self.rows.append(self.row)
            self.row=None
        elif tag=='table':self.active=False


class VehicleHistoryRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.data=Path(folder.name);self.store=Store(self.data)
        photo=BytesIO();Image.new('RGB',(1200,800),'navy').save(photo,format='JPEG')
        self.photo=photo.getvalue();self.ids=[]
        for index in range(105):
            body=payload(NOW-index*60_000,index+1,'DEMO123','new')
            body['carID']='history-route-'+str(index)
            if index in (0,1):body['ImageArray']=[{'BinaryImage':base64.b64encode(self.photo).decode()}]
            self.ids.append(self.store.save('entry',parse_event('application/json',json.dumps(body).encode()))['passage_id'])
        self.app=make_preview(self.data,'platelog.example.internal',timezone.utc,persistent=True,allow_http_admin=False)

    async def call(self,path,cookie=''):
        with patch('platelog.preview.time.time_ns',return_value=NOW*1_000_000):
            return await request(self.app,'GET',path,cookie=cookie)

    async def test_detail_has_25_thumbnails_and_paging_scope_links(self):
        status,headers,body=await self.call('/passages/'+self.ids[0])
        self.assertEqual(status,200);self.assertEqual(headers[b'cache-control'],b'no-store')
        self.assertIn(b'Vehicle history',body);self.assertIn(b'Showing 1',body)
        self.assertIn(b'of 100',body);self.assertIn(b'105 retained matches',body)
        self.assertEqual(body.count(b'data-history-id='),25)
        self.assertIn(b'/thumbnail',body);self.assertIn(b'No image',body)
        self.assertIn(b'Selected pass',body);self.assertIn(b'Site status at read',body)
        self.assertIn(b'View all history',body);self.assertIn(b'all_history=true',body)
        self.assertIn(b'history_page=4',body);self.assertNotIn(b'History page 5',body)
        self.assert_registration_column(body,25)
        anchor=re.search(rb'history_anchor=([^&#"]+)',body).group(1).decode()
        status,_,page=await self.call('/passages/'+self.ids[0]+'?history_page=4&history_anchor='+anchor)
        self.assertEqual(status,200);self.assertEqual(page.count(b'data-history-id='),25)
        self.assert_registration_column(page,25)
        self.assertIn(self.ids[99].encode(),page);self.assertNotIn(b'data-history-id="'+self.ids[100].encode()+b'"',page)
        status,_,all_page=await self.call('/passages/'+self.ids[0]+'?all_history=true&history_page=5&history_anchor='+anchor)
        self.assertEqual(status,200);self.assertEqual(all_page.count(b'data-history-id='),5)
        self.assert_registration_column(all_page,5)
        self.assertIn(b'Show latest 100',all_page);self.assertIn(b'All retained passages',all_page)

    def assert_registration_column(self, body, rows):
        table=HistoryTable(body)
        self.assertEqual(table.headers[:2],['Image','Vehicle Registration'])
        self.assertEqual(len(table.rows),rows)
        for row in table.rows:
            self.assertEqual(row['cells'][1]['text'],'DEMO123')
            self.assertEqual(len(row['cells'][1]['links']),1)
            self.assertEqual(urlsplit(row['cells'][1]['links'][0]).path,'/passages/'+row['id'])

    async def test_registration_column_displays_each_latest_ocr_read_in_the_canonical_group(self):
        def capture(plate,counter,track,*,state='new',camera='entry'):
            body=payload(NOW+counter*1000,counter,plate,state);body['carID']=track
            return self.store.save(camera,parse_event('application/json',json.dumps(body).encode()))['passage_id']
        first=capture('c an 123',201,'registration-display-first')
        second=capture('CAN-123',202,'registration-display-second',camera='exit')
        corrected=capture('WRONG9',203,'registration-display-corrected')
        self.assertEqual(capture('can123',204,'registration-display-corrected',state='update'),corrected)
        capture('XCAN123X',205,'registration-display-partial')
        status,_,body=await self.call('/passages/'+first)
        self.assertEqual(status,200)
        table=HistoryTable(body)
        self.assertEqual(table.headers[1],'Vehicle Registration')
        self.assertEqual({row['id']:row['cells'][1]['text'] for row in table.rows},
                         {first:'c an 123',second:'CAN-123',corrected:'can123'})
        self.assertEqual([row['id'] for row in table.rows],[corrected,second,first])

    async def test_registration_column_escapes_camera_supplied_markup_as_visible_text(self):
        plate='EVIL<img src=x onerror="alert(1)">123'
        body=payload(NOW+300_000,300,plate,'new');body['carID']='registration-display-escaped'
        selected=self.store.save('entry',parse_event('application/json',json.dumps(body).encode()))['passage_id']
        for scope in ('','?all_history=true'):
            with self.subTest(scope=scope):
                status,_,html=await self.call('/passages/'+selected+scope)
                self.assertEqual(status,200)
                table=HistoryTable(html)
                self.assertEqual(len(table.rows),1)
                self.assertEqual(table.rows[0]['cells'][1]['text'],plate)
                self.assertEqual(table.event_handlers,[])
                self.assertNotIn(b'<img src=x',html)
                self.assertIn(b'EVIL&lt;img src=x onerror=&quot;alert(1)&quot;&gt;123',html)

    async def test_thumbnail_is_small_jpeg_and_follows_staff_and_ignore_access(self):
        photo=self.store.detail(self.ids[0])['photo_id'];url='/images/'+photo+'/thumbnail'
        status,headers,data=await self.call(url)
        self.assertEqual(status,200);self.assertTrue(headers[b'content-type'].startswith(b'image/jpeg'))
        with Image.open(BytesIO(data)) as thumb:
            self.assertLessEqual(thumb.width,156);self.assertLessEqual(thumb.height,104)
        self.assertLess(len(data),len(self.photo));self.assertEqual(headers[b'cache-control'],b'no-store')
        password='Synthetic history staff passphrase!'
        self.store.set_register_access(True,password_verifier(password))
        self.assertEqual((await self.call(url))[0],401)
        _,headers,_=await request(self.app,'POST','/login',fields={'password':password})
        staff=cookie_value(headers)
        self.assertEqual((await self.call(url,staff))[0],200)
        self.store.save_ignored_entry('DEMO123','Synthetic signwriting',True)
        self.assertEqual((await self.call(url,staff))[0],404)
        self.assertEqual((await self.call('/passages/'+self.ids[0],staff))[0],404)
        self.assertEqual((await self.call('/passages/'+self.ids[0]+'?history_anchor=bad',staff))[0],404)
        self.store.save_blacklist_entry('DEMO123','Synthetic warning',True)
        self.assertEqual((await self.call(url,staff))[0],200)

    async def test_validation_escaped_metadata_and_unknown_historical_status(self):
        path='/passages/'+self.ids[0]
        for suffix,expected in (('?history_page=0',422),('?history_anchor=bad',400),('?history_anchor='+'x'*81,422)):
            self.assertEqual((await self.call(path+suffix))[0],expected)
        self.assertEqual((await self.call('/passages/'+'0'*32))[0],404)
        status,_,body=await self.call(path)
        self.assertEqual(status,200)
        self.assertIn(b'Site status at read',body)
        self.assertIn(b'Site Unregistered',body)
        self.assertIn(b'<th>Device capture time</th>',body)
        self.assertIn(b'<th>Server received time</th>',body)
        self.assertIn(b'Both are shown to the minute in UTC.',body)

    async def test_older_selected_pass_is_marked_only_in_all_scope_and_expired_photo_label_is_clear(self):
        path='/passages/'+self.ids[104]
        _,_,recent=await self.call(path)
        self.assertIn(b'The selected passage is older than the latest 100',recent)
        self.assertNotIn(b'class="selected-pass"',recent)
        _,_,all_rows=await self.call(path+'?all_history=true&history_page=5')
        self.assertIn(b'class="selected-pass"',all_rows)
        photo=self.store.detail(self.ids[0])['photo_id']
        with closing(self.store.connect()) as db,db:
            db.execute('INSERT INTO expired_photos(passage_id) VALUES (?)',(self.ids[0],))
            db.execute('DELETE FROM images WHERE id=?',(photo,))
        _,_,updated=await self.call('/passages/'+self.ids[1])
        self.assertIn(b'Image expired',updated)


if __name__=='__main__':unittest.main()
