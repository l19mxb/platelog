"""Production Windows deployment contracts; no actual task/service/network changes."""
import importlib.util
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from platelog.credentials import password_matches, password_verifier
from platelog.store import Store

APP=Path(__file__).resolve().parents[1]
SOURCE=APP/'deploy/windows-server'
PACKAGE=SOURCE if SOURCE.is_dir() else APP.parent
BOOTSTRAP=(SOURCE/'bootstrap_admin.py') if SOURCE.is_dir() else PACKAGE/'setup/bootstrap_admin.py'
PS51=Path(os.environ.get('SystemRoot','C:/Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'

class WindowsServerDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='platelog-production-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)

    def bootstrap(self,data,password=None,extra=()):
        args=[sys.executable,'-I','-B',str(BOOTSTRAP),'--app-dir',str(APP),'--data-dir',str(data),*extra]
        payload=json.dumps({'password':password}).encode() if password is not None else b''
        return subprocess.run(args,input=payload,capture_output=True,timeout=35)

    def test_strong_fresh_admin_requires_staff_signin(self):
        data=self.root/'data';password='correct horse lantern battery 2026!'
        result=self.bootstrap(data,password)
        self.assertEqual(result.returncode,0,result.stderr.decode())
        self.assertTrue(json.loads(result.stdout)['staff_sign_in_required'])
        store=Store(data)
        self.assertTrue(password_matches(password,store.setting('admin_password')))
        self.assertTrue(store.register_access()['required'])
        self.assertFalse(store.register_access()['verifier'])

    def test_empty_and_weak_passwords_leave_no_database(self):
        for index,password in enumerate(('', 'admin', '112233')):
            with self.subTest(password=password):
                data=self.root/str(index)
                result=self.bootstrap(data,password)
                self.assertNotEqual(result.returncode,0)
                self.assertFalse((data/'platelog.sqlite3').exists())

    def test_initial_mode_argument_is_rejected(self):
        data=self.root/'initial'
        result=self.bootstrap(data,extra=('--initial-admin',))
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b'unrecognized arguments',result.stderr)
        self.assertFalse(data.exists())

    def test_missing_input_is_rejected_without_data(self):
        data=self.root/'missing'
        self.assertNotEqual(self.bootstrap(data).returncode,0)
        self.assertFalse(data.exists())

    def test_existing_configured_database_is_not_changed(self):
        data=self.root/'existing';store=Store(data)
        original=password_verifier('preserved synthetic passphrase')
        store.initialize_admin_password(original)
        path=data/'platelog.sqlite3';before=path.read_bytes()
        result=self.bootstrap(data,'another strong synthetic passphrase')
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(store.setting('admin_password'),original)

    def test_existing_database_sidecar_is_not_changed(self):
        data=self.root/'sidecar';data.mkdir()
        sidecar=data/'platelog.sqlite3-wal';sidecar.write_bytes(b'synthetic-existing-sidecar')
        result=self.bootstrap(data,'another strong synthetic passphrase')
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(sidecar.read_bytes(),b'synthetic-existing-sidecar')
        self.assertFalse((data/'platelog.sqlite3').exists())

    def test_production_runtime_policy_is_used(self):
        result=subprocess.run([sys.executable,'-I','-B',str(BOOTSTRAP),'--check-runtime','--app-dir',str(APP)],capture_output=True,timeout=20)
        if sys.platform=='win32' and sys.version_info[:3]==(3,15,3):
            self.assertEqual(result.returncode,0,result.stderr.decode())
            self.assertEqual(json.loads(result.stdout)['python'],'3.15.3')
        else:
            self.assertNotEqual(result.returncode,0)
            self.assertIn(b'Production runtime validation failed',result.stderr)

    def test_invalid_timezone_is_rejected(self):
        # The standalone validator can be isolated from the actual interpreter
        # policy to test timezone handling without claiming runtime acceptance.
        policy=self.root/'app/platelog/runtime_policy.py';policy.parent.mkdir(parents=True)
        policy.write_text('def validate_production_runtime(): return {"python":"synthetic"}\n')
        result=subprocess.run([sys.executable,'-I','-B',str(BOOTSTRAP),'--check-runtime','--app-dir',str(self.root/'app'),'--timezone','Not/A_Real_Zone'],capture_output=True,timeout=20)
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b'Production runtime validation failed',result.stderr)

    @unittest.skipUnless(os.name=='nt' and PS51.is_file(),'Windows restore preflight')
    def test_missing_existing_restore_runtime_rejected_before_target_creation(self):
        backup=self.root/'synthetic-backup.zip';backup.write_bytes(b'synthetic; never extracted')
        source=(PACKAGE/'Restore-PlateLog.ps1').read_text(encoding='utf-8-sig')
        script=self.root/'Restore.ps1';script.write_text(source.replace('#Requires -RunAsAdministrator',''))
        target=self.root/'must-not-create'
        result=subprocess.run([str(PS51),'-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',str(script),
            '-BackupPath',str(backup),'-BackupSHA256',hashlib.sha256(backup.read_bytes()).hexdigest(),
            '-TargetDirectory',str(target),'-PythonPath',str(self.root/'missing/python.exe')],capture_output=True,timeout=20)
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b'existing Python executable is missing',result.stderr)
        self.assertFalse(target.exists())

    @unittest.skipUnless(os.name=='nt' and PS51.is_file(),'Windows restore runtime binding')
    def test_restore_rejects_nonfixed_target_before_filesystem_probes(self):
        source=(PACKAGE/'Restore-PlateLog.ps1').read_text(encoding='utf-8-sig')
        start=source.index("if (![IO.Path]::IsPathRooted($TargetDirectory))")
        end=source.index('$backup = Safe-Path $BackupPath',start)
        block=source[start:end].replace('[IO.DriveInfo]::new($targetRoot).DriveType','[IO.DriveType]::$SyntheticType')
        preamble="param([string]$TargetDirectory,[string]$SyntheticType);$ErrorActionPreference='Stop';function Safe-Path($Value){throw 'Filesystem probe reached'}\n"
        script=self.root/'target-volume.ps1';script.write_text(preamble+block)
        for kind in ('Network','Removable','Fixed'):
            with self.subTest(kind=kind):
                target=self.root/('not-created-'+kind)
                result=subprocess.run([str(PS51),'-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',str(script),
                    '-TargetDirectory',str(target),'-SyntheticType',kind],capture_output=True,timeout=15)
                self.assertNotEqual(result.returncode,0)
                expected=b'Filesystem probe reached' if kind=='Fixed' else b'fixed local volume'
                self.assertIn(expected,result.stderr)
                if kind!='Fixed':self.assertNotIn(b'Filesystem probe reached',result.stderr)
                self.assertFalse(target.exists())

    @unittest.skipUnless(os.name=='nt' and PS51.is_file(),'Windows restore runtime binding')
    def test_existing_restore_runtime_mismatch_rejected_before_venv(self):
        package=self.root/'restore-package';(package/'setup').mkdir(parents=True)
        (package/'setup/bootstrap_admin.py').write_text("import json;print(json.dumps({'python':'3.15.2'}))\n")
        source=(PACKAGE/'Restore-PlateLog.ps1').read_text(encoding='utf-8-sig')
        start=source.index("$runtime = Join-Path $target 'python'")
        end=source.index('& $python -I -B -m venv',start)
        # Exercise the exact pre-venv selection block with a synthetic reported
        # mismatch. The installer branch is never entered by this fixture.
        preamble="param([string]$Provided,[string]$Package,[string]$Target);$ErrorActionPreference='Stop';$PythonPath=$Provided;$providedPython=$Provided;$revision=[pscustomobject]@{python_reference='3.15.3'}\n"
        script=self.root/'runtime-binding.ps1';script.write_text(preamble+source[start:end])
        target=self.root/'unpublished'
        result=subprocess.run([str(PS51),'-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',str(script),
            '-Provided',sys.executable,'-Package',str(package),'-Target',str(target)],capture_output=True,timeout=20)
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b'does not match the backup package reference',result.stderr)
        self.assertFalse(target.exists())

    @unittest.skipUnless(os.name=='nt' and PS51.is_file(),'Windows restore media compatibility')
    def test_restore_media_names_follow_package_runtime_reference(self):
        source=(PACKAGE/'Restore-PlateLog.ps1').read_text(encoding='utf-8-sig')
        start=source.index("if (!$packageReference.PSObject.Properties['python_reference']")
        end=source.index('Expand-Archive -LiteralPath $packageZip',start)
        preamble="param([string]$Media,[string]$Reference);$ErrorActionPreference='Stop';$packageZip=Join-Path $Media 'PlateLog-Windows-Offline.zip';$packageReference=if($Reference){[pscustomobject]@{python_reference=$Reference}}else{[pscustomobject]@{}}\n"
        script=self.root/'media-names.ps1';script.write_text(preamble+source[start:end])
        for index,reference in enumerate(('3.15.3','3.15.2','')):
            with self.subTest(reference=reference):
                media=self.root/str(index);media.mkdir();(media/'PlateLog-Windows-Offline.zip').write_bytes(b'synthetic-package')
                result=subprocess.run([str(PS51),'-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',str(script),
                    '-Media',str(media),'-Reference',reference],capture_output=True,timeout=15)
                self.assertEqual(result.returncode,0,result.stderr.decode(errors='replace'))
                name='PlateLog-Windows-Offline.zip' if reference=='3.15.3' else 'PlateLog-IT-Pilot.zip'
                self.assertEqual((media/name).read_bytes(),b'synthetic-package')
                self.assertEqual(len(list(media.iterdir())),1)

    def launch_fixture(self):
        package=self.root/'launch';(package/'setup').mkdir(parents=True);(package/'config').mkdir();(package/'data').mkdir()
        helper_root=SOURCE if SOURCE.is_dir() else PACKAGE/'setup'
        (package/'Start-PlateLog.ps1').write_bytes((PACKAGE/'Start-PlateLog.ps1').read_bytes())
        helpers=(helper_root/'CertificateSetup.ps1').read_text(encoding='utf-8-sig')
        # Isolate the configured-identity gate from already separately tested
        # runtime/certificate validation. No production switch bypasses it.
        helpers+='\nfunction Test-PlateLogCertificate { param($a,$b,$c,$d,$e,$f) [pscustomobject]@{result="Passed"} }\n'
        (package/'setup/CertificateSetup.ps1').write_text(helpers)
        (package/'setup/bootstrap_admin.py').write_text("import json; print(json.dumps({'result':'Passed'}))\n")
        result=subprocess.run([sys.executable,'-I','-B','-m','venv','--without-pip',str(package/'.venv')],capture_output=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stderr.decode())
        (package/'data/platelog.sqlite3').write_bytes(b'')
        settings={'SchemaVersion':1,'PackageDirectory':str(package),'ConfigurationDirectory':str(package/'config'),'DataDirectory':str(package/'data'),
            'SiteName':'test.example.internal','ListenAddress':'127.0.0.1','StaffPort':24443,'CameraPort':28766,'Timezone':'Australia/Sydney','CameraTransport':'off','StaffAliases':[],'RuntimeSid':'S-1-5-19'}
        path=package/'config/installation.json';path.write_text(json.dumps(settings))
        (package/'config/certificate.json').write_text(json.dumps({'SchemaVersion':1,'ServerName':settings['SiteName'],'CertificatePath':'synthetic','PrivateKeyPath':'synthetic','TrustBundlePath':''}))
        (package/'app/platelog').mkdir(parents=True)
        (package/'app/platelog/__init__.py').write_text('')
        (package/'app/platelog/__main__.py').write_text('from pathlib import Path;Path('+repr(str(package/'unexpected-start'))+').write_text("started")\n')
        return package,path

    @unittest.skipUnless(os.name=='nt' and PS51.is_file(),'Windows launcher identity gate')
    def test_verify_only_does_not_start_application(self):
        package,path=self.launch_fixture()
        result=subprocess.run([str(PS51),'-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',str(package/'Start-PlateLog.ps1'),'-SettingsPath',str(path),'-VerifyOnly'],capture_output=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stderr.decode(errors='replace'))
        self.assertIn(b'Verified',result.stdout)
        self.assertFalse((package/'unexpected-start').exists())

    @unittest.skipUnless(os.name=='nt' and PS51.is_file(),'Windows launcher identity gate')
    def test_normal_start_rejects_wrong_runtime_identity_before_application(self):
        package,path=self.launch_fixture()
        result=subprocess.run([str(PS51),'-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',str(package/'Start-PlateLog.ps1'),'-SettingsPath',str(path)],capture_output=True,timeout=30)
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b'configured runtime account',result.stderr)
        self.assertFalse((package/'unexpected-start').exists())

    @unittest.skipUnless(os.name=='nt' and PS51.is_file(),'Windows Task Scheduler uses PowerShell 5.1')
    def test_task_registration_and_ownership_with_mocked_windows_actions(self):
        runner=APP/'tests/windows_server_cases.ps1'
        environment={k:v for k,v in os.environ.items() if k.casefold()!='psmodulepath'}
        result=subprocess.run([str(PS51),'-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',str(runner),'-Source',str(PACKAGE),'-Root',str(self.root)],capture_output=True,timeout=45,env=environment)
        self.assertEqual(result.returncode,0,result.stderr.decode(errors='replace'))
        value=json.loads(result.stdout.decode('utf-8-sig').strip().splitlines()[-1])
        self.assertEqual(value['Cases'],11)
        self.assertEqual(value['RealTaskOrServiceActions'],0)

if __name__=='__main__':unittest.main()
