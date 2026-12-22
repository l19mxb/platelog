import base64
import json
import os
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from platelog.axis import parse_event
from platelog.store import Store


APP = Path(__file__).resolve().parents[1]
EXAMPLES = APP / 'examples'
if not (EXAMPLES / 'AxisSender.Core.ps1').exists():
    EXAMPLES = APP.parent / 'examples'
CERTIFICATE = APP / 'deploy/pilot/CertificateSetup.ps1'
if not CERTIFICATE.exists():
    CERTIFICATE = APP.parent / 'setup/CertificateSetup.ps1'
PS51 = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'

DRIVER = r'''
param([string]$Examples,[string]$Certificate,[string]$Root,[string]$Photo,[string]$Uri,[switch]$Post,[switch]$WithCredentials,[switch]$RandomImagePost,[switch]$CredentialProbe)
$ErrorActionPreference='Stop'
. (Join-Path $Examples 'AxisSender.Core.ps1')
function Save-Value($Name,$Value){[IO.File]::WriteAllText((Join-Path $Root $Name),($Value|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))}
if($CredentialProbe){
    # These processes deliberately inherit the launcher's PSModulePath, like the desktop tester.
    # Block the old cmdlet too, so this regression stays effective on PS5.1-only CI hosts.
    function ConvertTo-SecureString { throw 'Do not auto-load a credential module in the sender.' }
    . (Join-Path $Examples 'Start-AxisSender.ps1') -NoShow
    $pair=[pscustomobject]@{Uri='https://localhost:8766/api/axis/platelog-tester/events';Username='platelog-tester';Password=('A'*43)}
    $checks=@()
    function Start-AxisSenderPost {
        param($Uri,$Document,$Credential)
        $script:Probe=@{called=$true;username=$Credential.UserName;password_correct=($Credential.GetNetworkCredential().Password-eq('A'*43));
            registration=$Document.Registration;preview_matches=(($script:AxisSenderUi.Preview.Text|ConvertFrom-Json).plateASCII-eq$Document.Registration);
            secret_excluded=(!$Document.Json.Contains('A'*43))}
        throw 'POST intercepted by the isolated credential test; no event was sent.'
    }
    foreach($paired in @($true,$false)){
        $window=New-AxisSenderWindow $pair.Uri $(if($paired){$pair}else{$null})
        try{
            $window.Form.Show();[Windows.Forms.Application]::DoEvents()
            if(!$paired){$window.Basic.Checked=$true;$window.User.Text='manual-camera';$window.Password.Text='A'*43}
            $window.Registration.Text='INHERIT7'
            $script:Probe=@{called=$false}
            $window.Send.PerformClick();[Windows.Forms.Application]::DoEvents()
            $checks+=@{paired=$paired;probe=$script:Probe;no_request=($null-eq$window.Operation);
                status=$window.Status.Text}
        }finally{$window.Form.Close();$window.Form.Dispose()}
    }
    Save-Value 'credential-probe.json' @{checks=$checks;module_path=$env:PSModulePath}
    exit
}
if($Post){
    if($RandomImagePost){
        . (Join-Path $Examples 'Start-AxisSender.ps1') -NoShow -Uri $Uri
        $window=New-AxisSenderWindow $Uri
        try{
            $window.Registration.Text='PSGUI123';$window.RandomImage.Checked=$true;$window.Form.Show()
            $window.Send.PerformClick();$deadline=[DateTime]::UtcNow.AddSeconds(25)
            do{[Windows.Forms.Application]::DoEvents();Start-Sleep -Milliseconds 25}while($window.Operation-and[DateTime]::UtcNow-lt$deadline)
            $parsed=$window.Response.Text|ConvertFrom-Json
            Save-Value 'post.json' @{result=@{Accepted=($window.Status.Text-match'passage accepted');Status=200;Parsed=$parsed};
                json=$window.Document.Json;image_name=[IO.Path]::GetFileName($window.ImagePath)}
        }finally{$window.Form.Close();$window.Form.Dispose()}
        exit
    }
    $doc=New-AxisSenderPayload -Registration 'PS GUI 123' -Make 'Subaru' -Model 'WRX Sportswagon' -Colour 'Black' -ImagePath $Photo
    $credential=$null
    if($WithCredentials){$credential=[pscredential]::new('qa-user',(ConvertTo-SecureString 'Synthetic sender test password!' -AsPlainText -Force))}
    $operation=$null
    try{
        $operation=Start-AxisSenderPost $Uri $doc $credential
        $deadline=[DateTime]::UtcNow.AddSeconds(25)
        while(!$operation.Task.IsCompleted -and [DateTime]::UtcNow-lt$deadline){Start-Sleep -Milliseconds 25}
        $result=Get-AxisSenderPostResult $operation
        Save-Value 'post.json' @{result=$result;json=$doc.Json}
    }catch{Save-Value 'post.json' @{error=$_.Exception.GetBaseException().GetType().Name;message=$_.Exception.GetBaseException().Message;
        certificate_rejection=(Test-AxisSenderCertificateRejection $_.Exception)}}
    finally{Close-AxisSenderPost $operation}
    exit
}
$time=[DateTimeOffset]::Parse('2026-11-29T09:15:12.345+11:00',[Globalization.CultureInfo]::InvariantCulture)
$full=New-AxisSenderPayload -Registration ' L19 MXB ' -Make 'Subaru' -Model 'WRX Sportswagon' -Colour 'Black' -Timestamp $time -ImagePath $Photo
[IO.File]::WriteAllBytes((Join-Path $Root 'full.json'),$full.Body)
$unicode=New-AxisSenderPayload -Registration 'ABC123' -Make ('Citro'+[char]0xeb+'n') -Model 'C4' -Colour 'Blue' -Timestamp $time
[IO.File]::WriteAllBytes((Join-Path $Root 'unicode.json'),$unicode.Body)
$second=New-AxisSenderPayload -Registration 'L19MXB' -Timestamp $time
[IO.File]::WriteAllBytes((Join-Path $Root 'second.json'),$second.Body)
$passage=New-AxisSenderPassage -Registration 'PAIR001' -Make 'Subaru' -Model 'WRX Sportswagon' -Colour 'Black' -Timestamp $time -ImagePath $Photo -Direction 'out' -VehicleView 'rear' -PacketCounter '1000' -CarId 'one-synthetic-passage'
[IO.File]::WriteAllBytes((Join-Path $Root 'passage-new.json'),$passage.Packets[0].Body)
[IO.File]::WriteAllBytes((Join-Path $Root 'passage-update.json'),$passage.Packets[1].Body)
$bad=Join-Path $Root 'bad.jpg';[IO.File]::WriteAllText($bad,'not a photo')
$large=Join-Path $Root 'large.jpg';$largeStream=[IO.File]::Create($large);$largeStream.SetLength(3MB+1);$largeStream.Dispose()
$rejected=@{}
foreach($case in 'plate','image','large','pixels','url','plaintext'){
    try{
        switch($case){
            plate{$null=New-AxisSenderPayload -Registration '!!!'}
            image{$null=Read-AxisSenderJpeg $bad}
            large{$null=Read-AxisSenderJpeg $large}
            pixels{$null=Read-AxisSenderJpeg (Join-Path $Root 'pixels.jpg')}
            url{$null=Get-AxisSenderUri 'https://user:secret@localhost:8766/api/axis/entry/events'}
            plaintext{$null=Start-AxisSenderPost 'http://127.0.0.1:1/api/axis/entry/events' $full ([pscredential]::new('qa',(ConvertTo-SecureString 'Synthetic password!' -AsPlainText -Force)))}
        }
        $rejected[$case]=$false
    }catch{$rejected[$case]=$true}
}
$samples=@(1..30|ForEach-Object{Get-AxisSenderRandomVehicle})
. (Join-Path $Examples 'Start-AxisSender.ps1') -NoShow
$window=New-AxisSenderWindow 'http://127.0.0.1:1/api/axis/entry/events'
try{
    $default=$window.Document.Registration
    Set-AxisSenderRandomFields
    $random=$window.Registration.Text
    $randomPreviewMatches=(($window.Preview.Text|ConvertFrom-Json).plateASCII-eq$random)
    $null=New-AxisSenderFormDocument
    $window.Registration.Text='EDIT999'
    $invalidated=$null-eq$window.Document
    $oldPreviewCleared=![bool]$window.Preview.Text
    # Random fields may already be Out/Rear. Build a known In/Front preview
    # before testing that a deliberate observation change invalidates it.
    $window.Direction.SelectedIndex=0;$window.VehicleView.SelectedIndex=0
    $rebuilt=New-AxisSenderFormDocument
    $gui=@{default=$default;random=$random;make=$window.Make.Text;model=$window.Model.Text;colour=$window.Colour.Text;
        now=$window.Now.Checked;password_masked=$window.Password.UseSystemPasswordChar;no_request=($null-eq$window.Operation);
        changed_preview_invalidated=$invalidated;old_preview_cleared=$oldPreviewCleared;
        random_preview_matches=$randomPreviewMatches;rebuilt_plate=$rebuilt.Registration}
    $gui.observation_before=@{direction=$window.Direction.SelectedIndex;view=$window.VehicleView.SelectedIndex;
        document_present=($null-ne$window.Document);passage_present=($null-ne$window.Passage)}
    $window.Direction.SelectedIndex=1;$window.VehicleView.SelectedIndex=1
    $gui.observation_after=@{direction=$window.Direction.SelectedIndex;view=$window.VehicleView.SelectedIndex}
    $gui.observation_invalidated=($null-eq$window.Document-and$null-eq$window.Passage)
    $null=New-AxisSenderFormDocument;$newJson=$window.Document.Json
    $window.PreviewPacket.SelectedIndex=1
    $updateJson=$window.Document.Json
    $gui.preview_new=($newJson|ConvertFrom-Json);$gui.preview_update=($updateJson|ConvertFrom-Json)
    $gui.preview_preserved_passage=($window.Passage.Packets[0].Json-eq$newJson-and$window.Passage.Packets[1].Json-eq$updateJson)
    $window.PreviewPacket.SelectedIndex=0
    $gui.preview_returns_original=($window.Document.Json-eq$newJson)
    $window.Registration.Text='!!!'
    $invalidRejected=$false;try{$null=New-AxisSenderFormDocument}catch{$invalidRejected=$true}
    $gui.invalid_preview_cleared=($invalidRejected-and$null-eq$window.Document-and![bool]$window.Preview.Text)
    $window.Registration.Text='EDIT999'
    $window.RandomImage.Checked=$true
    $imageDoc=New-AxisSenderFormDocument;$imagePath=$imageDoc.Image.Path
    $sameImage=New-AxisSenderFormDocument
    $window.RandomImageNeedsPick=$true
    $nextImage=New-AxisSenderFormDocument
    $randomImages=@{bank_count=@(Get-AxisSenderJpegFiles $window.ImageDirectory).Count;
        preview_kept=($imagePath-eq$sameImage.Image.Path);next_changed=($imagePath-ne$nextImage.Image.Path);
        wire_matches=([Convert]::ToBase64String([IO.File]::ReadAllBytes($imagePath))-eq$imageDoc.Event.ImageArray[0].BinaryImage);
        registration_unchanged=($imageDoc.Registration-eq'EDIT999');no_request=($null-eq$window.Operation)}
    $window.RandomImage.Checked=$false
    $randomImages.disabled_has_no_image=(!(New-AxisSenderFormDocument).Image)
    $custom=Join-Path $Root 'custom-images';$empty=Join-Path $Root 'empty-images'
    [void][IO.Directory]::CreateDirectory($custom);[void][IO.Directory]::CreateDirectory($empty)
    [IO.File]::Copy($Photo,(Join-Path $custom 'CUSTOM.JPG'))
    $window.ImageDirectory=$custom;$window.RandomImage.Checked=$true
    $customImage=New-AxisSenderFormDocument
    $randomImages.custom_folder=([IO.Path]::GetFileName($customImage.Image.Path)-eq'CUSTOM.JPG')
    $window.ImageDirectory=$empty;$window.RandomImageNeedsPick=$true
    $emptyRejected=$false;try{$null=New-AxisSenderFormDocument}catch{$emptyRejected=$true}
    $randomImages.empty_rejected=$emptyRejected;$randomImages.empty_cleared_document=($null-eq$window.Document)
}finally{$window.Timer.Stop();$window.Timer.Dispose();$window.Tips.Dispose();$window.Form.Dispose()}
$pairPath=Join-Path $Root 'PlateLog-Tester.json'
@{version=1;camera_id='platelog-tester';uri='https://localhost:8766/api/axis/platelog-tester/events';username='platelog-tester';password=('A'*43)} |
    ConvertTo-Json | Set-Content -LiteralPath $pairPath -Encoding UTF8
$pairing=Get-AxisSenderPairing $pairPath
$pairedWindow=New-AxisSenderWindow $pairing.Uri $pairing
try{
    $pairedCredential=Get-AxisSenderPairedCredential $pairing $pairing.Uri
    $otherRejected=$false
    try{$null=Get-AxisSenderPairedCredential $pairing 'https://other.invalid:8766/api/axis/platelog-tester/events'}catch{$otherRejected=$true}
    $pairedGui=@{username=$pairedCredential.UserName;credential_correct=($pairedCredential.GetNetworkCredential().Password-eq('A'*43));
        no_manual_credentials=($null-eq$pairedWindow.User.Parent-and$null-eq$pairedWindow.Password.Parent-and$null-eq$pairedWindow.Basic.Parent);
        no_secret_in_payload=(!$pairedWindow.Document.Json.Contains('A'*43));other_server_rejected=$otherRejected;
        no_request=($null-eq$pairedWindow.Operation);title=$pairedWindow.Form.Text}
}finally{$pairedWindow.Timer.Stop();$pairedWindow.Timer.Dispose();$pairedWindow.Tips.Dispose();$pairedWindow.Form.Dispose();$pairedCredential=$null}
. $Certificate
$certRoot=New-PlateLogOwnedDirectory (Join-Path $Root 'tls') (Get-PlateLogRuntimeSid 'S-1-5-19')
$cert=New-PlateLogSelfSignedCertificate $certRoot 'localhost' @('127.0.0.1') 1
Save-Value 'cases.json' @{rejected=$rejected;samples=$samples;gui=$gui;certificate=$cert;
    preview=(Get-AxisSenderPreview $full);wire_unchanged=$full.Json;timestamp=$time.ToUnixTimeMilliseconds();paired_gui=$pairedGui;random_images=$randomImages}
'''


