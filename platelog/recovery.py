"""Explicit installation registration and offline recovery orchestration.

Only registered assets participate in a full backup. This module never discovers
private files by scanning a machine and never constructs Store during restore.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import sqlite3
import ssl
import stat
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import MappingProxyType
from typing import Mapping
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class RecoveryError(ValueError):
    """A registration or recovery cannot safely be used (path-free message)."""


ROLES = frozenset(('package_zip', 'python_installer', 'installation', 'certificate_config',
                   'tls_certificate', 'tls_private_key', 'tls_trust_bundle', 'tls_public_certificate'))
REQUIRED_ROLES = ROLES - {'tls_trust_bundle', 'tls_public_certificate'}
SECRET_NAME = re.compile(r'(?:PLATELOG_AXIS_RELAY_PASSWORD_|PLATELOG_SMTP_PASSWORD_)[A-Z0-9_]{1,48}')
MAX_PROFILE_BYTES = 65536
APPROVED_PYTHON_INSTALLER_SHA256 = 'fe13ff24929b14629d05df373260205465162c847e940ecd00afe7a30b182403'
# Keep the previous approved installer available for its existing recovery sets.
# Selection is by verified bytes, never by a supplied filename or version label.
APPROVED_PYTHON_INSTALLERS = MappingProxyType({
    '06e225a228191b0f4d1dcf6905fbb21bf9f6970d13a2ec63137ab9bee76f15aa': 'python-3.15.2-amd64.exe',
    APPROVED_PYTHON_INSTALLER_SHA256: 'python-3.15.3-amd64.exe',
})


@dataclass(frozen=True)
class RecoveryAsset:
    role: str
    path: Path
    sha256: str


def _unc_path(value: str) -> PureWindowsPath:
    """Validate UNC syntax before Windows can normalise ambiguous components."""
    _require(isinstance(value, str) and 1 <= len(value) <= 1024 and value == value.strip()
             and not any(ord(char) < 32 for char in value), 'Use a dedicated absolute UNC backup folder.')
    value = value.replace('/', '\\')
    _require(value.startswith('\\\\') and not value.startswith(('\\\\?\\', '\\\\.\\')),
             'Use a dedicated absolute UNC backup folder.')
    # A single final separator is harmless; repeated/interior separators, dot
    # traversal, ADS, wildcard and Win32 trailing-dot/space aliases are not.
    if value.endswith('\\'):
        value = value[:-1]
    parts = value[2:].split('\\')
    _require(len(parts) >= 2 and all(part and part not in ('.', '..')
             and not part.endswith((' ', '.')) and not any(char in '<>:"|?*' for char in part)
             for part in parts), 'Use an unambiguous dedicated UNC backup folder.')
    _host(parts[0].lower())
    path = PureWindowsPath(value)
    _require(bool(path.drive) and path.is_absolute(), 'Use a dedicated absolute UNC backup folder.')
    return path


@dataclass(frozen=True)
class RecoveryStorage:
    """Administrator-registered remote filesystem identity, never a web field."""
    root: str
    sid: str

    def __post_init__(self):
        canonical = str(_unc_path(self.root))
        # Only account-domain SIDs in the ordinary allocated RID range are
        # eligible. IT must still verify this is a dedicated non-admin user;
        # SID syntax cannot establish remote group membership.
        _require(isinstance(self.sid, str) and
                 re.fullmatch(r'S-1-5-21-(?:[1-9][0-9]{0,9}-){3}[1-9][0-9]{0,9}', self.sid) is not None,
                 'Use the full SID of a dedicated non-administrator storage account.')
        values = [int(value) for value in self.sid.split('-')[4:]]
        _require(all(value <= 0xffffffff for value in values) and values[-1] >= 1000,
                 'Use the full SID of a dedicated non-administrator storage account.')
        object.__setattr__(self, 'root', canonical)

    def sid_for(self, value) -> str | None:
        """Return the remote SID only inside this explicit UNC root."""
        raw = str(value).replace('/', '\\')
        if not raw.startswith('\\\\'):
            return None
        path = _unc_path(raw)
        _require(path.is_relative_to(PureWindowsPath(self.root)),
                 'This UNC backup folder does not match its registered storage identity.')
        return self.sid


def validate_backup_storage(value) -> RecoveryStorage | None:
    if value is None:
        return None
    _require(isinstance(value, dict) and set(value) == {'root', 'sid'},
             'The registered backup storage identity is invalid.')
    return RecoveryStorage(value['root'], value['sid'])


@dataclass(frozen=True)
class RecoveryProfile:
    path: Path
    data_dir: Path
    package_dir: Path
    configuration_dir: Path
    assets: tuple[RecoveryAsset, ...]
    launch: Mapping
    descriptor_sha256: str = ''
    backup_storage: RecoveryStorage | None = None


def _require(condition, message):
    if not condition:
        raise RecoveryError(message)


def approved_python_installer_name(digest: str) -> str:
    _require(isinstance(digest, str) and digest in APPROVED_PYTHON_INSTALLERS,
             'Register an approved official Windows x64 Python 3.15.2 or 3.15.3 installer.')
    return APPROVED_PYTHON_INSTALLERS[digest]


def plain_path(value, *, file=False, exists=True) -> Path:
    """Require an absolute non-link path, including every existing ancestor."""
    _require(isinstance(value, (str, Path)) and '\x00' not in str(value), 'A recovery location is invalid.')
    path = Path(value)
    _require(path.is_absolute() and path != Path(path.anchor) and '..' not in path.parts
             and not str(path).replace('/', '\\').startswith(('\\\\?\\', '\\\\.\\'))
             and not any(ord(char) < 32 for char in str(path)), 'Use dedicated absolute recovery locations.')
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise RecoveryError('A registered recovery location cannot be inspected.') from error
        _require(not stat.S_ISLNK(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400,
                 'Recovery locations cannot use symbolic links or junctions.')
    if exists:
        try:
            info = path.stat()
        except OSError as error:
            raise RecoveryError('A registered recovery asset is unavailable.') from error
        _require(stat.S_ISREG(info.st_mode) if file else stat.S_ISDIR(info.st_mode),
                 'A registered recovery location has the wrong type.')
    return path.resolve()


def file_sha256(path: Path) -> str:
    value = hashlib.sha256()
    try:
        with path.open('rb') as source:
            for block in iter(lambda: source.read(1024 * 1024), b''):
                value.update(block)
    except OSError as error:
        raise RecoveryError('A registered recovery asset cannot be read.') from error
    return value.hexdigest()


def _json_file(path: Path, maximum=MAX_PROFILE_BYTES):
    try:
        with path.open('rb') as source:
            raw = source.read(maximum + 1)
        _require(len(raw) <= maximum, 'A recovery configuration exceeds its size limit.')
        value = json.loads(raw.decode('utf-8-sig'))
        _require(isinstance(value, dict), 'A recovery configuration is invalid.')
        return value
    except (OSError, UnicodeError, ValueError) as error:
        if isinstance(error, RecoveryError):
            raise
        raise RecoveryError('A recovery configuration cannot be read.') from error


def _host(value):
    _require(isinstance(value, str) and value == value.strip().lower() and len(value) <= 253,
             'The registered server name is invalid.')
    try:
        return str(ipaddress.IPv4Address(value))
    except ipaddress.AddressValueError:
        _require(bool(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*', value)),
                 'The registered server name is invalid.')
        return value


def validate_launch(value) -> dict:
    keys = {'host', 'allowed_host', 'staff_aliases', 'timezone', 'staff_port', 'camera_transport', 'camera_port'}
    _require(isinstance(value, dict) and set(value) == keys, 'The registered launch settings are incomplete.')
    result = dict(value)
    try:
        result['host'] = str(ipaddress.IPv4Address(value['host']))
        ZoneInfo(value['timezone'])
    except (ValueError, TypeError, ZoneInfoNotFoundError) as error:
        raise RecoveryError('The registered bind address or timezone is invalid.') from error
    result['allowed_host'] = _host(value['allowed_host'])
    aliases = value['staff_aliases']
    _require(isinstance(aliases, (list, tuple)) and len(aliases) <= 32, 'The registered staff aliases are invalid.')
    result['staff_aliases'] = tuple(dict.fromkeys(_host(alias) for alias in aliases))
    _require(value['camera_transport'] in ('off', 'https', 'http'), 'The registered camera transport is invalid.')
    for field in ('staff_port', 'camera_port'):
        _require(type(value[field]) is int and 1 <= value[field] <= 65535, 'A registered listener port is invalid.')
    _require(value['staff_port'] != value['camera_port'], 'Staff and camera ports must differ.')
    return result


def verify_package(path: Path, package_dir: Path, *, python_installer_sha256: str | None = None) -> str:
    """Verify the complete package and compare its recorded app with this install."""
    try:
        with ZipFile(path) as package:
            names = package.namelist()
            _require(len(names) == len(set(names)) and len(names) <= 10000, 'The registered offline package is invalid.')
            for name in names:
                parts = PurePosixPath(name)
                _require(not parts.is_absolute() and '..' not in parts.parts and '\\' not in name and ':' not in name,
                         'The registered offline package has unsafe members.')
            manifest = {}
            for line in package.read('SHA256SUMS.txt').decode('ascii').splitlines():
                match = re.fullmatch(r'([a-f0-9]{64})  (.+)', line)
                _require(match is not None, 'The registered package manifest is invalid.')
                digest, name = match.groups()
                _require(name not in manifest and name in names, 'The registered package manifest is incomplete.')
                _require(hashlib.sha256(package.read(name)).hexdigest() == digest, 'A registered package checksum failed.')
                manifest[name] = digest
            _require(set(manifest) == set(names) - {'SHA256SUMS.txt'}, 'The registered package manifest is incomplete.')
            revision = json.loads(package.read('SOURCE-REVISION.json'))
            _require(bool(re.fullmatch('[a-f0-9]{40}', revision.get('commit', ''))), 'The registered package revision is invalid.')
            if python_installer_sha256 is not None:
                reference = revision.get('python_reference', '3.15.2')
                _require(reference in ('3.15.2', '3.15.3'), 'The registered package requires an unsupported Python runtime.')
                _require(approved_python_installer_name(python_installer_sha256) == f'python-{reference}-amd64.exe',
                         'The approved Python installer does not match the registered package runtime.')
            installed_revision = _json_file(plain_path(package_dir / 'SOURCE-REVISION.json', file=True), maximum=1024 * 1024)
            _require(installed_revision.get('commit') == revision['commit'],
                     'The registered offline package does not match the installed source revision.')
            application = revision.get('application_files_sha256')
            _require(isinstance(application, dict) and application, 'The registered package has no application inventory.')
            for name, digest in application.items():
                _require(name in manifest and digest == manifest[name] and name.startswith('app/'),
                         'The registered application inventory is invalid.')
                installed = plain_path(str(package_dir / name), file=True)
                _require(installed.is_relative_to(package_dir) and file_sha256(installed) == digest,
                         'The registered offline package does not match the installed application.')
            return revision['commit']
    except (OSError, KeyError, ValueError, BadZipFile) as error:
        if isinstance(error, RecoveryError):
            raise
        raise RecoveryError('The registered offline package cannot be verified.') from error


def load_profile(path: Path, *, data_dir: Path | None = None, launch: dict | None = None) -> RecoveryProfile:
    path = plain_path(path, file=True)
    config = _json_file(path)
    keys = {'format', 'data_dir', 'package_dir', 'configuration_dir', 'launch', 'assets'}
    _require(config.get('format') == 1 and set(config) in (keys, keys | {'backup_storage'}),
             'Recovery registration has an unsupported format.')
    backup_storage = validate_backup_storage(config.get('backup_storage'))
    data = plain_path(config['data_dir'])
    package = plain_path(config['package_dir'])
    configuration = plain_path(config['configuration_dir'])
    _require(path.is_relative_to(configuration) and not configuration.is_relative_to(data)
             and not data.is_relative_to(configuration), 'Recovery configuration must be separate from writable data.')
    _require(data_dir is None or plain_path(data_dir) == data, 'Recovery registration does not match this data directory.')
    registered_launch = validate_launch(config['launch'])
    _require(launch is None or registered_launch == validate_launch(launch), 'Recovery registration does not match this launch.')
    assets = []
    seen = set()
    _require(isinstance(config['assets'], list) and len(config['assets']) <= len(ROLES), 'Recovery assets are invalid.')
    for asset in config['assets']:
        _require(isinstance(asset, dict) and set(asset) == {'role', 'path', 'sha256'}, 'A recovery asset is invalid.')
        role = asset['role']
        _require(isinstance(role, str) and role in ROLES and role not in seen and isinstance(asset['sha256'], str)
                 and bool(re.fullmatch('[a-f0-9]{64}', asset['sha256'])),
                 'A recovery asset role or checksum is invalid.')
        asset_path = plain_path(asset['path'], file=True)
        _require(file_sha256(asset_path) == asset['sha256'], 'A registered recovery asset changed; register it again.')
        assets.append(RecoveryAsset(role, asset_path, asset['sha256']))
        seen.add(role)
    _require(REQUIRED_ROLES <= seen, 'Register the offline package, Python installer, configuration and TLS files before a full backup.')
    by_role = {asset.role: asset for asset in assets}
    approved_python_installer_name(by_role['python_installer'].sha256)
    installation = _json_file(by_role['installation'].path)
    certificate = _json_file(by_role['certificate_config'].path)
    _require(installation.get('SchemaVersion') == certificate.get('SchemaVersion') == 1,
             'The registered installation or certificate format is unsupported.')
    _require(plain_path(installation.get('DataDirectory', '')) == data
             and plain_path(installation.get('PackageDirectory', '')) == package
             and plain_path(installation.get('ConfigurationDirectory', '')) == configuration
             and installation.get('SiteName') == registered_launch['allowed_host'],
             'The registered installation paths or server name disagree.')
    _require(certificate.get('ServerName') == registered_launch['allowed_host']
             and plain_path(certificate.get('CertificatePath', ''), file=True) == by_role['tls_certificate'].path
             and plain_path(certificate.get('PrivateKeyPath', ''), file=True) == by_role['tls_private_key'].path,
             'The registered TLS configuration disagrees.')
    verify_package(by_role['package_zip'].path, package,
                   python_installer_sha256=by_role['python_installer'].sha256)
    return RecoveryProfile(path, data, package, configuration, tuple(assets), MappingProxyType(registered_launch),
                           file_sha256(path), backup_storage)


def register_settings(settings_path: Path, package_zip: Path, python_installer: Path, *,
                      camera_transport='off', staff_aliases=(), timezone='Australia/Sydney', replace=False,
                      backup_storage_root=None, backup_storage_sid=None) -> Path:
    _require((backup_storage_root is None) == (backup_storage_sid is None),
             'Register both the UNC backup folder and its dedicated storage account SID.')
    storage = validate_backup_storage({'root': backup_storage_root, 'sid': backup_storage_sid}
                                      if backup_storage_root is not None else None)
    settings_path = plain_path(settings_path, file=True)
    settings = _json_file(settings_path)
    configuration = plain_path(settings.get('ConfigurationDirectory', ''))
    certificate_path = configuration / 'certificate.json'
    certificate = _json_file(plain_path(certificate_path, file=True))
    roles = {'package_zip': package_zip, 'python_installer': python_installer, 'installation': settings_path,
             'certificate_config': certificate_path, 'tls_certificate': certificate.get('CertificatePath', ''),
             'tls_private_key': certificate.get('PrivateKeyPath', '')}
    for role, key in (('tls_trust_bundle', 'TrustBundlePath'), ('tls_public_certificate', 'PublicCertificatePath')):
        if certificate.get(key):
            roles[role] = certificate[key]
    target = configuration / 'recovery.json'
    _require(replace or not target.exists(), 'Recovery registration already exists; explicitly replace it after reviewing changed assets.')
    profile = {'format': 1, 'data_dir': settings.get('DataDirectory'), 'package_dir': settings.get('PackageDirectory'),
        'configuration_dir': str(configuration), 'launch': {'host': settings.get('ListenAddress'),
        'allowed_host': settings.get('SiteName'), 'staff_aliases': list(staff_aliases), 'timezone': timezone,
        'staff_port': settings.get('StaffPort'), 'camera_transport': camera_transport, 'camera_port': settings.get('CameraPort')},
        'assets': [{'role': role, 'path': str(plain_path(value, file=True)),
                    'sha256': file_sha256(plain_path(value, file=True))} for role, value in sorted(roles.items())]}
    if storage is not None:
        profile['backup_storage'] = {'root': storage.root, 'sid': storage.sid}
    # Validate the complete candidate before replacing an existing registration.
    temporary = configuration / ('.recovery-' + os.urandom(12).hex() + '.json')
    try:
        with temporary.open('x', encoding='utf-8') as output:
            json.dump(profile, output, indent=2)
        load_profile(temporary)
        if target.exists() and not replace:
            raise RecoveryError('Recovery registration was created by another process.')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def referenced_secrets(db: sqlite3.Connection) -> dict[str, bool]:
    """Return only configured secret names; True means absent blocks recovery."""
    names = {}
    for row in db.execute("SELECT secret_name,mode,action FROM alarm_rules WHERE secret_name<>''"):
        name, mode, action = row
        _require(SECRET_NAME.fullmatch(name) is not None, 'A configured password variable has an invalid name.')
        names[name] = names.get(name, False) or mode == 'live' and action in ('vapix', 'both')
    smtp = db.execute("SELECT value FROM settings WHERE name='smtp_settings'").fetchone()
    if smtp:
        value = json.loads(smtp[0])
        name = value.get('secret_name', '')
        if name:
            _require(SECRET_NAME.fullmatch(name) is not None, 'A configured SMTP password variable has an invalid name.')
            live = db.execute("SELECT 1 FROM alarm_rules WHERE mode='live' AND action IN ('smtp','both') LIMIT 1").fetchone() is not None
            names[name] = names.get(name, False) or live
    return names


def _copy_asset(source: Path, target: Path, digest: str):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        _require(target.is_file() and file_sha256(target) == digest, 'A restore target already contains different files.')
        return
    with source.open('rb') as reader, target.open('xb') as writer:
        shutil.copyfileobj(reader, writer, 1024 * 1024)
    _require(file_sha256(target) == digest, 'A restored asset checksum failed.')


def _certificate_names(path: Path, fallback: str) -> list[str]:
    """Fill legacy sidecar metadata from the preserved certificate, not aliases."""
    try:
        decoded = ssl._ssl._test_decode_cert(str(path))
        names = [value for kind, value in decoded.get('subjectAltName', ()) if kind in ('DNS', 'IP Address')]
        return list(dict.fromkeys(names)) or [fallback]
    except (ssl.SSLError, OSError, ValueError):
        # Legacy minimal sidecars still need both properties read by the native
        # renewal helper. Actual certificate validation happens on renewal/start.
        return [fallback]


def restore_backup(backup: Path, target: Path, *, expected_sha256: str,
                   runtime_account='NT AUTHORITY\\LOCAL SERVICE', runtime_sid='S-1-5-19') -> dict:
    """Restore verified contents into a bootstrap-created, private fresh root.

    Native Restore-PlateLog.ps1 creates this root, validates the trusted whole-ZIP
    hash, installs Python/wheels and later applies ACLs. No listener/task is started.
    """
    from .backups import extract_backup

    _require(isinstance(expected_sha256, str) and bool(re.fullmatch('[a-fA-F0-9]{64}', expected_sha256))
             and file_sha256(plain_path(backup, file=True)) == expected_sha256.lower(),
             'Backup checksum does not match the independently trusted SHA-256.')
    _require(isinstance(runtime_account, str) and isinstance(runtime_sid, str)
             and bool(re.fullmatch(r'S-1-(?:\d+-)+\d+', runtime_sid))
             and runtime_sid not in ('S-1-1-0', 'S-1-5-11', 'S-1-5-18', 'S-1-5-32-544'),
             'Use a dedicated non-administrator restore identity.')
    target = plain_path(target)
    _require(not (target / 'config').exists() and not (target / 'data').exists(), 'An existing installation cannot be overwritten.')
    payload = target / 'verified-backup'
    manifest = extract_backup(backup, payload)
    components = manifest['components']
    assets = {asset['role']: asset for asset in components['assets']}
    _require(REQUIRED_ROLES <= set(assets), 'The backup lacks required recovery assets.')
    verify_package(payload / assets['package_zip']['member'], target / 'package',
                   python_installer_sha256=assets['python_installer']['sha256'])
    configuration = target / 'config'
    configuration.mkdir()
    installer_name = approved_python_installer_name(assets['python_installer']['sha256'])
    package_name = ('PlateLog-Windows-Offline.zip' if installer_name == 'python-3.15.3-amd64.exe'
                    else 'PlateLog-IT-Pilot.zip')
    filenames = {'package_zip': target / 'recovery-media' / package_name,
        'python_installer': target / 'recovery-media' / installer_name,
        'tls_certificate': configuration / 'tls/server.pem', 'tls_private_key': configuration / 'tls/server-key.pem',
        'tls_trust_bundle': configuration / 'tls/trust.pem', 'tls_public_certificate': configuration / 'tls/public.cer'}
    for role, destination in filenames.items():
        if role in assets:
            asset = assets[role]
            _copy_asset(payload / asset['member'], destination, asset['sha256'])
    profile = _json_file(payload / components['profile'])
    launch = validate_launch(profile['launch'])
    original_storage = validate_backup_storage(profile.get('backup_storage'))
    original_install = _json_file(payload / assets['installation']['member'])
    original_certificate = _json_file(payload / assets['certificate_config']['member'])
    source_data = payload / 'data'
    _require(payload / components['database'] == source_data / 'platelog.sqlite3', 'The backup database layout is unsupported.')
    source_data.rename(target / 'data')
    data = target / 'data'
    archived = components['archives']
    archive_paths = {}
    for item in archived:
        quarter = item['quarter']
        _require(bool(re.fullmatch(r'\d{4}-Q[1-4]', quarter)) and quarter not in archive_paths, 'The backup quarter inventory is invalid.')
        destination = data / 'archives' / ('platelog-' + quarter + '.sqlite3')
        source = payload / item['member']
        if not source.exists() and item['member'].startswith('data/'):
            source = data / PurePosixPath(item['member']).relative_to('data')
        _copy_asset(source, destination, item['sha256'])
        archive_paths[quarter] = str(destination)
    with closing(sqlite3.connect(data / 'platelog.sqlite3')) as db, db:
        _require(db.execute('PRAGMA quick_check').fetchone()[0] == 'ok', 'The restored database failed its integrity check.')
        old_archive_settings = db.execute("SELECT value FROM settings WHERE name='archive_schedule'").fetchone()
        rows = db.execute('SELECT quarter,path FROM archive_files').fetchall()
        _require({row[0] for row in rows} == set(archive_paths), 'The backup quarter inventory disagrees with its database.')
        for quarter, old_path in rows:
            db.execute('UPDATE archive_files SET path=? WHERE quarter=?', (archive_paths[quarter], quarter))
        if old_archive_settings:
            schedule = json.loads(old_archive_settings[0])
            if schedule.get('folder'):
                schedule['folder'] = str(data / 'archives')
                db.execute("UPDATE settings SET value=? WHERE name='archive_schedule'", (json.dumps(schedule),))
        _require(not db.execute('PRAGMA foreign_key_check').fetchall(), 'The restored database failed its reference check.')
    installation = {**original_install, 'PackageDirectory': str(target / 'package'), 'DataDirectory': str(data),
        'ConfigurationDirectory': str(configuration), 'RecoveryProfilePath': str(configuration / 'recovery.json'),
        'RuntimeSecretsPath': str(configuration / 'runtime-secrets.json'), 'RecoveryHold': True,
        'Timezone': launch['timezone'], 'CameraTransport': launch['camera_transport'],
        'StaffAliases': list(launch['staff_aliases']), 'RuntimeAccount': runtime_account, 'RuntimeSid': runtime_sid}
    certificate = {**original_certificate, 'CertificatePath': str(filenames['tls_certificate']),
        'PrivateKeyPath': str(filenames['tls_private_key']),
        'TrustBundlePath': str(filenames['tls_trust_bundle']) if 'tls_trust_bundle' in assets else '',
        'PublicCertificatePath': str(filenames['tls_public_certificate']) if 'tls_public_certificate' in assets else '',
        'Names': original_certificate.get('Names') or _certificate_names(filenames['tls_certificate'], launch['allowed_host']),
        'LifetimeDays': original_certificate.get('LifetimeDays')}
    # This is a newly created configuration directory owned by this restore.
    # Native certificate renewal recognises only this exact setup marker.
    with (configuration / 'certificate-setup.json').open('x', encoding='utf-8') as output:
        json.dump({'Owner': 'PlateLog certificate setup', 'SchemaVersion': 1}, output, indent=2)
    for name, value in (('installation.json', installation), ('certificate.json', certificate)):
        with (configuration / name).open('x', encoding='utf-8') as output:
            json.dump(value, output, indent=2)
    secrets = _json_file(payload / components['secrets'], maximum=16 * 1024 * 1024)
    with (configuration / 'runtime-secrets.json').open('x', encoding='utf-8') as output:
        json.dump(secrets, output, indent=2)
    register_settings(configuration / 'installation.json', filenames['package_zip'], filenames['python_installer'],
        camera_transport=launch['camera_transport'], staff_aliases=launch['staff_aliases'], timezone=launch['timezone'])
    notes = {'format': 1, 'backup_id': manifest['backup_id'], 'source_commit': manifest['source_commit'],
        'recovery_hold': True, 'tasks_registered': False, 'trust_store_or_firewall_changed': False,
        'original_archive_schedule': json.loads(old_archive_settings[0]) if old_archive_settings else None,
        # A Windows SMB mapping/credential belongs to its original machine. Keep
        # this metadata for IT, but do not authorise a remote SID automatically
        # in the new server's recovery profile or grant it any local-file ACE.
        'original_backup_storage': ({'root': original_storage.root, 'sid': original_storage.sid}
                                    if original_storage is not None else None),
        'required_before_resume': ['Validate external scheduled-import source and CSV/report destinations and their permissions.',
            'Recreate any authenticated SMB backup mapping and re-register its UNC root and dedicated storage account SID.',
            'Check certificates, internal DNS, camera routing and listener ports.',
            'Review saved rules and destination credentials before allowing outbound actions.',
            'Configure the approved runtime identity, startup supervisor and coordinated backups.',
            'Explicitly start with -ResumeAfterRecovery only after site acceptance.']}
    with (configuration / 'recovery-notes.json').open('x', encoding='utf-8') as output:
        json.dump(notes, output, indent=2)
    return {'result': 'Restored', 'recovery_hold': True, 'source_commit': manifest['source_commit'],
            'archives': len(archive_paths), 'tasks_started': 0, 'device_or_email_actions': 0}
