"""Auto-send cadence, pending requests and stop behavior in Windows PowerShell."""
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path

from platelog.store import Store

APP = Path(__file__).resolve().parents[1]
EXAMPLES = APP / 'examples'
if not EXAMPLES.is_dir():
    EXAMPLES = APP.parent / 'examples'
PS51 = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'

DRIVER = r'''
param([string]$Examples,[string]$Root,[string]$Uri='http://127.0.0.1:1/api/axis/auto-test/events',[switch]$Live,[switch]$Mixed,[switch]$Three,[int]$Interval=5)
$ErrorActionPreference='Stop'
. (Join-Path $Examples 'Start-AxisSender.ps1') -NoShow -Uri $Uri
function Save-Result($Value){[IO.File]::WriteAllText((Join-Path $Root 'auto-result.json'),($Value|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))}
if($Live){
    $window=New-AxisSenderWindow $Uri -AutoSendSeconds $Interval
    try{
        $window.Form.Show();$window.RandomImage.Checked=$true
        if($Mixed){$window.RegisteredPlates=@('KNOWN001','KNOWN002');$window.MixRegistered.Enabled=$true;$window.MixRegistered.Checked=$true}
        if($Three){$window.OffboardedPlates=@('FORMER001');$window.UnregisteredPlates=@('UNKNOWN001');$window.MixOffboarded.Enabled=$true;$window.MixOffboarded.Checked=$true}
        $stoppedByDefault=(!$window.AutoRunning-and$null-eq$window.Operation)
        $window.Auto.PerformClick();$deadline=[DateTime]::UtcNow.AddSeconds(32)
        do{[Windows.Forms.Application]::DoEvents();Start-Sleep -Milliseconds 25}while($window.AutoRunning-and$window.AutoAccepted-lt3-and[DateTime]::UtcNow-lt$deadline)
        $accepted=$window.AutoAccepted
        if($window.AutoRunning){$window.Auto.PerformClick()}
        $deadline=[DateTime]::UtcNow.AddMilliseconds(($Interval * 1000) + 300)
        do{[Windows.Forms.Application]::DoEvents();Start-Sleep -Milliseconds 25}while([DateTime]::UtcNow-lt$deadline)
        Save-Result @{default_stopped=$stoppedByDefault;accepted=$accepted;accepted_after_stop=$window.AutoAccepted;
            stopped=(!$window.AutoRunning-and$null-eq$window.Operation);status=$window.AutoStatus.Text;now=$window.Now.Checked;
            interval=[int]$window.AutoInterval.Value}
    }finally{$window.Form.Close();$window.Form.Dispose()}
    exit
}
Add-Type -AssemblyName System.Net.Http
$script:Calls=[Collections.Generic.List[object]]::new()
function Start-AxisSenderPost {
    param($Uri,$Document,$Credential)
    $source=[Threading.Tasks.TaskCompletionSource[Net.Http.HttpResponseMessage]]::new()
    $operation=[pscustomobject]@{Task=$source.Task;Client=[Net.Http.HttpClient]::new();Request=[Net.Http.HttpRequestMessage]::new();
        Cancellation=[Threading.CancellationTokenSource]::new();Document=$Document;Disposed=$false}
    $script:Calls.Add([pscustomobject]@{Source=$source;Operation=$operation;Document=$Document})
    return $operation
}
function Complete-Send([int]$Status=200,[switch]$Malformed,[switch]$WrongPassage,[switch]$SamePacket,[switch]$Duplicate){
    $response=[Net.Http.HttpResponseMessage]::new([Net.HttpStatusCode]$Status)
    $document=$script:Calls[$script:Calls.Count-1].Document
    $reply=@{passage_id=$document.Event.carID;packet_id=$document.Event.packetCounter;duplicate=[bool]$Duplicate}
    if($WrongPassage){$reply.passage_id='different-passage'}
    if($SamePacket){$reply.packet_id=([long]$reply.packet_id-1).ToString()}
    $response.Content=[Net.Http.StringContent]::new($(if($Malformed){'not an acceptance'}else{$reply|ConvertTo-Json -Compress}))
    $script:Calls[$script:Calls.Count-1].Source.SetResult($response)
    Update-AxisSenderState
}
$window=New-AxisSenderWindow $Uri
try{
    $window.Form.Show();$window.Timer.Stop();$window.Now.Checked=$false
    $clock=[pscustomobject]@{ElapsedMilliseconds=[long]0}
    $clock|Add-Member ScriptMethod Restart {$this.ElapsedMilliseconds=0}
    $clock|Add-Member ScriptMethod Stop {}
    $window.AutoClock=$clock
    $initialInterval=[int]$window.AutoInterval.Value
    $window.AutoInterval.Value=10
    $selectedIntervalText=$window.AutoStatus.Text
    $window.Auto.PerformClick()
    if(!$script:Calls.Count){throw ('Auto did not start: '+$window.Status.Text+' | '+$window.AutoStatus.Text+' | enabled='+$window.Auto.Enabled+' visible='+$window.Auto.Visible)}
    $first=$script:Calls[0].Document
    $started=@{requests=$script:Calls.Count;running=$window.AutoRunning;now=$window.Now.Checked;
        initial_interval=$initialInterval;selected_interval_text=$selectedIntervalText;running_status=$window.AutoStatus.Text;
        interval_locked=(!$window.AutoInterval.Enabled);first_deadline=$window.AutoNextMs;
        fields_locked=(!$window.Vehicle.Enabled-and!$window.Connection.Enabled-and!$window.Send.Enabled);
        stop_enabled=$window.Auto.Enabled;copy_locked=(!$window.Copy.Enabled);fresh_timestamp=([Math]::Abs([DateTimeOffset]::Now.ToUnixTimeMilliseconds()-[long]$first.Event.capture_timestamp)-lt3000)}
    $clock.ElapsedMilliseconds=15000;Update-AxisSenderState
    $pendingCount=$script:Calls.Count;Complete-Send
    $slow=@{pending_count=$pendingCount;after_new=$script:Calls.Count;accepted_after_new=$window.AutoAccepted;
        same_track=($script:Calls[0].Document.Event.carID-eq$script:Calls[1].Document.Event.carID)}
    Complete-Send
    $slow.after_completion=$script:Calls.Count;$slow.accepted=$window.AutoAccepted;$slow.next=$window.AutoNextMs
    $clock.ElapsedMilliseconds=24999;Update-AxisSenderState;$slow.before_deadline=$script:Calls.Count
    $clock.ElapsedMilliseconds=25000;Update-AxisSenderState;$slow.at_deadline=$script:Calls.Count
    $slow.new_plate=($script:Calls[2].Document.Registration-ne$first.Registration)
    $slow.new_track=($script:Calls[2].Document.Event.carID-ne$first.Event.carID)
    $window.Auto.PerformClick()
    $stopping=@{running=$window.AutoRunning;pending=([bool]$window.Operation);start_disabled=(!$window.Auto.Enabled)}
    Complete-Send;$stopping.followup_started=($script:Calls.Count-eq4-and$window.Operation.Document.Event.carState-eq'update')
    Complete-Send;$clock.ElapsedMilliseconds=99000;Update-AxisSenderState
    $stopping.after_stop=$script:Calls.Count;$stopping.accepted=$window.AutoAccepted;$stopping.fields_enabled=$window.Vehicle.Enabled
    $stopping.interval_enabled=$window.AutoInterval.Enabled
    $before=$script:Calls.Count;$window.Auto.PerformClick();Complete-Send 401;$clock.ElapsedMilliseconds=99000;Update-AxisSenderState
    $rejected=@{stopped=(!$window.AutoRunning);requests=($script:Calls.Count-$before);status=$window.AutoStatus.Text}
    $before=$script:Calls.Count;$window.Auto.PerformClick();$script:Calls[$script:Calls.Count-1].Source.SetException([TimeoutException]::new('Synthetic timeout'))
    Update-AxisSenderState;$clock.ElapsedMilliseconds=99000;Update-AxisSenderState
    $timeout=@{stopped=(!$window.AutoRunning);requests=($script:Calls.Count-$before);status=$window.AutoStatus.Text}
    $before=$script:Calls.Count;$window.Auto.PerformClick();$window.Cancel.PerformClick()
    $cancel=@{stopped=(!$window.AutoRunning);requested=$window.Operation.Cancellation.IsCancellationRequested}
    $script:Calls[$script:Calls.Count-1].Source.SetCanceled();Update-AxisSenderState
    $clock.ElapsedMilliseconds=99000;Update-AxisSenderState;$cancel.requests=$script:Calls.Count-$before
    $before=$script:Calls.Count;$window.Auto.PerformClick();Complete-Send 200 -Malformed
    $malformed=@{stopped=(!$window.AutoRunning);requests=($script:Calls.Count-$before)}
    $partial=@()
    foreach($failure in @('reject','timeout','wrong-passage','same-packet','duplicate','cancel-before-update','cancel-update')){
        $before=$script:Calls.Count;$window.Auto.PerformClick()
        if($failure-eq'cancel-before-update'){$window.Cancel.PerformClick();Complete-Send}
        else{
            Complete-Send
            switch($failure){
                'reject'{Complete-Send 503}
                'timeout'{$script:Calls[$script:Calls.Count-1].Source.SetException([TimeoutException]::new('Synthetic Update timeout'));Update-AxisSenderState}
                'wrong-passage'{Complete-Send -WrongPassage}
                'same-packet'{Complete-Send -SamePacket}
                'duplicate'{Complete-Send -Duplicate}
                'cancel-update'{$window.Cancel.PerformClick();Complete-Send}
            }
        }
        $clock.ElapsedMilliseconds=99000;Update-AxisSenderState
        $partial+=@{failure=$failure;requests=($script:Calls.Count-$before);accepted=$window.AutoAccepted;
            stopped=(!$window.AutoRunning-and$null-eq$window.Operation);message=$window.Response.Text}
    }
    $empty=Join-Path $Root 'empty';[void][IO.Directory]::CreateDirectory($empty)
    $before=$script:Calls.Count;$window.ImageDirectory=$empty;$window.RandomImage.Checked=$true;$window.Auto.PerformClick()
    $invalid=@{stopped=(!$window.AutoRunning);requests=($script:Calls.Count-$before);message=$window.Response.Text}
    $window.RandomImage.Checked=$false;$window.Auto.PerformClick();$last=$window.Operation
    $window.Form.Close()
    $closed=@{stopped=(!$window.AutoRunning);timer_stopped=(!$window.Timer.Enabled);disposed=$last.Disposed}
    Save-Result @{started=$started;slow=$slow;stopping=$stopping;rejected=$rejected;timeout=$timeout;cancel=$cancel;
        malformed=$malformed;invalid=$invalid;closed=$closed;partial=$partial}
}finally{if(!$window.Form.IsDisposed){$window.Form.Close()};$window.Form.Dispose()}
$noRequestCount=$script:Calls.Count
$pairPath=Join-Path $Root 'mixed-pair.json'
$pairData=@{version=1;camera_id='platelog-tester';uri='https://localhost:8766/api/axis/platelog-tester/events';username='platelog-tester';password=('A'*43);
    registered_sample=@{total=2;plates=@('KNOWN001','KNOWN002')}}
[IO.File]::WriteAllText($pairPath,($pairData|ConvertTo-Json -Depth 5),[Text.UTF8Encoding]::new($false))
$paired=Get-AxisSenderPairing $pairPath
$mixedWindow=New-AxisSenderWindow $paired.Uri $paired
try{
    $mixedWindow.Form.Show();$mixedWindow.Timer.Stop()
    $mix=@{available=$mixedWindow.MixRegistered.Enabled;default_off=(!$mixedWindow.MixRegistered.Checked);pool=@($mixedWindow.RegisteredPlates)}
    $mixedWindow.MixRegistered.Checked=$true;$selected=@()
    foreach($index in 1..8){Set-AxisSenderRandomFields;$selected+=@{plate=$mixedWindow.Document.Registration;wire=($mixedWindow.Document.Json|ConvertFrom-Json).plateASCII}}
    $mix.selected=$selected;$mix.pool_unchanged=(@($paired.RegisteredPlates).Count-eq2-and$paired.RegisteredPlates[0]-eq'KNOWN001'-and$paired.RegisteredPlates[1]-eq'KNOWN002')
    $mix.no_request=($script:Calls.Count-eq$noRequestCount)
}finally{$mixedWindow.Form.Close();$mixedWindow.Form.Dispose()}
$pairData.offboarded_sample=@{total=1;plates=@('FORMER001')};$pairData.unregistered_sample=@{total=1;plates=@('UNKNOWN001')}
[IO.File]::WriteAllText($pairPath,($pairData|ConvertTo-Json -Depth 5),[Text.UTF8Encoding]::new($false))
$threePair=Get-AxisSenderPairing $pairPath;$threeWindow=New-AxisSenderWindow $threePair.Uri $threePair
try{
    $threeWindow.Form.Show();$threeWindow.Timer.Stop();$threeWindow.MixRegistered.Checked=$true;$threeWindow.MixOffboarded.Checked=$true
    $mix.three_offboarded_enabled=$threeWindow.MixOffboarded.Enabled;$triples=@()
    foreach($index in 1..9){Set-AxisSenderRandomFields;$triples+=$threeWindow.Document.Registration}
    $mix.three_selected=$triples
    $threeWindow.OffboardedPlates=@();$threeWindow.MixRegistered.Checked=$false;Start-AxisSenderAuto
    $mix.empty_offboarded_stopped=(!$threeWindow.AutoRunning-and$null-eq$threeWindow.Operation-and$script:Calls.Count-eq$noRequestCount)
    $mix.empty_offboarded_message=$threeWindow.Response.Text
}finally{$threeWindow.Form.Close();$threeWindow.Form.Dispose()}
$pairData.Remove('registered_sample');[IO.File]::WriteAllText($pairPath,($pairData|ConvertTo-Json -Depth 5),[Text.UTF8Encoding]::new($false))
$legacy=Get-AxisSenderPairing $pairPath;$emptyWindow=New-AxisSenderWindow $legacy.Uri $legacy
try{
    $emptyWindow.Form.Show();$emptyWindow.Timer.Stop();$mix.empty_disabled=(!$emptyWindow.MixRegistered.Enabled)
    $emptyWindow.MixRegistered.Checked=$true;Start-AxisSenderAuto
    $mix.forced_empty_stopped=(!$emptyWindow.AutoRunning-and$null-eq$emptyWindow.Operation-and$script:Calls.Count-eq$noRequestCount)
    $mix.empty_message=$emptyWindow.Response.Text
}finally{$emptyWindow.Form.Close();$emptyWindow.Form.Dispose()}
$cycleWindow=New-AxisSenderWindow $Uri
try{
    $cycleWindow.Form.Show();$cycleWindow.Timer.Stop()
    $cycleWindow.RegisteredPlates=@('KNOWN001');$cycleWindow.OffboardedPlates=@('FORMER001');$cycleWindow.UnregisteredPlates=@('UNKNOWN001')
    $cycleWindow.MixRegistered.Enabled=$true;$cycleWindow.MixRegistered.Checked=$true
    $cycleWindow.MixOffboarded.Enabled=$true;$cycleWindow.MixOffboarded.Checked=$true;$cycleWindow.RandomImage.Checked=$true
    $cycleClock=[pscustomobject]@{ElapsedMilliseconds=[long]0}
    $cycleClock|Add-Member ScriptMethod Restart {$this.ElapsedMilliseconds=0};$cycleClock|Add-Member ScriptMethod Stop {}
    $cycleWindow.AutoClock=$cycleClock
    $cycleWindow.Auto.PerformClick();$coverage=@()
    foreach($index in 0..11){
        $new=$cycleWindow.Operation.Document
        Complete-Send
        $update=$cycleWindow.Operation.Document
        Complete-Send
        $coverage+=@{plate=$new.Registration;direction=$update.Event.carMoveDirection;view=$update.Event.vehicle_info.view;
            same_track=($new.Event.carID-eq$update.Event.carID);new_image=($new.Event.ImageArray.Count-eq1);
            update_no_image=($update.Event.ImageArray.Count-eq0);capture_delta=([long]$update.Event.capture_timestamp-[long]$new.Event.capture_timestamp)}
        if($index-lt11){$cycleClock.ElapsedMilliseconds+=5000;Update-AxisSenderState}
    }
    $mix.observation_cycle=@{passages=$cycleWindow.AutoAccepted;coverage=$coverage}
    $cycleWindow.Auto.PerformClick()
}finally{$cycleWindow.Form.Close();$cycleWindow.Form.Dispose()}
$invalid=@()
foreach($bad in @(@{total=0;plates=@('KNOWN001')},@{total=1;plates=@('bad<script>')},@{total=2;plates=@('KNOWN001','KNOWN001')})){
    $pairData.registered_sample=$bad;[IO.File]::WriteAllText($pairPath,($pairData|ConvertTo-Json -Depth 5),[Text.UTF8Encoding]::new($false))
    try{$null=Get-AxisSenderPairing $pairPath;$invalid+=$false}catch{$invalid+=$true}
}
$mix.invalid_rejected=$invalid
$result=Get-Content -LiteralPath (Join-Path $Root 'auto-result.json') -Raw|ConvertFrom-Json
$result|Add-Member NoteProperty mix $mix
Save-Result $result
'''


