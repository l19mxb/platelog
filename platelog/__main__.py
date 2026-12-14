"""PlateLog server, recovery and administration commands."""

import argparse
import asyncio
import getpass
import ipaddress
import json
import os
import socket
import ssl
import sys
from contextlib import nullcontext
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import uvicorn

from .receiver import DEFAULT_CAMERA_PORT, make_camera_receiver
from .diagnostics import attach_server_error_logging, record_event, main as diagnostics_main


class CameraServer(uvicorn.Server):
    def capture_signals(self):
        # The staff server owns process signals for both listeners.
        return nullcontext()


def ipv4_bind_address(value: str) -> str:
    try:
        return str(ipaddress.IPv4Address(value))
    except ipaddress.AddressValueError as exc:
        raise argparse.ArgumentTypeError("Enter an IPv4 bind address.") from exc


def run_preview(args, data_dir: Path, display_zone: ZoneInfo) -> None:
    from .preview import make_preview
    from .store import Store

    pilot = args.command in {"run", "pilot"}
    production = bool(getattr(args, "production", False))
    recovery_hold = bool(getattr(args, "recovery_hold", False))
    recovery_config = getattr(args, "recovery_config", None)
    recovery_error = None
    if recovery_config is not None:
        from .recovery import RecoveryError, load_profile
        try:
            registered = load_profile(recovery_config, data_dir=data_dir, launch={
                "host": args.host, "allowed_host": args.allowed_host, "staff_aliases": args.staff_alias,
                "timezone": args.timezone, "staff_port": args.port,
                "camera_transport": args.camera_transport, "camera_port": args.camera_port})
            assets = {asset.role: asset.path for asset in registered.assets}
            if (Path(args.tls_cert).resolve() != assets["tls_certificate"]
                    or Path(args.tls_key).resolve() != assets["tls_private_key"]):
                raise RecoveryError("Recovery registration does not match this launch's TLS files.")
            recovery_config = registered
        except RecoveryError as error:
            recovery_config = None
            recovery_error = str(error)
            print("PlateLog full backup unavailable: " + recovery_error, file=sys.stderr)
    store = Store(data_dir) if args.manage_web_port else None
    web_port = args.port
    camera_port = args.camera_port if args.data_dir and args.camera_transport != "off" and not recovery_hold else None
    restarting = False
    web_socket = None
    camera_socket = None

    def bind_port(requested: int) -> socket.socket:
        sock = socket.socket()
        try:
            if os.name == "nt" and pilot:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            elif os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((args.host, requested))
        except OSError:
            sock.close()
            raise
        return sock

    def reserve_port(requested: int, setting: str, label: str) -> socket.socket:
        reserved = bind_port(requested)
        try:
            store.set_setting(setting, str(requested), f"{label} port changed to {requested}")
        except BaseException:
            reserved.close()
            raise
        return reserved

    def change_web_port(requested: int) -> None:
        nonlocal web_port, web_socket
        web_socket = reserve_port(requested, "web_port", "Web")
        web_port = requested

    def change_camera_port(requested: int) -> None:
        nonlocal camera_port, camera_socket
        camera_socket = reserve_port(requested, "camera_port", "Camera POST")
        camera_port = requested

    def request_restart() -> None:
        nonlocal restarting
        restarting = True
        server.should_exit = True

    def config(app, port: int, *, tls: bool, camera: bool = False) -> uvicorn.Config:
        configured = uvicorn.Config(
            app, host=args.host, port=port, proxy_headers=False, access_log=False, timeout_graceful_shutdown=15,
            ssl_certfile=str(args.tls_cert) if tls else None,
            ssl_keyfile=str(args.tls_key) if tls else None,
            limit_concurrency=16 if camera else 64, backlog=64, timeout_keep_alive=5,
        )
        attach_server_error_logging(data_dir)
        return configured

    async def serve_both(browser_socket: socket.socket | None, intake_socket: socket.socket | None):
        browser_sockets = [browser_socket] if browser_socket is not None else None
        if intake_socket is None:
            await server.serve(sockets=browser_sockets)
            if not server.started:
                raise RuntimeError("Staff HTTPS listener did not start successfully")
            if not server.should_exit:
                raise RuntimeError("Staff HTTPS listener stopped without a shutdown request")
            return
        receiver = CameraServer(config(make_camera_receiver(data_dir, args.allowed_host, production=production), camera_port,
                                       tls=bool(args.tls_cert) and args.camera_transport != "http", camera=True))
        camera_task = asyncio.create_task(receiver.serve(sockets=[intake_socket]))
        staff_task = asyncio.create_task(server.serve(sockets=browser_sockets))
        try:
            done, _ = await asyncio.wait((staff_task, camera_task), return_when=asyncio.FIRST_COMPLETED)
            unexpected_exit = not server.should_exit and not receiver.should_exit
            failed_start = not server.started or not receiver.started
        finally:
            server.should_exit = True
            receiver.should_exit = True
            results = await asyncio.gather(staff_task, camera_task, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise RuntimeError("A PlateLog HTTPS listener stopped unexpectedly") from result
        if failed_start:
            raise RuntimeError("Both PlateLog HTTPS listeners must start successfully")
        if unexpected_exit:
            raise RuntimeError("A PlateLog HTTPS listener stopped without a shutdown request")

    saved_web = store.setting("web_port") if store else None
    if saved_web is not None and int(saved_web) != web_port:
        try:
            web_socket = bind_port(int(saved_web))
        except OSError as exc:
            record_event(data_dir, "listener.unavailable", "service", level="warning", error=exc, staff_port=int(saved_web))
            print(f"PlateLog: saved web port {saved_web} is unavailable ({exc}). Using port {web_port}.", file=sys.stderr)
            store.set_setting("web_port", str(web_port), f"Web port restored to {web_port} because port {saved_web} was unavailable")
        else:
            web_port = int(saved_web)
    saved_camera = store.setting("camera_port") if store else None
    if saved_camera is not None:
        camera_port = int(saved_camera)
    try:
        while True:
            restarting = False
            if pilot:
                try:
                    web_socket = bind_port(web_port)
                except OSError as exc:
                    raise RuntimeError(f"Unable to bind the staff HTTPS port {web_port}: {exc}") from exc
            if camera_port is not None and camera_socket is None:
                if camera_port == web_port:
                    print(f"PlateLog: camera POST port {camera_port} matches the web port.", file=sys.stderr)
                else:
                    try:
                        camera_socket = bind_port(camera_port)
                    except OSError as exc:
                        record_event(data_dir, "listener.unavailable", "camera", level="error", error=exc, camera_port=camera_port)
                        if pilot:
                            raise RuntimeError(f"Unable to bind the camera POST port {camera_port}: {exc}") from exc
                        print(f"PlateLog: camera POST port {camera_port} is unavailable ({exc}).", file=sys.stderr)
            app = make_preview(data_dir, args.allowed_host, display_zone, persistent=bool(args.data_dir),
                               allow_http_admin=args.allow_http_admin, restart=None if pilot else request_restart,
                               web_port=web_port,
                               change_web_port=change_web_port if store else None,
                               camera_port=camera_port, camera_online=camera_socket is not None,
                               change_camera_port=change_camera_port if store else None,
                               pilot_camera_transport=args.camera_transport if pilot else None,
                               staff_aliases=tuple(args.staff_alias), recovery_config=recovery_config,
                               recovery_hold=recovery_hold, recovery_error=recovery_error,
                               production=production)
            server = uvicorn.Server(config(app, web_port, tls=bool(args.tls_cert)))
            with (web_socket or nullcontext()) as browser_socket, (camera_socket or nullcontext()) as intake_socket:
                web_socket = camera_socket = None
                asyncio.run(serve_both(browser_socket, intake_socket))
            if not restarting:
                return
    finally:
        for listener in (web_socket, camera_socket):
            if listener is not None:
                listener.close()


def main() -> None:
    arguments = sys.argv[1:]
    if arguments and arguments[0] in {"demo", "preview", "serve", "simulate"}:
        # Developer utilities are absent from the supported deployment package.
        # Import them only when a source-checkout user explicitly requests one.
        try:
            from .development import main as development_main
        except ModuleNotFoundError as error:
            if error.name != "platelog.development":
                raise
            argparse.ArgumentParser(prog="platelog").error(
                "Development commands are available only in the source checkout.")
        development_main(arguments)
        return
    legacy_launch = bool(arguments and arguments[0] == "pilot")
    if legacy_launch:
        # Existing supervised installations and retained recovery media keep
        # their command compatible. New deployments use the supported run mode.
        arguments = ["run", *arguments[1:]]
    parser = argparse.ArgumentParser(description="Run the PlateLog register and Axis event receiver")
    commands = parser.add_subparsers(dest="command", required=True)
    pilot = commands.add_parser("run", help="Run PlateLog over HTTPS (default TCP 443)")
    pilot.add_argument("--host", default="0.0.0.0", type=ipv4_bind_address,
                       help="IPv4 bind address (default 0.0.0.0)")
    pilot.add_argument("--allowed-host", required=True, help="DNS name or IPv4 address used by staff and cameras")
    pilot.add_argument("--timezone", default="Australia/Sydney", help="IANA time zone used in the register")
    pilot.add_argument("--data-dir", type=Path, required=True, help="Persistent application data and settings")
    pilot.add_argument("--camera-transport", choices=("off", "https", "http") if legacy_launch else ("off", "https"), default="off",
                       help="Transport for the separate Axis POST listener (default off)")
    pilot.add_argument("--recovery-config", type=Path, help="Explicit read-only full-backup installation registration")
    pilot.add_argument("--recovery-hold", action="store_true",
                       help="Staff access only; disable camera intake and background jobs until recovery acceptance")
    if legacy_launch:
        pilot.add_argument("--allow-initial-admin", action="store_true",
                           help="Permit the previously configured one-time administrator setup")
    pilot.set_defaults(allow_http_admin=False, manage_web_port=False, production=not legacy_launch,
                       allow_initial_admin=False)
    for server in (pilot,):
        server.add_argument("--staff-alias", action="append", default=[], metavar="HOST",
                            help="Additional exact DNS name or IPv4 address for staff access only (repeatable)")
        server.add_argument("--camera-port", type=int, choices=range(1, 65536), default=DEFAULT_CAMERA_PORT,
                            metavar="PORT", help="TCP port for the dedicated camera receiver (default 8766)")
        server.add_argument("--tls-cert", type=Path, required=server is pilot, help="PEM certificate for HTTPS")
        server.add_argument("--tls-key", type=Path, required=server is pilot, help="PEM private key for HTTPS")
    password = commands.add_parser("admin-password", help="Set or reset the administrator password in a data directory")
    password.add_argument("--data-dir", type=Path, required=True)
    diagnostics = commands.add_parser("diagnostics", help="Create an offline support ZIP without starting PlateLog")
    diagnostics.add_argument("--data-dir", type=Path, required=True)
    diagnostics.add_argument("--days", choices=("1", "2", "3", "all"), default="1")
    diagnostics.add_argument("--output", type=Path, required=True)
    registration = commands.add_parser("recovery-register", help="Register exact offline recovery assets without starting PlateLog")
    registration.add_argument("--settings", type=Path, required=True)
    registration.add_argument("--package-zip", type=Path, required=True)
    registration.add_argument("--python-installer", type=Path, required=True)
    registration.add_argument("--camera-transport", choices=("off", "https", "http"), default="off")
    registration.add_argument("--staff-alias", action="append", default=[])
    registration.add_argument("--timezone", default="Australia/Sydney")
    registration.add_argument("--backup-storage-root", help="IT-approved UNC backup root for a standalone storage account")
    registration.add_argument("--backup-storage-sid", help="Full SID of the dedicated non-administrator account on that storage server")
    registration.add_argument("--replace", action="store_true")
    restore = commands.add_parser("recovery-restore", help="Restore fully verified backup content into a fresh bootstrap target")
    restore.add_argument("--backup", type=Path, required=True)
    restore.add_argument("--backup-sha256", required=True, help="Independently trusted whole-backup SHA-256")
    restore.add_argument("--target-dir", type=Path, required=True)
    restore.add_argument("--runtime-account", default="NT AUTHORITY\\LOCAL SERVICE")
    restore.add_argument("--runtime-sid", default="S-1-5-19")
    pilot.add_argument("--port", default=443, type=int, choices=range(1, 65536), metavar="PORT",
                       help="TCP port (default 443)")
    args = parser.parse_args(arguments)

    log_directory = getattr(args, "data_dir", None) if args.command == "run" else None
    try:
        if args.command == "recovery-register":
            from .recovery import register_settings
            register_settings(args.settings, args.package_zip, args.python_installer,
                              camera_transport=args.camera_transport, staff_aliases=args.staff_alias,
                              timezone=args.timezone, replace=args.replace,
                              backup_storage_root=args.backup_storage_root, backup_storage_sid=args.backup_storage_sid)
            print(json.dumps({"result": "Registered", "full_backup_assets_verified": True}))
            return
        if args.command == "recovery-restore":
            from .recovery import restore_backup
            print(json.dumps(restore_backup(args.backup, args.target_dir,
                expected_sha256=args.backup_sha256, runtime_account=args.runtime_account, runtime_sid=args.runtime_sid)))
            return
        if args.command == "diagnostics":
            diagnostics_main(["--data-dir", str(args.data_dir), "--days", args.days, "--output", str(args.output)])
            return
        if args.command == "admin-password":
            from .preview import set_admin_password
            from .store import Store

            if not os.isatty(0) or not os.isatty(2):
                parser.error("Run admin-password in an interactive terminal.")
            value = getpass.getpass("New PlateLog administrator password: ")
            if value != getpass.getpass("Repeat password: "):
                parser.error("The passwords did not match.")
            set_admin_password(Store(args.data_dir), value)
            print("PlateLog administrator password saved.")
            return
        if args.command == "run":
            try:
                display_zone = ZoneInfo(args.timezone)
            except ZoneInfoNotFoundError:
                parser.error(f"Unknown time zone: {args.timezone}")
            if bool(args.tls_cert) != bool(args.tls_key):
                parser.error("Supply both --tls-cert and --tls-key for HTTPS.")
            from .credentials import INITIAL_ADMIN_PREFIX
            from .store import Store

            from .runtime_policy import validate_local_data_path
            validate_local_data_path(args.data_dir)
            store = Store(args.data_dir) if legacy_launch else None
            if store is not None and store.setting("production_initialized") is not None:
                args.production = True
                args.allow_initial_admin = False
                if args.camera_transport == "http":
                    parser.error("Production requires HTTPS for the camera listener.")
            if args.allowed_host == "*":
                parser.error("Use a specific --allowed-host for the server.")
            if args.camera_transport != "off" and args.port == args.camera_port:
                parser.error("Use different ports for staff HTTPS and the camera listener.")
            if args.production:
                from .runtime_policy import validate_production_runtime
                validate_production_runtime()
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(args.tls_cert, args.tls_key)
            admin = (store or Store(args.data_dir)).setting("admin_password")
            if not admin or (admin.startswith(INITIAL_ADMIN_PREFIX) and not args.allow_initial_admin):
                parser.error("Run 'python -m platelog admin-password --data-dir ...' before starting PlateLog.")
            record_event(log_directory, "service.launch", "service", mode="production" if args.production else "pilot",
                         staff_port=args.port, camera_port=args.camera_port, https=True)
            run_preview(args, args.data_dir, display_zone)
            return
    except SystemExit as exc:
        if log_directory is not None and exc.code:
            record_event(log_directory, "service.failed", "service", level="error", error=exc,
                         exit_code=exc.code if type(exc.code) is int else 1)
        raise
    except Exception as exc:
        if log_directory is not None:
            record_event(log_directory, "service.failed", "service", level="error", error=exc)
        parser.exit(1, f"PlateLog: {exc}\n")


if __name__ == "__main__":
    main()
