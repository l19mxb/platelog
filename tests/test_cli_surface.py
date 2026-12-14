"""Supported commands stay separate from explicit source-checkout utilities."""

import builtins
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from platelog import __main__ as command
from platelog import runtime_policy
from platelog.credentials import INITIAL_ADMIN_PREFIX, password_verifier
from platelog.store import Store


class SupportedCommandTests(unittest.TestCase):
    def invoke(self, arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(command.sys, 'argv', ['platelog', *arguments]), \
             patch.object(command, 'run_preview') as run, patch.object(command, 'record_event') as event, \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = 0
            try:
                command.main()
            except SystemExit as error:
                code = error.code
        return code, stdout.getvalue() + stderr.getvalue(), run, event

    def test_default_help_lists_only_supported_operations_without_starting(self):
        code, text, run, event = self.invoke(['--help'])
        self.assertEqual(code, 0)
        self.assertIn('{run,admin-password,diagnostics,recovery-register,recovery-restore}', text)
        for name in ('demo', 'preview', 'simulate', 'serve', 'pilot'):
            self.assertNotRegex(text, rf'\b{name}\b')
        run.assert_not_called()
        event.assert_not_called()

    def test_run_help_has_no_development_or_initial_password_overrides(self):
        code, text, run, event = self.invoke(['run', '--help'])
        self.assertEqual(code, 0)
        self.assertIn('--camera-transport {off,https}', text)
        for option in ('--allow-initial-admin', '--no-demo', '--allow-http-admin', '--manage-web-port'):
            self.assertNotIn(option, text)
        run.assert_not_called()
        event.assert_not_called()

    def test_missing_or_invalid_command_never_starts_or_writes_launch_event(self):
        for arguments in ([], ['unknown'], ['run']):
            with self.subTest(arguments=arguments):
                code, _, run, event = self.invoke(arguments)
                self.assertEqual(code, 2)
                run.assert_not_called()
                event.assert_not_called()

    def test_fresh_import_and_help_do_not_import_seed_code_or_create_data(self):
        root = Path(__file__).resolve().parents[1]
        script = '''import contextlib, io, json, pathlib, sys
sys.path.insert(0, sys.argv[1])
from platelog import __main__ as command
sys.argv = ['platelog', '--help']
with contextlib.redirect_stdout(io.StringIO()):
    try:
        command.main()
    except SystemExit as error:
        assert error.code == 0
print(json.dumps({'seed_imported': any(name in sys.modules for name in
    ('platelog.simulator', 'platelog.development')), 'created_files': list(pathlib.Path('.').iterdir())}))
'''
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, '-c', script, str(root)], cwd=directory,
                                    text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'seed_imported': False, 'created_files': []})

    def test_only_explicit_development_commands_dispatch_to_optional_module(self):
        module = types.ModuleType('platelog.development')
        module.main = Mock()
        with patch.dict(sys.modules, {'platelog.development': module}):
            for name in ('demo', 'preview', 'serve', 'simulate'):
                with self.subTest(command=name):
                    module.main.reset_mock()
                    code, _, run, event = self.invoke([name, '--help'])
                    self.assertEqual(code, 0)
                    module.main.assert_called_once_with([name, '--help'])
                    run.assert_not_called()
                    event.assert_not_called()

    def test_missing_optional_development_module_gives_clear_error_without_starting(self):
        real_import = builtins.__import__

        def unavailable(name, *args, **kwargs):
            if name == 'development':
                raise ModuleNotFoundError("No module named 'platelog.development'", name='platelog.development')
            return real_import(name, *args, **kwargs)

        with patch('builtins.__import__', side_effect=unavailable):
            code, text, run, event = self.invoke(['preview', '--help'])
        self.assertEqual(code, 2)
        self.assertIn('available only in the source checkout', text)
        run.assert_not_called()
        event.assert_not_called()


class SupervisedCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.verifier = password_verifier('Synthetic configured administrator password!')

    def launch(self, *, production_marker=False, initial=False, extra=()):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.initialize_admin_password((INITIAL_ADMIN_PREFIX if initial else '') + self.verifier)
            if production_marker:
                store.set_setting('production_initialized', 'true', 'Synthetic production marker')
            arguments = ['platelog', 'pilot', '--allowed-host', 'platelog.example.internal', '--data-dir', directory,
                         '--tls-cert', 'certificate.pem', '--tls-key', 'key.pem', *extra]
            with patch.object(command.sys, 'argv', arguments), patch.object(command.ssl, 'SSLContext'), \
                 patch.object(command, 'run_preview') as run, patch.object(command, 'record_event'), \
                 patch.object(runtime_policy, 'validate_production_runtime') as runtime, \
                 contextlib.redirect_stderr(io.StringIO()):
                code = 0
                try:
                    command.main()
                except SystemExit as error:
                    code = error.code
                return code, run, runtime

    def test_unmarked_legacy_supervisor_still_starts_without_development_module(self):
        code, run, runtime = self.launch()
        self.assertEqual(code, 0)
        self.assertFalse(run.call_args.args[0].production)
        self.assertEqual(run.call_args.args[0].command, 'run')
        runtime.assert_not_called()

    def test_marked_legacy_launch_uses_production_policy(self):
        code, run, runtime = self.launch(production_marker=True)
        self.assertEqual(code, 0)
        self.assertTrue(run.call_args.args[0].production)
        runtime.assert_called_once()

    def test_marked_legacy_launch_cannot_restore_http_or_initial_password_override(self):
        for initial, extra in ((False, ('--camera-transport', 'http')),
                               (True, ('--allow-initial-admin',))):
            with self.subTest(initial=initial):
                code, run, _ = self.launch(production_marker=True, initial=initial, extra=extra)
                self.assertEqual(code, 2)
                run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
