import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from platelog.axis import parse_event
from platelog.alarms import parse_rule
from platelog.simulator import payload
from platelog.store import Store, RegistrationChanged
from platelog.vehicle_import import parse_plate_import

NOW=1_800_000_000_000
CSV=(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\n'
     b'Alex Example,001001,"DEMO01,SHARED1",Yes\n'
     b'Taylor Example,001002,"DEMO02,SHARED1",No\n')

class OffboardedTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name))
        self.store.save_camera('entry','none','','')

    def import_file(self, data=CSV, replace=True):
        imported=parse_plate_import(data,'csv')
        preview=self.store.registration_import(imported.plates,replace,imported=imported)
        return self.store.registration_import(imported.plates,replace,preview['revision'],imported=imported)

    def event(self, plate, counter=1, at=NOW, track=None):
        data=payload(at,counter,plate,'new' if track is None else 'update')
        if track is not None:data['carID']=track
        with patch('platelog.store.time.time_ns',return_value=at*1_000_000):
            return self.store.save('entry',parse_event('application/json',json.dumps(data).encode()))

    def test_imports_both_states_preserves_people_and_flags_shared_plate(self):
        result=self.import_file()
        self.assertEqual((result['total'],result['registered'],result['offboarded']),(3,2,1))
        for counter,plate in enumerate(('DEMO01','DEMO02','UNKNOWN1','SHARED1'),1):self.event(plate,counter)
        rows={r['plate']:r for r in self.store.passages('','',20)}
        self.assertEqual([rows[p]['site_status'] for p in ('DEMO01','DEMO02','UNKNOWN1')],['registered','offboarded','unregistered'])
        self.assertEqual(rows['DEMO02']['psf_number'],'001002')
        self.assertEqual(rows['DEMO02']['cardholder_name'],'Taylor Example')
        self.assertTrue(rows['SHARED1']['registration_conflict'])
        self.assertTrue(rows['SHARED1']['registered'])
        self.assertEqual(len(rows['SHARED1']['cardholders']),2)
        self.assertEqual(self.store.passages('','',20,registration='offboarded')[0]['plate'],'DEMO02')
        self.assertEqual(self.store.passages('','',20,registration='unregistered')[0]['plate'],'UNKNOWN1')

    def test_existing_two_state_database_migrates_without_changing_rules_or_delivery_history(self):
        self.import_file(b'Plate\nDEMO01\n')
        rule=parse_rule({'mode':'log','trigger':'registered','action':'smtp','email_recipients':'demo@example.invalid'})
        self.store.save_alarm_rule('entry',rule)
        saved=self.event('DEMO01')
        self.assertEqual(self.store.claim_alarm(NOW+3000)['result'],'logged')
        with closing(sqlite3.connect(self.store.database)) as db, db:
            before_rule=db.execute('SELECT * FROM alarm_rules').fetchall()
            before_runs=db.execute('SELECT * FROM alarm_runs').fetchall()
            old_sql=db.execute("SELECT sql FROM sqlite_schema WHERE name='alarm_rules'").fetchone()[0]
            db.execute(old_sql.replace('alarm_rules (','legacy_rules (',1).replace(", 'offboarded'",''))
            db.execute('INSERT INTO legacy_rules SELECT * FROM alarm_rules')
            db.execute('DROP TABLE alarm_rules')
            db.execute('ALTER TABLE legacy_rules RENAME TO alarm_rules')
            db.execute('DROP INDEX passage_site_history')
            db.execute('ALTER TABLE passages DROP COLUMN site_status_at_read')
            db.execute('DROP TABLE vehicle_directory')
            db.execute('DROP TABLE offboarded_membership')
        migrated=Store(self.store.database.parent)
        self.assertEqual(migrated.directory_counts(),{'total':1,'registered':1,'offboarded':0})
        self.assertEqual(migrated.detail(saved['passage_id'])['site_status_at_read'],'registered')
        with closing(migrated.connect()) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM alarm_rules')],before_rule)
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM alarm_runs')],before_runs)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
        migrated.save_alarm_rule('entry',parse_rule({'mode':'log','trigger':'offboarded','action':'smtp','email_recipients':'demo@example.invalid'}))

    def test_all_no_file_is_valid_and_alarm_matches_only_offboarded(self):
        self.import_file(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nFormer Example,0007,FORMER1,No\n')
        self.assertEqual(self.store.registered_count(),0)
        rule=parse_rule({'mode':'log','trigger':'offboarded','action':'smtp','email_recipients':'demo@example.invalid'})
        self.store.save_alarm_rule('entry',rule)
        saved=self.event('FORMER1')
        run=self.store.claim_alarm(NOW+3000)
        self.assertEqual(run['passage_id'],saved['passage_id'])
        self.assertEqual(run['result'],'logged')

    def test_metadata_only_update_invalidates_stale_preview_and_keeps_leading_zeros(self):
        self.import_file()
        imported=parse_plate_import(CSV,'csv')
        stale=self.store.registration_import(imported.plates,True,imported=imported)
        changed=self.import_file(CSV.replace(b'Alex Example',b'Alex Updated'))
        self.assertEqual(changed['updated'],2)
        with self.assertRaises(RegistrationChanged):
            self.store.registration_import(imported.plates,True,stale['revision'],imported=imported)

    def test_status_transition_preserves_at_read_and_replacement_removes_absent_people(self):
        self.import_file()
        active=self.event('DEMO01')
        self.import_file(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nAlex Example,001001,DEMO01,No\n')
        former=self.event('DEMO01',2,at=NOW+2000)
        self.assertEqual(self.store.detail(active['passage_id'])['site_status_at_read'],'registered')
        self.assertEqual(self.store.detail(former['passage_id'])['site_status_at_read'],'offboarded')
        self.assertEqual(self.store.directory_counts(),{'total':1,'registered':0,'offboarded':1})
        self.assertEqual(Store(self.store.database.parent).directory_counts(),self.store.directory_counts())

    def test_tester_pools_have_three_cases_without_names_or_psf(self):
        self.import_file()
        samples=self.store.tester_scenario_samples()
        self.assertEqual(samples['registered']['total'],2)
        self.assertEqual(samples['offboarded']['plates'],['DEMO02'])
        self.assertEqual(len(samples['unregistered']['plates']),100)
        self.assertNotIn('Example',json.dumps(samples))
        self.assertNotIn('001001',json.dumps(samples))
        with closing(self.store.connect()) as db:
            self.assertTrue(all(not db.execute('SELECT 1 FROM vehicle_directory WHERE plate_key=?',(p.lower(),)).fetchone()
                                for p in samples['unregistered']['plates']))

    def test_offboarded_read_uses_the_ordinary_alert_channel_without_a_success_chime(self):
        self.import_file()
        self.store.set_setting('audible_alerts',json.dumps({'registered':True,'unregistered':True,'blacklisted':True}),'Synthetic audio setup')
        saved=self.event('DEMO02')
        events=self.store.audible_events(NOW-1,now_ms=NOW+3000)['events']
        self.assertEqual(events,[{'id':saved['passage_id'],'received_ms':NOW,'kind':'unregistered','offboarded':True}])

    def test_import_person_controls_are_rejected_and_diagnostics_exclude_person_fields(self):
        self.import_file()
        from platelog.diagnostics import build_support_bundle
        from zipfile import ZipFile
        from io import BytesIO
        with ZipFile(BytesIO(build_support_bundle(self.store.database.parent,'all'))) as archive:
            body=b'\n'.join(archive.read(name) for name in archive.namelist())
        for value in (b'Alex Example',b'Taylor Example',b'001001',b'001002'):
            self.assertNotIn(value,body)
        with self.assertRaisesRegex(ValueError,'control characters'):
            self.import_file(CSV.replace(b'Alex Example',b'Alex\x00Example'))
        self.assertEqual(self.store.directory_counts()['total'],3)

    def test_offboarded_passages_are_excluded_from_unknown_visit_history(self):
        self.import_file()
        self.event('DEMO02',1)
        self.import_file(b'Plate\nDEMO01\n')
        latest=self.event('DEMO02',2,at=NOW+5000)
        rows,_,_=self.store.passage_page('DEMO02','',1,50)
        current=next(r for r in rows if r['id']==latest['passage_id'])
        self.assertEqual(current['site_status'],'unregistered')
        self.assertEqual(current['unregistered_passes'],0)

    def test_operator_columns_details_and_filter_escape_imported_people(self):
        self.import_file(CSV.replace(b'Alex Example',b'<img src=x onerror=alert(1)>'))
        active=self.event('DEMO01',1)
        former=self.event('DEMO02',2)
        self.event('UNKNOWN1',3)
        from datetime import timezone
        from platelog.preview import make_preview
        from test_registration_filter import get
        app=make_preview(self.store.database.parent,'platelog.example.internal',timezone.utc,persistent=True)
        status,body=get(app,'/')
        self.assertEqual(status,200)
        self.assertIn(b'id="show-name"',body)
        self.assertIn(b'id="show-psf"',body)
        self.assertIn(b'&lt;img src=x onerror=alert(1)&gt;',body)
        self.assertNotIn(b'<img src=x onerror=alert(1)>',body)
        self.assertIn(b'001002',body)
        status,filtered=get(app,'/register/results?registration=offboarded')
        self.assertEqual(status,200)
        self.assertIn(b'Taylor Example',filtered)
        self.assertNotIn(b'DEMO01',filtered)
        self.assertNotIn(b'UNKNOWN1',filtered)
        status,detail=get(app,'/passages/'+former['passage_id'])
        self.assertEqual(status,200)
        self.assertIn(b'Offboarded User',detail)
        self.assertIn(b'Taylor Example',detail)
        self.assertIn(b'001002',detail)

    def test_unknown_rule_does_not_fire_for_offboarded_and_live_old_capture_is_held(self):
        self.import_file()
        unknown=parse_rule({'mode':'log','trigger':'unregistered','action':'smtp','email_recipients':'demo@example.invalid'})
        self.store.save_alarm_rule('entry',unknown)
        self.event('DEMO02')
        self.assertEqual(self.store.claim_alarm(NOW+3000)['result'],'offboarded')
        self.event('UNKNOWN1',2,at=NOW+4000)
        self.assertEqual(self.store.claim_alarm(NOW+7000)['result'],'logged')
        from platelog.email_alerts import parse_smtp_settings
        self.store.save_smtp_settings(parse_smtp_settings({'host':'relay.example.invalid','port':25,'security':'none','sender':'demo@example.invalid','username':'','secret_name':''}))
        former=parse_rule({'mode':'live','trigger':'offboarded','action':'smtp','email_recipients':'demo@example.invalid'})
        self.store.save_alarm_rule('entry',former)
        data=payload(NOW-120000,3,'DEMO02','new')
        with patch('platelog.store.time.time_ns',return_value=NOW*1_000_000):
            self.store.save('entry',parse_event('application/json',json.dumps(data).encode()))
        self.assertEqual(self.store.claim_alarm(NOW+3000)['result'],'held')
