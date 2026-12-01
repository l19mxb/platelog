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
from pathlib import Path

from platelog.store import Store

APP = Path(__file__).resolve().parents[1]
EXAMPLES = APP / 'examples'
if not EXAMPLES.is_dir():
    EXAMPLES = APP.parent / 'examples'
PS51 = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'

DRIVER = r'''
param([string]$Examples,[string]$Root,[string]$Uri='http://127.0.0.1:1/api/axis/auto-test/events',[switch]$Live)
$ErrorActionPreference='Stop'
. (Join-Path $Examples 'Start-AxisSender.ps1') -NoShow -Uri $Uri
function Save-Result($Value){[IO.File]::WriteAllText((Join-Path $Root 'auto-result.json'),($Value|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))}
if($Live){
    $window=New-AxisSenderWindow $Uri
    try{
        $window.Form.Show();$window.RandomImage.Checked=$true
        $stoppedByDefault=(!$window.AutoRunning-and$null-eq$window.Operation)
        $window.Auto.PerformClick();$deadline=[DateTime]::UtcNow.AddSeconds(32)
        do{[Windows.Forms.Application]::DoEvents();Start-Sleep -Milliseconds 25}while($window.AutoRunning-and$window.AutoAccepted-lt3-and[DateTime]::UtcNow-lt$deadline)
        $accepted=$window.AutoAccepted
        if($window.AutoRunning){$window.Auto.PerformClick()}
        $deadline=[DateTime]::UtcNow.AddMilliseconds(5300)
        do{[Windows.Forms.Application]::DoEvents();Start-Sleep -Milliseconds 25}while([DateTime]::UtcNow-lt$deadline)
        Save-Result @{default_stopped=$stoppedByDefault;accepted=$accepted;accepted_after_stop=$window.AutoAccepted;
            stopped=(!$window.AutoRunning-and$null-eq$window.Operation);status=$window.AutoStatus.Text;now=$window.Now.Checked}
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
function Complete-Send([int]$Status=200,[switch]$Malformed){
    $response=[Net.Http.HttpResponseMessage]::new([Net.HttpStatusCode]$Status)
    $response.Content=[Net.Http.StringContent]::new($(if($Malformed){'not an acceptance'}else{'{"passage_id":"synthetic-pass","packet_id":"synthetic-packet","duplicate":false}'}))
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
    $window.Auto.PerformClick()
    if(!$script:Calls.Count){throw ('Auto did not start: '+$window.Status.Text+' | '+$window.AutoStatus.Text+' | enabled='+$window.Auto.Enabled+' visible='+$window.Auto.Visible)}
    $first=$script:Calls[0].Document
    $started=@{requests=$script:Calls.Count;running=$window.AutoRunning;now=$window.Now.Checked;
        fields_locked=(!$window.Vehicle.Enabled-and!$window.Connection.Enabled-and!$window.Send.Enabled);
        stop_enabled=$window.Auto.Enabled;copy_locked=(!$window.Copy.Enabled);fresh_timestamp=([Math]::Abs([DateTimeOffset]::Now.ToUnixTimeMilliseconds()-[long]$first.Event.capture_timestamp)-lt3000)}
    $clock.ElapsedMilliseconds=15000;Update-AxisSenderState
    $pendingCount=$script:Calls.Count;Complete-Send
    $slow=@{pending_count=$pendingCount;after_completion=$script:Calls.Count;accepted=$window.AutoAccepted;next=$window.AutoNextMs}
    $clock.ElapsedMilliseconds=19999;Update-AxisSenderState;$slow.before_deadline=$script:Calls.Count
    $clock.ElapsedMilliseconds=20000;Update-AxisSenderState;$slow.at_deadline=$script:Calls.Count
    $slow.new_plate=($script:Calls[1].Document.Registration-ne$first.Registration)
    $slow.new_track=($script:Calls[1].Document.Event.carID-ne$first.Event.carID)
    $window.Auto.PerformClick()
    $stopping=@{running=$window.AutoRunning;pending=([bool]$window.Operation);start_disabled=(!$window.Auto.Enabled)}
    Complete-Send;$clock.ElapsedMilliseconds=99000;Update-AxisSenderState
    $stopping.after_stop=$script:Calls.Count;$stopping.accepted=$window.AutoAccepted;$stopping.fields_enabled=$window.Vehicle.Enabled
    $window.Auto.PerformClick();Complete-Send 401;$clock.ElapsedMilliseconds=99000;Update-AxisSenderState
    $rejected=@{stopped=(!$window.AutoRunning);count=$script:Calls.Count;status=$window.AutoStatus.Text}
    $window.Auto.PerformClick();$script:Calls[$script:Calls.Count-1].Source.SetException([TimeoutException]::new('Synthetic timeout'))
    Update-AxisSenderState;$clock.ElapsedMilliseconds=99000;Update-AxisSenderState
    $timeout=@{stopped=(!$window.AutoRunning);count=$script:Calls.Count;status=$window.AutoStatus.Text}
    $window.Auto.PerformClick();$window.Cancel.PerformClick()
    $cancel=@{stopped=(!$window.AutoRunning);requested=$window.Operation.Cancellation.IsCancellationRequested}
    $script:Calls[$script:Calls.Count-1].Source.SetCanceled();Update-AxisSenderState
    $clock.ElapsedMilliseconds=99000;Update-AxisSenderState;$cancel.count=$script:Calls.Count
    $window.Auto.PerformClick();Complete-Send 200 -Malformed
    $malformed=@{stopped=(!$window.AutoRunning);count=$script:Calls.Count}
    $empty=Join-Path $Root 'empty';[void][IO.Directory]::CreateDirectory($empty)
    $window.ImageDirectory=$empty;$window.RandomImage.Checked=$true;$window.Auto.PerformClick()
    $invalid=@{stopped=(!$window.AutoRunning);count=$script:Calls.Count;message=$window.Response.Text}
    $window.RandomImage.Checked=$false;$window.Auto.PerformClick();$last=$window.Operation
    $window.Form.Close()
    $closed=@{stopped=(!$window.AutoRunning);timer_stopped=(!$window.Timer.Enabled);disposed=$last.Disposed;count=$script:Calls.Count}
    Save-Result @{started=$started;slow=$slow;stopping=$stopping;rejected=$rejected;timeout=$timeout;cancel=$cancel;
        malformed=$malformed;invalid=$invalid;closed=$closed}
}finally{if(!$window.Form.IsDisposed){$window.Form.Close()};$window.Form.Dispose()}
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
        for key in ('running', 'now', 'fields_locked', 'stop_enabled', 'copy_locked', 'fresh_timestamp'):
            self.assertTrue(started[key], key)
        slow = self.probe['slow']
        self.assertEqual([slow[key] for key in ('pending_count', 'after_completion', 'before_deadline', 'at_deadline')], [1, 1, 1, 2])
        self.assertEqual((slow['accepted'], slow['next']), (1, 20000))
        self.assertTrue(slow['new_plate'] and slow['new_track'])

    def test_direct_file_entrypoint_loads_without_explicit_connection_path(self):
        environment = {key: value for key, value in os.environ.items() if key.casefold() != 'psmodulepath'}
        result = subprocess.run([str(PS51), '-NoProfile', '-STA', '-ExecutionPolicy', 'RemoteSigned',
                                 '-File', str(EXAMPLES/'Start-AxisSender.ps1'), '-NoShow'],
                                capture_output=True, timeout=20, env=environment)
        self.assertEqual(result.returncode, 0, (result.stdout+result.stderr).decode(errors='replace'))

    def test_stop_finishes_inflight_and_close_stops_scheduling(self):
        stop = self.probe['stopping']
        self.assertFalse(stop['running'])
        self.assertTrue(stop['pending'] and stop['start_disabled'] and stop['fields_enabled'])
        self.assertEqual((stop['after_stop'], stop['accepted']), (2, 2))
        closed = self.probe['closed']
        self.assertTrue(closed['stopped'] and closed['timer_stopped'] and closed['disposed'])
        self.assertEqual(closed['count'], 7)

    def test_rejection_timeout_cancel_and_bad_image_stop_without_retry(self):
        for key, count in (('rejected', 3), ('timeout', 4), ('cancel', 5), ('malformed', 6), ('invalid', 6)):
            self.assertTrue(self.probe[key]['stopped'], key)
            self.assertEqual(self.probe[key]['count'], count, key)
        self.assertTrue(self.probe['cancel']['requested'])
        self.assertIn('401', self.probe['rejected']['status'])
        self.assertIn('unconfirmed', self.probe['timeout']['status'])
        self.assertTrue(self.probe['invalid']['message'])

    def test_real_timer_sends_three_fresh_photo_events_then_stops(self):
        import uvicorn
        from platelog.receiver import make_camera_receiver
        folder = self.root/'live'
        store = Store(folder)
        store.save_camera('auto-test', 'none', '', '')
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
            self.run_ps('-Live', '-Uri', f'http://127.0.0.1:{listener.getsockname()[1]}/api/axis/auto-test/events')
            result = json.loads((self.root/'auto-result.json').read_text())
            self.assertTrue(result['default_stopped'] and result['stopped'] and result['now'], result)
            self.assertEqual((result['accepted'], result['accepted_after_stop']), (3, 3), result)
            rows = store.passages('', 'auto-test', 10)
            self.assertEqual(len(rows), 3)
            captures = sorted(row['capture_ms'] for row in rows)
            self.assertTrue(all(b-a>=4800 for a, b in zip(captures, captures[1:])), captures)
            self.assertEqual(len({row['plate'] for row in rows}), 3)
            hashes = {hashlib.sha256(path.read_bytes()).hexdigest() for path in (EXAMPLES/'VehicleImages').glob('*.jpg')}
            for row in rows:
                self.assertRegex(row['plate'], r'^[A-Z]{3}\d{3}$')
                self.assertTrue(row['make'] and row['model'] and row['colour'])
                self.assertIn(hashlib.sha256(store.image_path(row['photo_id']).read_bytes()).hexdigest(), hashes)
        finally:
            server.should_exit = True
            worker.join(10)
            listener.close()
