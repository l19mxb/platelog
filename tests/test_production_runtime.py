import contextlib
import asyncio
import io
import tempfile
import unittest
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from platelog import __main__ as command
from platelog import runtime_policy
from platelog.credentials import INITIAL_ADMIN_PREFIX, password_verifier
from platelog.store import Store


class RuntimePolicyTests(unittest.TestCase):
    def test_unc_data_is_rejected_without_touching_the_share(self):
        for path in (r"\\fileserver\share\database", "//fileserver/share/database"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "local fixed volume"):
                runtime_policy.validate_local_data_path(path)

    def test_windows_remote_and_removable_data_volumes_are_rejected(self):
        if os.name != "nt":
            return
        import ctypes
        for kind in (0, 1, 2, 4, 5, 6):
            with self.subTest(drive_type=kind), patch.object(ctypes.windll.kernel32, "GetDriveTypeW", return_value=kind), \
                 self.assertRaisesRegex(ValueError, "local fixed volume"):
                runtime_policy.validate_local_data_path(r"Z:\PlateLog\data")
        with patch.object(ctypes.windll.kernel32, "GetDriveTypeW", return_value=3):
            runtime_policy.validate_local_data_path(r"D:\PlateLog\data")

    def test_approved_runtime_is_reported(self):
        with patch.object(runtime_policy.platform, "python_implementation", return_value="CPython"), \
             patch.object(runtime_policy.platform, "python_version", return_value="3.15.3"), \
             patch.object(runtime_policy.struct, "calcsize", return_value=8), \
             patch.object(runtime_policy.sys, "version_info", (3, 15, 3)), \
             patch.object(runtime_policy.sqlite3, "sqlite_version_info", (3, 53, 4)), \
             patch.object(runtime_policy.ssl, "OPENSSL_VERSION_INFO", (3, 5, 0, 10, 0)), \
             patch.object(runtime_policy.ssl, "OPENSSL_VERSION", "OpenSSL 3.5.10 1 Dec 2026"), \
             patch.object(runtime_policy.ssl, "OPENSSL_VERSION_NUMBER", 0x305000A0):
            self.assertEqual(runtime_policy.validate_production_runtime()["python"], "3.15.3")

    def test_old_python_sqlite_and_openssl_are_rejected(self):
        for target, attribute, value in ((runtime_policy.sys, "version_info", (3, 15, 2)),
                (runtime_policy.sqlite3, "sqlite_version_info", (3, 53, 3)),
                (runtime_policy.ssl, "OPENSSL_VERSION_NUMBER", 0x30500090)):
            with self.subTest(attribute=attribute), \
                 patch.object(runtime_policy.platform, "python_implementation", return_value="CPython"), \
                 patch.object(runtime_policy.struct, "calcsize", return_value=8), \
                 patch.object(runtime_policy.sys, "version_info", (3, 15, 3)), \
                 patch.object(runtime_policy.sqlite3, "sqlite_version_info", (3, 53, 4)), \
                 patch.object(runtime_policy.ssl, "OPENSSL_VERSION", "OpenSSL 3.5.10 1 Dec 2026"), \
                 patch.object(runtime_policy.ssl, "OPENSSL_VERSION_NUMBER", 0x305000A0), \
                 patch.object(target, attribute, value), self.assertRaises(ValueError):
                runtime_policy.validate_production_runtime()

    def test_32_bit_runtime_is_rejected(self):
        with patch.object(runtime_policy.struct, "calcsize", return_value=4), self.assertRaisesRegex(ValueError, "64-bit"):
            runtime_policy.validate_production_runtime()


class ProductionLaunchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.verifier = password_verifier("Configured production password!")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.data = Path(self.temporary.name) / "data"

    def launch(self, extra=(), *, verifier=None):
        if verifier:
            Store(self.data).initialize_admin_password(verifier)
        args = ["platelog", "run", "--allowed-host", "platelog.example.internal", "--data-dir", str(self.data),
                "--tls-cert", "certificate.pem", "--tls-key", "key.pem", *extra]
        with patch.object(command.sys, "argv", args), patch.object(command.ssl, "SSLContext"), \
             patch.object(runtime_policy, "validate_production_runtime") as runtime, \
             patch.object(command, "run_preview") as run, patch.object(command, "record_event"), \
             contextlib.redirect_stderr(io.StringIO()):
            code = 0
            try:
                command.main()
            except SystemExit as error:
                code = error.code
            return code, run, runtime

    def test_normal_run_selects_production_boundary_and_approved_runtime_check(self):
        code, run, runtime = self.launch(verifier=self.verifier)
        self.assertEqual(code, 0)
        runtime.assert_called_once()
        self.assertTrue(run.call_args.args[0].production)
        self.assertEqual(run.call_args.args[0].port, 443)
        self.assertEqual(run.call_args.args[0].camera_transport, "off")

    def test_missing_and_one_time_admin_are_rejected(self):
        for verifier in (None, INITIAL_ADMIN_PREFIX + self.verifier):
            with self.subTest(initial=bool(verifier)):
                code, run, _ = self.launch(verifier=verifier)
                self.assertEqual(code, 2)
                run.assert_not_called()

    def test_http_camera_initial_admin_override_wildcard_and_shared_ports_are_rejected(self):
        for extra in (("--camera-transport", "http"), ("--allow-initial-admin",),
                      ("--allowed-host", "*"), ("--camera-transport", "https", "--camera-port", "443")):
            with self.subTest(extra=extra):
                code, run, _ = self.launch(extra, verifier=self.verifier)
                self.assertEqual(code, 2)
                run.assert_not_called()


class ListenerSupervisionTests(unittest.TestCase):
    def test_unexpected_exit_of_either_listener_stops_sibling_and_fails_launch(self):
        class Listener:
            def __init__(self, ends):
                self.ends = ends
                self.should_exit = False
                self.finished = False
                self.started = True

            async def serve(self, **kwargs):
                if not self.ends:
                    while not self.should_exit:
                        await asyncio.sleep(0.001)
                self.finished = True

        for camera_ends in (False, True):
            with self.subTest(camera_ends=camera_ends):
                staff, camera = Listener(not camera_ends), Listener(camera_ends)
                args = SimpleNamespace(command="run", production=True, data_dir=Path("unused"),
                    manage_web_port=False, port=443, camera_port=8766, camera_transport="https",
                    host="127.0.0.1", allowed_host="platelog.example.internal", staff_alias=[],
                    timezone="UTC", tls_cert=Path("cert.pem"), tls_key=Path("key.pem"), allow_http_admin=False)
                # Replace only this module's socket reference. Patching the
                # shared socket.socket class would also break Windows asyncio.
                with patch.object(command, "socket"), patch.object(command.uvicorn, "Config") as config, \
                     patch.object(command.uvicorn, "Server", return_value=staff), \
                     patch.object(command, "CameraServer", return_value=camera), \
                     patch.object(command, "make_camera_receiver"), patch.object(command, "attach_server_error_logging"), \
                     patch("platelog.preview.make_preview"), \
                     self.assertRaisesRegex(RuntimeError, "without a shutdown request"):
                    command.run_preview(args, args.data_dir, ZoneInfo("UTC"))
                self.assertTrue(staff.should_exit and camera.should_exit)
                self.assertTrue(staff.finished and camera.finished)
                self.assertEqual(sorted(call.kwargs["limit_concurrency"] for call in config.call_args_list), [16, 64])

    def test_failed_staff_startup_is_nonzero_even_if_server_requests_exit(self):
        class FailedListener:
            started = False
            should_exit = True

            async def serve(self, **kwargs):
                return

        args = SimpleNamespace(command="run", production=True, data_dir=Path("unused"),
            manage_web_port=False, port=443, camera_port=8766, camera_transport="off",
            host="127.0.0.1", allowed_host="platelog.example.internal", staff_alias=[],
            timezone="UTC", tls_cert=Path("cert.pem"), tls_key=Path("key.pem"), allow_http_admin=False)
        with patch.object(command, "socket"), patch.object(command.uvicorn, "Config"), \
             patch.object(command.uvicorn, "Server", return_value=FailedListener()), \
             patch.object(command, "attach_server_error_logging"), patch("platelog.preview.make_preview"), \
             self.assertRaisesRegex(RuntimeError, "did not start successfully"):
            command.run_preview(args, args.data_dir, ZoneInfo("UTC"))


if __name__ == "__main__":
    unittest.main()
