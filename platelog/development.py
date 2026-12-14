"""Explicit source-checkout utilities; excluded from production deployments."""

import argparse
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import uvicorn

from .diagnostics import record_event
from .receiver import DEFAULT_CAMERA_PORT, make_app
from .simulator import call, run_scenario


def demo(data_dir: Path | None = None) -> dict:
    token = secrets.token_urlsafe(32)
    scratch = tempfile.TemporaryDirectory(prefix="platelog-demo-") if data_dir is None else nullcontext(data_dir)
    with scratch as directory, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(make_app(Path(directory), token),
                                              log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                try:
                    if call(port, "/healthz")[0] == 200:
                        break
                except PermissionError:
                    raise
                except OSError:
                    pass
                if not thread.is_alive():
                    raise RuntimeError("PlateLog receiver exited before startup")
                time.sleep(0.05)
            else:
                raise RuntimeError("PlateLog receiver did not start")
            return run_scenario(port, token)
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def main(arguments: list[str] | None = None) -> None:
    from .__main__ import run_preview

    parser = argparse.ArgumentParser(description="PlateLog source-checkout development utilities")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="Run a complete synthetic scenario on a temporary loopback server")
    preview = commands.add_parser("preview", help="Serve a browser preview populated by synthetic events")
    preview.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "0.0.0.0"))
    preview.add_argument("--allowed-host", default="127.0.0.1")
    preview.add_argument("--timezone", default="UTC")
    preview.add_argument("--data-dir", type=Path)
    preview.add_argument("--no-demo", action="store_true", help="Use an empty persistent preview")
    preview.add_argument("--manage-web-port", action="store_true")
    preview.set_defaults(camera_transport="match-web", production=False)
    transport = preview.add_mutually_exclusive_group()
    transport.add_argument("--allow-http-admin", action="store_true", default=True)
    transport.add_argument("--require-https-admin", action="store_false", dest="allow_http_admin")
    preview.add_argument("--staff-alias", action="append", default=[], metavar="HOST")
    preview.add_argument("--camera-port", type=int, choices=range(1, 65536), default=DEFAULT_CAMERA_PORT,
                         metavar="PORT")
    preview.add_argument("--tls-cert", type=Path)
    preview.add_argument("--tls-key", type=Path)
    serve = commands.add_parser("serve", help="Start a persistent local development receiver")
    serve.add_argument("--data-dir", default=".platelog-data", type=Path)
    simulate = commands.add_parser("simulate", help="Send synthetic events to the local development receiver")
    for command in (serve, simulate, preview):
        command.add_argument("--port", default=8765, type=int, choices=range(1, 65536), metavar="PORT")
    args = parser.parse_args(arguments)
    log_directory = getattr(args, "data_dir", None) if args.command in {"preview", "serve"} else None
    if log_directory is not None:
        record_event(log_directory, "service.launch", "service", mode=args.command,
                     staff_port=args.port, camera_port=getattr(args, "camera_port", None),
                     https=bool(getattr(args, "tls_cert", None)))
    try:
        if args.command == "demo":
            print(json.dumps(demo(), indent=2))
            return
        if args.command == "preview":
            try:
                display_zone = ZoneInfo(args.timezone)
            except ZoneInfoNotFoundError:
                parser.error(f"Unknown time zone: {args.timezone}")
            if bool(args.tls_cert) != bool(args.tls_key):
                parser.error("Supply both --tls-cert and --tls-key for HTTPS.")
            if (args.manage_web_port or args.no_demo) and not args.data_dir:
                parser.error("--manage-web-port and --no-demo require --data-dir.")
            scratch = nullcontext(args.data_dir) if args.data_dir else tempfile.TemporaryDirectory(prefix="platelog-preview-")
            with scratch as directory:
                data_dir = Path(directory)
                if args.data_dir:
                    from .store import Store

                    store = Store(data_dir)
                    if store.setting("production_initialized") is not None:
                        parser.error("Use the HTTPS run command for an initialized production deployment.")
                    if store.setting("preview_seeded") is None:
                        if not args.no_demo:
                            demo(data_dir)
                        store.set_setting("preview_seeded", "yes", "Plate log initialised" if args.no_demo else "Demo data seeded")
                else:
                    demo(data_dir)
                run_preview(args, data_dir, display_zone)
            return
        token = os.environ.get("PLATELOG_DEMO_TOKEN", "")
        if not token:
            parser.error("Set PLATELOG_DEMO_TOKEN to the same random value in both terminals")
        if args.command == "serve":
            from .store import Store

            if Store(args.data_dir).setting("production_initialized") is not None:
                parser.error("Use the HTTPS run command for an initialized production deployment.")
            uvicorn.run(make_app(args.data_dir, token), host="127.0.0.1", port=args.port, access_log=False)
        else:
            print(json.dumps(run_scenario(args.port, token), indent=2))
    except SystemExit as error:
        if log_directory is not None and error.code:
            record_event(log_directory, "service.failed", "service", level="error", error=error,
                         exit_code=error.code if type(error.code) is int else 1)
        raise
    except Exception as error:
        if log_directory is not None:
            record_event(log_directory, "service.failed", "service", level="error", error=error)
        parser.exit(1, f"PlateLog: {error}\n")


if __name__ == "__main__":
    main()