@unittest.skipUnless(os.name == 'nt' and PS51.exists(), 'Windows PowerShell auto-send')
class AutoSenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='platelog auto sender ')
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.driver = cls.root / 'auto.ps1'
        cls.driver.write_bytes(DRIVER.encode('ascii'))
        cls.run_ps()
        cls.probe = json.loads((cls.root/'auto-result.json').read_text())

    @classmethod
    def run_ps(cls, *extra):
        environment = {key: value for key, value in os.environ.items() if key.casefold() != 'psmodulepath'}
        result = subprocess.run([str(PS51), '-NoProfile', '-STA', '-ExecutionPolicy', 'RemoteSigned', '-File', str(cls.driver),
                                 '-Examples', str(EXAMPLES), '-Root', str(cls.root), *extra],
                                capture_output=True, timeout=55, env=environment)
        if result.returncode:
            raise AssertionError((result.stdout+result.stderr).decode(errors='replace'))

    def test_auto_cadence_does_not_overlap_or_burst_after_slow_response(self):
        started = self.probe['started']
        self.assertEqual(started['requests'], 1)
        self.assertEqual((started['initial_interval'], started['first_deadline']), (5, 10000))
        self.assertIn('every 10 s', started['selected_interval_text'])
        self.assertIn('every 10 s', started['running_status'])
        for key in ('running', 'now', 'fields_locked', 'stop_enabled', 'copy_locked', 'fresh_timestamp', 'interval_locked'):
            self.assertTrue(started[key], key)
        slow = self.probe['slow']
        self.assertEqual([slow[key] for key in ('pending_count', 'after_new', 'after_completion', 'before_deadline', 'at_deadline')], [1, 2, 2, 2, 3])
        self.assertEqual(slow['accepted_after_new'], 0)
        self.assertTrue(slow['same_track'])
        self.assertEqual((slow['accepted'], slow['next']), (1, 25000))
        self.assertTrue(slow['new_plate'] and slow['new_track'])

    def test_direct_file_entrypoint_loads_without_explicit_connection_path(self):
        environment = {key: value for key, value in os.environ.items() if key.casefold() != 'psmodulepath'}
        command = [str(PS51), '-NoProfile', '-STA', '-ExecutionPolicy', 'RemoteSigned',
                   '-File', str(EXAMPLES/'Start-AxisSender.ps1'), '-NoShow']
        for seconds, succeeds in ((None, True), (10, True), (0, False), (3601, False)):
            with self.subTest(seconds=seconds):
                args = [] if seconds is None else ['-AutoSendSeconds', str(seconds)]
                result = subprocess.run(command + args, capture_output=True, timeout=20, env=environment)
                output = (result.stdout + result.stderr).decode(errors='replace')
                self.assertEqual(result.returncode == 0, succeeds, output)
                if not succeeds:
                    self.assertIn('AutoSendSeconds', output)

    def test_mixed_checkbox_requires_an_available_imported_sample(self):
        mix = self.probe['mix']
        self.assertTrue(mix['available'] and mix['default_off'] and mix['empty_disabled'])
        self.assertTrue(mix['forced_empty_stopped'] and mix['no_request'])
        self.assertIn('No registered plates', mix['empty_message'])
        self.assertEqual(mix['invalid_rejected'], [True, True, True])

    def test_mixed_random_fields_alternate_without_changing_registered_list(self):
        mix = self.probe['mix']
        self.assertTrue(mix['pool_unchanged'])
        self.assertEqual(len(mix['selected']), 8)
        for index, sample in enumerate(mix['selected']):
            self.assertEqual(sample['plate'], sample['wire'])
            if index % 2 == 0:
                self.assertIn(sample['plate'], {'KNOWN001', 'KNOWN002'})
            else:
                self.assertRegex(sample['plate'], r'^[A-Z]{3}\d{3}$')
                self.assertNotIn(sample['plate'], {'KNOWN001', 'KNOWN002'})

    def test_stop_finishes_inflight_and_close_stops_scheduling(self):
        stop = self.probe['stopping']
        self.assertFalse(stop['running'])
        self.assertTrue(stop['pending'] and stop['start_disabled'] and stop['fields_enabled'] and stop['interval_enabled'])
        self.assertTrue(stop['followup_started'])
        self.assertEqual((stop['after_stop'], stop['accepted']), (4, 2))
        closed = self.probe['closed']
        self.assertTrue(closed['stopped'] and closed['timer_stopped'] and closed['disposed'])

    def test_three_scenario_cycle_and_missing_offboarded_pool_stop_before_post(self):
        mix=self.probe['mix']
        self.assertTrue(mix['three_offboarded_enabled'] and mix['empty_offboarded_stopped'])
        self.assertIn('No offboarded plates',mix['empty_offboarded_message'])
        for index,plate in enumerate(mix['three_selected']):
            if index%3==0:self.assertIn(plate,{'KNOWN001','KNOWN002'})
            elif index%3==1:self.assertEqual(plate,'FORMER001')
            else:self.assertEqual(plate,'UNKNOWN001')

    def test_rejection_timeout_cancel_and_bad_image_stop_without_retry(self):
        for key, count in (('rejected', 1), ('timeout', 1), ('cancel', 1), ('malformed', 1), ('invalid', 0)):
            self.assertTrue(self.probe[key]['stopped'], key)
            self.assertEqual(self.probe[key]['requests'], count, key)
        self.assertTrue(self.probe['cancel']['requested'])
        self.assertIn('401', self.probe['rejected']['status'])
        self.assertIn('unconfirmed', self.probe['timeout']['status'])
        self.assertTrue(self.probe['invalid']['message'])

    def test_partial_rejected_cancelled_or_unconfirmed_passages_stop_without_followup_retry(self):
        for result in self.probe['partial']:
            with self.subTest(failure=result['failure']):
                self.assertTrue(result['stopped'], result)
                self.assertEqual(result['accepted'], 0, result)
                self.assertEqual(result['requests'], 1 if result['failure'] == 'cancel-before-update' else 2, result)
                self.assertTrue(result['message'], result)
                self.assertRegex(result['message'], r'(?i)incomplete|not fully confirmed|cancelled')

    def test_auto_cycles_both_observations_independently_for_all_three_site_statuses(self):
        cycle = self.probe['mix']['observation_cycle']
        self.assertEqual(cycle['passages'], 12)
        combinations = set()
        for index, result in enumerate(cycle['coverage']):
            self.assertTrue(result['same_track'] and result['new_image'] and result['update_no_image'], result)
            self.assertEqual(result['capture_delta'], 100)
            self.assertEqual(result['plate'], ('KNOWN001', 'FORMER001', 'UNKNOWN001')[index % 3])
            self.assertEqual((result['direction'], result['view']), (('in', 'front'), ('out', 'rear'), ('in', 'rear'), ('out', 'front'))[index % 4])
            combinations.add((result['plate'], result['direction'], result['view']))
        self.assertEqual(len(combinations), 12)

    def test_real_timer_sends_three_fresh_photo_events_then_stops(self):
        self.check_real_timer(mixed=False)

    def test_real_timer_mixes_registered_and_generated_photo_events(self):
        self.check_real_timer(mixed=True)

    def test_real_timer_delivers_registered_offboarded_and_unknown_with_directory_details(self):
        self.check_real_timer(mixed=True, offboarded=True, interval=10)

    def check_real_timer(self, *, mixed, offboarded=False, interval=5):
        import uvicorn
        from platelog.receiver import make_camera_receiver
        folder = self.root/('three-live' if offboarded else 'mixed-live' if mixed else 'live')
        store = Store(folder)
        store.save_camera('auto-test', 'none', '', '')
        if mixed:
            plates = {'known001': 'KNOWN001', 'known002': 'KNOWN002'}
            review = store.registration_import(plates, True)
            store.registration_import(plates, True, review['revision'])
        if offboarded:
            from platelog.vehicle_import import parse_plate_import
            imported=parse_plate_import(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nActive Demo,001,KNOWN001,Yes\nActive Two,002,KNOWN002,Yes\nFormer Demo,003,FORMER001,No\n','csv')
            review=store.registration_import(imported.plates,True,imported=imported)
            store.registration_import(imported.plates,True,review['revision'],imported=imported)
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        server = uvicorn.Server(uvicorn.Config(make_camera_receiver(folder, 'localhost'), log_level='critical'))
        worker = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic()+10
            while not server.started and time.monotonic()<deadline:
                time.sleep(.02)
            self.assertTrue(server.started)
            self.run_ps('-Live', *(['-Mixed'] if mixed else []), *(['-Three'] if offboarded else []),
                        '-Interval', str(interval), '-Uri', f'http://127.0.0.1:{listener.getsockname()[1]}/api/axis/auto-test/events')
            result = json.loads((self.root/'auto-result.json').read_text())
            self.assertTrue(result['default_stopped'] and result['stopped'] and result['now'], result)
            self.assertEqual(result['interval'], interval)
            self.assertEqual((result['accepted'], result['accepted_after_stop']), (3, 3), result)
            rows = store.passages('', 'auto-test', 10)
            self.assertEqual(len(rows), 3)
            captures = sorted(row['capture_ms'] for row in rows)
            self.assertTrue(all(b-a>=interval*1000-200 for a, b in zip(captures, captures[1:])), captures)
            self.assertEqual(len({row['id'] for row in rows}), 3)
            with closing(store.connect()) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM packets').fetchone()[0], 6)
            observations = [(r['direction'], r['vehicle_view']) for r in sorted(rows, key=lambda r: r['capture_ms'])]
            self.assertEqual(observations, [('in', 'front'), ('out', 'rear'), ('in', 'rear')])
            self.assertEqual(len(list(store.images.glob('*.jpg'))), 3)
            if not mixed:
                self.assertEqual(len({row['plate'] for row in rows}), 3)
            if mixed:
                with closing(store.connect()) as db:
                    states = [row[0] for row in db.execute('SELECT registered_at_read FROM passages ORDER BY first_ms')]
                self.assertEqual(states, [1, 0, 0] if offboarded else [1, 0, 1])
                self.assertEqual(store.registered_count(), 2)
            if offboarded:
                states=[r['site_status'] for r in sorted(rows,key=lambda r:r['capture_ms'])]
                self.assertEqual(states,['registered','offboarded','unregistered'])
                former=next(r for r in rows if r['site_status']=='offboarded')
                self.assertEqual((former['cardholder_name'],former['psf_number']),('Former Demo','003'))
            hashes = {hashlib.sha256(path.read_bytes()).hexdigest() for path in (EXAMPLES/'VehicleImages').glob('*.jpg')}
            for row in rows:
                self.assertRegex(row['plate'], r'^(?:[A-Z]{3}\d{3}|KNOWN00[12]|FORMER001|UNKNOWN001)$')
                self.assertTrue(row['make'] and row['model'] and row['colour'])
                self.assertIn(hashlib.sha256(store.image_path(row['photo_id']).read_bytes()).hexdigest(), hashes)
        finally:
            server.should_exit = True
            worker.join(10)
            listener.close()