@unittest.skipUnless(os.name == 'nt' and PS51.exists(), 'Windows PowerShell sender')
class AxisSenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='platelog sender test ')
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.driver = cls.root / 'driver.ps1'
        cls.driver.write_bytes(DRIVER.encode('ascii'))
        cls.photo = APP / 'platelog/fixtures/entry.jpg'
        from PIL import Image
        with Image.new('RGB', (4000, 3001), 'white') as large_dimensions:
            large_dimensions.save(cls.root / 'pixels.jpg', 'JPEG')
        cls.run_ps()
        cls.cases = json.loads((cls.root / 'cases.json').read_text())

    @classmethod
    def run_ps(cls, *extra, inherit_module_path=False):
        environment = dict(os.environ) if inherit_module_path else {k: v for k, v in os.environ.items() if k.casefold() != 'psmodulepath'}
        result = subprocess.run([str(PS51), '-NoProfile', '-STA', '-ExecutionPolicy', 'RemoteSigned', '-File', str(cls.driver),
                                 '-Examples', str(EXAMPLES), '-Certificate', str(CERTIFICATE), '-Root', str(cls.root), '-Photo', str(cls.photo), *extra],
                                capture_output=True, timeout=90, env=environment)
        if result.returncode:
            raise AssertionError((result.stdout + result.stderr).decode(errors='replace'))

    def test_payload_and_photo_survive_real_platelog_ingestion(self):
        body = (self.root / 'full.json').read_bytes()
        event = parse_event('application/json', body)
        self.assertEqual(event.plate, 'L19MXB')
        self.assertEqual(event.images, (self.photo.read_bytes(),))
        store = Store(self.root / 'ingest')
        saved = store.save('sender-test', event)
        detail = store.detail(saved['passage_id'])
        self.assertEqual((detail['make'], detail['model'], detail['colour']), ('Subaru', 'WRX Sportswagon', 'Black'))
        self.assertIn(b'"plateText":"\\u004C', body)

    def test_timestamp_unicode_and_optional_image(self):
        event = parse_event('application/json', (self.root / 'unicode.json').read_bytes())
        expected = int(datetime.fromisoformat('2026-11-29T09:15:12.345+11:00').timestamp() * 1000)
        self.assertEqual(event.capture_ms, expected)
        self.assertEqual(event.images, ())
        self.assertEqual(json.loads(event.metadata)['vehicle_info']['make'], 'Citroën')
        self.assertEqual(json.loads(event.metadata)['capture_ts'], str(expected) + '000000')

    def test_fresh_events_do_not_merge_and_preview_keeps_wire_image(self):
        first = parse_event('application/json', (self.root / 'full.json').read_bytes())
        second = parse_event('application/json', (self.root / 'second.json').read_bytes())
        self.assertNotEqual(first.runtime_id, second.runtime_id)
        store = Store(self.root / 'fresh')
        self.assertNotEqual(store.save('entry', first)['passage_id'], store.save('entry', second)['passage_id'])
        wire = json.loads(self.cases['wire_unchanged'])
        self.assertEqual(base64.b64decode(wire['ImageArray'][0]['BinaryImage']), self.photo.read_bytes())
        self.assertIn('base64 hidden', self.cases['preview'])

    def test_validation_and_random_vehicle_data(self):
        self.assertEqual(self.cases['rejected'], {key: True for key in ('plate', 'image', 'large', 'pixels', 'url', 'plaintext')})
        registrations = set()
        for sample in self.cases['samples']:
            self.assertRegex(sample['Registration'], r'^[A-Z]{3}\d{3}$')
            self.assertTrue(sample['Make'] and sample['Model'] and sample['Colour'])
            self.assertIn(sample['Direction'], {'in', 'out'})
            self.assertIn(sample['VehicleView'], {'front', 'rear'})
            registrations.add(sample['Registration'])
        self.assertGreater(len(registrations), 20)

    def test_gui_random_preview_and_editing_do_not_send(self):
        gui = self.cases['gui']
        self.assertEqual(gui['default'], 'L19MXB')
        self.assertRegex(gui['random'], r'^[A-Z]{3}\d{3}$')
        self.assertTrue(gui['now'] and gui['password_masked'] and gui['no_request'])
        self.assertTrue(gui['changed_preview_invalidated'])
        self.assertTrue(gui['old_preview_cleared'])
        self.assertTrue(gui['random_preview_matches'])
        self.assertTrue(gui['invalid_preview_cleared'])
        self.assertEqual(gui['rebuilt_plate'], 'EDIT999')

    def test_passage_packets_keep_one_identity_photo_and_independent_observations(self):
        first = parse_event('application/json', (self.root / 'passage-new.json').read_bytes())
        update = parse_event('application/json', (self.root / 'passage-update.json').read_bytes())
        wire_first = json.loads(first.metadata)
        wire_update = json.loads(update.metadata)
        self.assertEqual((first.state, update.state), ('new', 'update'))
        self.assertEqual((first.direction, update.direction), ('unknown', 'out'))
        self.assertEqual(first.runtime_id, update.runtime_id)
        for key in ('carID', 'plateASCII', 'profileID', 'roiID'):
            self.assertEqual(wire_first[key], wire_update[key])
        self.assertEqual(int(wire_update['packetCounter']), int(wire_first['packetCounter']) + 1)
        self.assertEqual(update.capture_ms, first.capture_ms + 100)
        self.assertEqual(first.images, (self.photo.read_bytes(),))
        self.assertEqual(update.images, ())
        self.assertEqual((wire_first['vehicle_info']['view'], wire_update['vehicle_info']['view']), ('rear', 'rear'))
        store = Store(self.root / 'passage-ingest')
        saved = store.save('sender-test', first)
        final = store.save('sender-test', update)
        self.assertEqual(saved['passage_id'], final['passage_id'])
        self.assertNotEqual(saved['packet_id'], final['packet_id'])
        self.assertEqual(len(store.passages('', 'sender-test', 10)), 1)
        detail = store.detail(final['passage_id'])
        self.assertEqual((detail['direction'], detail['vehicle_view']), ('out', 'rear'))
        self.assertEqual(len(detail['history']), 2)
        self.assertEqual(len(list(store.images.glob('*.jpg'))), 1)

    def test_gui_preview_selects_one_valid_wire_packet_without_building_another_passage(self):
        gui = self.cases['gui']
        for field in ('observation_invalidated', 'preview_preserved_passage', 'preview_returns_original'):
            self.assertTrue(gui[field], f"{field}: before={gui['observation_before']!r}; after={gui['observation_after']!r}")
        first, update = gui['preview_new'], gui['preview_update']
        self.assertEqual((first['carState'], update['carState']), ('new', 'update'))
        self.assertEqual(first['carID'], update['carID'])
        self.assertEqual(update['carMoveDirection'], 'out')
        self.assertEqual(update['vehicle_info']['view'], 'rear')
        self.assertEqual(update['ImageArray'], [])

    def test_paired_and_manual_send_credential_loading_with_inherited_module_path(self):
        self.run_ps('-CredentialProbe', inherit_module_path=True)
        result = json.loads((self.root / 'credential-probe.json').read_text())
        self.assertEqual(len(result['checks']), 2)
        for check in result['checks']:
            self.assertTrue(check['no_request'])
            self.assertIn('POST intercepted by the isolated credential test', check['status'])
            probe = check['probe']
            for field in ('called', 'password_correct', 'preview_matches', 'secret_excluded'):
                self.assertTrue(probe[field], (field, check))
            self.assertEqual(probe['registration'], 'INHERIT7')
            self.assertEqual(probe['username'], 'platelog-tester' if check['paired'] else 'manual-camera')

    def test_post_to_isolated_real_camera_receiver(self):
        import uvicorn
        from platelog.receiver import make_camera_receiver
        folder = self.root / 'live'
        store = Store(folder)
        store.save_camera('sender-test', 'none', '', '')
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(make_camera_receiver(folder, 'localhost'), log_level='critical'))
        worker = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(server.started)
            self.run_ps('-Post', '-Uri', f'http://127.0.0.1:{port}/api/axis/sender-test/events')
            result = json.loads((self.root / 'post.json').read_text())
            self.assertNotIn('error', result, result)
            self.assertTrue(result['result']['Accepted'])
            self.assertEqual(result['result']['Status'], 200)
            detail = store.detail(result['result']['Parsed']['passage_id'])
            self.assertEqual((detail['plate'], detail['make'], detail['model'], detail['colour']), ('PSGUI123', 'Subaru', 'WRX Sportswagon', 'Black'))
            self.assertEqual(len(list(store.images.glob('*.jpg'))), 1)
        finally:
            server.should_exit = True
            worker.join(10)
            listener.close()

    def test_paired_sender_needs_no_manual_credentials_and_cannot_send_them_elsewhere(self):
        result = self.cases['paired_gui']
        self.assertEqual(result['username'], 'platelog-tester')
        self.assertEqual(result['title'], 'PlateLog Tester')
        for field in ('credential_correct', 'no_manual_credentials', 'no_secret_in_payload', 'other_server_rejected', 'no_request'):
            self.assertTrue(result[field], field)

    def test_random_jpg_keeps_preview_matches_wire_and_supports_custom_folders(self):
        result = self.cases['random_images']
        self.assertEqual(result['bank_count'], 10)
        for field in ('preview_kept', 'next_changed', 'wire_matches', 'registration_unchanged', 'no_request',
                      'disabled_has_no_image', 'custom_folder', 'empty_rejected', 'empty_cleared_document'):
            self.assertTrue(result[field], field)

    def test_random_jpg_send_button_reaches_real_receiver_with_exact_file_bytes(self):
        import uvicorn
        from platelog.receiver import make_camera_receiver
        folder = self.root / 'random-live'
        store = Store(folder)
        store.save_camera('sender-test', 'none', '', '')
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(make_camera_receiver(folder, 'localhost'), log_level='critical'))
        worker = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(server.started)
            self.run_ps('-Post', '-RandomImagePost', '-Uri', f'http://127.0.0.1:{port}/api/axis/sender-test/events')
            result = json.loads((self.root / 'post.json').read_text())
            self.assertTrue(result['result']['Accepted'], result)
            detail = store.detail(result['result']['Parsed']['passage_id'])
            self.assertEqual(detail['plate'], 'PSGUI123')
            self.assertEqual(len(detail['history']), 2)
            self.assertEqual(len(store.passages('', 'sender-test', 10)), 1)
            image = EXAMPLES / 'VehicleImages' / result['image_name']
            self.assertEqual(store.image_path(detail['photo_id']).read_bytes(), image.read_bytes())
        finally:
            server.should_exit = True
            worker.join(10)
            listener.close()

    def test_redirect_is_not_followed(self):
        hits = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                hits.append(self.path)
                self.rfile.read(int(self.headers.get('Content-Length', 0)))
                self.send_response(302)
                self.send_header('Location', '/unexpected')
                self.end_headers()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            self.run_ps('-Post', '-Uri', f'http://127.0.0.1:{server.server_port}/api/axis/entry/events')
            result = json.loads((self.root / 'post.json').read_text())
            self.assertEqual(result['result']['Status'], 302)
            self.assertFalse(result['result']['Accepted'])
            self.assertEqual(hits, ['/api/axis/entry/events'])
        finally:
            server.shutdown(); server.server_close(); worker.join(5)

    def test_untrusted_https_is_rejected(self):
        hits = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                hits.append(self.path)
                self.send_response(200); self.end_headers()
            def log_message(self, *args):
                pass
        class QuietServer(ThreadingHTTPServer):
            def handle_error(self, *args):
                pass
        server = QuietServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cert = self.cases['certificate']
        context.load_cert_chain(cert['CertificatePath'], cert['PrivateKeyPath'])
        server.socket = context.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f'https://127.0.0.1:{server.server_port}/api/axis/entry/events'
            self.run_ps('-Post', '-WithCredentials', '-Uri', url)
            result = json.loads((self.root / 'post.json').read_text())
            self.assertIn('error', result)
            self.assertTrue(result['certificate_rejection'], result)
            self.run_ps('-Post', '-RandomImagePost', '-Uri', url)
            gui = json.loads((self.root / 'post.json').read_text())
            self.assertFalse(gui['result']['Accepted'], gui)
            self.assertIn('HTTPS certificate rejected. No packet was sent.', gui['result']['Parsed']['message'])
            self.assertEqual(hits, [])
        finally:
            server.shutdown(); server.server_close(); worker.join(5)


if __name__ == '__main__':
    unittest.main()
