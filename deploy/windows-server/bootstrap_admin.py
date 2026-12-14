"""Production offline setup helper. Admin passphrases arrive only through stdin."""
import argparse
import importlib.util
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def runtime_policy(app_dir=None, data_dir=None):
    candidates = ([app_dir / "platelog/runtime_policy.py"] if app_dir else [
        Path(__file__).resolve().parents[1] / "app/platelog/runtime_policy.py",
        Path(__file__).resolve().parents[2] / "platelog/runtime_policy.py"])
    path = next((p for p in candidates if p.is_file()), None)
    if path is None:
        raise ValueError("The manifest-checked production runtime policy is missing")
    spec = importlib.util.spec_from_file_location("platelog_runtime_policy", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    result = module.validate_production_runtime()
    if data_dir is not None:
        module.validate_local_data_path(data_dir)
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check-runtime", action="store_true")
    cli.add_argument("--app-dir", type=Path)
    cli.add_argument("--data-dir", type=Path)
    cli.add_argument("--timezone")
    args = cli.parse_args()
    if args.check_runtime:
        try:
            if sys.platform != "win32":
                raise ValueError("The Windows offline package requires Windows x64")
            result = runtime_policy(args.app_dir, args.data_dir)
            if args.timezone:
                ZoneInfo(args.timezone)
        except (ValueError, ImportError, OSError, ZoneInfoNotFoundError) as error:
            cli.exit(1, f"Production runtime validation failed: {error}\n")
        print(json.dumps({**result, "result": "Passed"}))
        return
    if args.app_dir is None or args.data_dir is None:
        cli.error("--app-dir and --data-dir are required")
    try:
        if sys.platform != "win32":
            raise ValueError("The Windows offline package requires Windows x64")
        runtime_policy(args.app_dir, args.data_dir)
        sys.path.insert(0, str(args.app_dir.resolve()))
        from platelog.credentials import password_verifier
        from platelog.store import Store
        raw = sys.stdin.buffer.read(16_385)
        if len(raw) > 16_384:
            raise ValueError("Invalid password input")
        password = json.loads(raw)["password"]
        if not isinstance(password, str):
            raise ValueError("Invalid password input")
        verifier = password_verifier(password)
        args.data_dir.mkdir(parents=True, exist_ok=True)
        database = args.data_dir / "platelog.sqlite3"
        for name in (database.name, database.name + "-wal", database.name + "-shm", database.name + "-journal"):
            existing = args.data_dir / name
            if existing.exists() or existing.is_symlink():
                raise ValueError("Production setup requires a new database")
        with database.open("xb"):
            pass
        store = Store(args.data_dir)
        store.initialize_admin_password(verifier)
        if store.setting("admin_password") != verifier:
            raise ValueError("Administrator was configured by another process")
        store.initialize_production_settings()
    except Exception as error:
        cli.exit(1, f"Admin setup failed ({type(error).__name__}). Use a new data directory and a passphrase of 14+ characters, up to 1,024 UTF-8 bytes. Existing credentials are never reset.\n")
    print(json.dumps({"result": "Passed", "admin_configured": True, "staff_sign_in_required": True}))


if __name__ == "__main__":
    main()
