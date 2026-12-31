"""Encrypted full-system backup bundles and offline restore helpers."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import tarfile
import tempfile
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, Table, inspect, select, text
from sqlalchemy.engine import URL


_MAGIC = b"TRUCKBACKUP\x00\x01"
_SALT_SIZE = 16
_NONCE_SIZE = 12
_TAG_SIZE = 16
_CHUNK_SIZE = 1024 * 1024
_KDF_ITERATIONS = 600_000
_FORMAT_VERSION = 1


class BackupArchiveError(ValueError):
    """A backup archive is invalid or cannot be restored safely."""


def _validate_passphrase(passphrase):
    if not isinstance(passphrase, str) or len(passphrase) < 12:
        raise BackupArchiveError('Mật khẩu backup phải có ít nhất 12 ký tự.')


def _derive_key(passphrase, salt):
    _validate_passphrase(passphrase)
    return PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=_KDF_ITERATIONS,
    ).derive(passphrase.encode('utf-8'))


def _hash_file(path):
    digest = hashlib.sha256()
    size = 0
    with Path(path).open('rb') as source:
        while True:
            block = source.read(_CHUNK_SIZE)
            if not block:
                break
            digest.update(block)
            size += len(block)
    return {'size': size, 'sha256': digest.hexdigest()}


def _reject_symlinks(root):
    for current, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            if (Path(current) / name).is_symlink():
                raise BackupArchiveError('Thư mục uploads chứa symbolic link, không thể backup an toàn.')


def _schema_revisions(engine):
    if 'alembic_version' not in inspect(engine).get_table_names():
        return []
    with engine.connect() as connection:
        return sorted(connection.execute(text('SELECT version_num FROM alembic_version')).scalars())


def _validate_schema_revisions(revisions):
    if not isinstance(revisions, list) or any(not isinstance(revision, str) for revision in revisions):
        raise BackupArchiveError('Manifest backup chứa phiên bản schema không hợp lệ.')
    if not revisions:
        return
    migration_directory = Path(__file__).resolve().parents[1] / 'migrations'
    config = Config()
    config.set_main_option('script_location', str(migration_directory))
    scripts = ScriptDirectory.from_config(config)
    supported = {
        revision.revision
        for revision in scripts.iterate_revisions(scripts.get_heads(), 'base')
    }
    if not set(revisions).issubset(supported):
        raise BackupArchiveError(
            'Backup dùng schema mới hơn hoặc không tương thích với phiên bản ứng dụng hiện tại.'
        )


def _referenced_upload_keys(database_path):
    connection = sqlite3.connect(database_path)
    try:
        tables = [
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        ]
        keys = set()
        for table in tables:
            quoted_table = '"' + table.replace('"', '""') + '"'
            columns = connection.execute(f'PRAGMA table_info({quoted_table})').fetchall()
            if any(column[1] == 'storage_key' for column in columns):
                keys.update(
                    row[0] for row in connection.execute(
                        f'SELECT storage_key FROM {quoted_table} WHERE storage_key IS NOT NULL'
                    )
                )
        if any(not isinstance(key, str) for key in keys):
            raise BackupArchiveError('Database backup chứa storage key không hợp lệ.')
        return keys
    finally:
        connection.close()


def _validate_sqlite_database(database_path, uploads_path):
    connection = None
    try:
        connection = sqlite3.connect(database_path)
        result = connection.execute('PRAGMA integrity_check').fetchone()
        if not result or result[0] != 'ok':
            raise BackupArchiveError('Database backup không vượt qua kiểm tra integrity.')
        if connection.execute('PRAGMA foreign_key_check').fetchone():
            raise BackupArchiveError('Database backup có liên kết khóa ngoại không hợp lệ.')
        root = Path(uploads_path).resolve()
        for storage_key in _referenced_upload_keys(database_path):
            relative = PurePosixPath(storage_key)
            if relative.is_absolute() or '..' in relative.parts or '\\' in storage_key:
                raise BackupArchiveError('Database backup chứa đường dẫn file không hợp lệ.')
            path = (root / Path(*relative.parts)).resolve()
            if root not in path.parents or not path.is_file():
                raise BackupArchiveError('Thiếu file đính kèm được database tham chiếu.')
    except sqlite3.DatabaseError as exc:
        raise BackupArchiveError('Không thể đọc database backup.') from exc
    finally:
        if connection is not None:
            connection.close()


def _validate_live_upload_references(engine, uploads_path):
    inspector = inspect(engine)
    metadata = MetaData()
    root = Path(uploads_path).resolve()
    with engine.connect() as connection:
        for table_name in inspector.get_table_names():
            if not any(column['name'] == 'storage_key' for column in inspector.get_columns(table_name)):
                continue
            table = Table(table_name, metadata, autoload_with=engine)
            for storage_key in connection.execute(
                select(table.c.storage_key).where(table.c.storage_key.is_not(None))
            ).scalars():
                if not isinstance(storage_key, str):
                    raise BackupArchiveError('Database chứa storage key không hợp lệ.')
                relative = PurePosixPath(storage_key)
                if relative.is_absolute() or '..' in relative.parts or '\\' in storage_key:
                    raise BackupArchiveError('Database chứa đường dẫn file không hợp lệ.')
                path = (root / Path(*relative.parts)).resolve()
                if root not in path.parents or not path.is_file():
                    raise BackupArchiveError('Thiếu file đính kèm được database tham chiếu.')


def _encrypt_file(source_path, destination_path, passphrase):
    salt = os.urandom(_SALT_SIZE)
    nonce = os.urandom(_NONCE_SIZE)
    encryptor = Cipher(algorithms.AES(_derive_key(passphrase, salt)), modes.GCM(nonce)).encryptor()
    with Path(source_path).open('rb') as source, Path(destination_path).open('xb') as destination:
        os.chmod(destination_path, 0o600)
        destination.write(_MAGIC + salt + nonce)
        while True:
            block = source.read(_CHUNK_SIZE)
            if not block:
                break
            destination.write(encryptor.update(block))
        destination.write(encryptor.finalize())
        destination.write(encryptor.tag)


def _decrypt_file(source_path, destination_path, passphrase, max_plaintext_bytes):
    source_path = Path(source_path)
    header_size = len(_MAGIC) + _SALT_SIZE + _NONCE_SIZE
    if source_path.stat().st_size < header_size + _TAG_SIZE:
        raise BackupArchiveError('File backup quá ngắn hoặc không hợp lệ.')
    with source_path.open('rb') as source:
        header = source.read(header_size)
        if not header.startswith(_MAGIC):
            raise BackupArchiveError('Định dạng file backup không được hỗ trợ.')
        offset = len(_MAGIC)
        salt = header[offset:offset + _SALT_SIZE]
        offset += _SALT_SIZE
        nonce = header[offset:offset + _NONCE_SIZE]
        ciphertext_size = source_path.stat().st_size - header_size - _TAG_SIZE
        source.seek(-_TAG_SIZE, os.SEEK_END)
        tag = source.read(_TAG_SIZE)
        source.seek(header_size)
        decryptor = Cipher(
            algorithms.AES(_derive_key(passphrase, salt)),
            modes.GCM(nonce, tag),
        ).decryptor()
        written = 0
        try:
            with Path(destination_path).open('xb') as destination:
                os.chmod(destination_path, 0o600)
                remaining = ciphertext_size
                while remaining:
                    block = source.read(min(_CHUNK_SIZE, remaining))
                    if not block:
                        raise BackupArchiveError('File backup bị cắt cụt.')
                    remaining -= len(block)
                    plaintext = decryptor.update(block)
                    written += len(plaintext)
                    if written > max_plaintext_bytes:
                        raise BackupArchiveError('Gói backup vượt quá giới hạn giải nén.')
                    destination.write(plaintext)
                destination.write(decryptor.finalize())
        except InvalidTag as exc:
            Path(destination_path).unlink(missing_ok=True)
            raise BackupArchiveError('Mật khẩu sai hoặc file backup đã bị thay đổi.') from exc
        except OSError:
            Path(destination_path).unlink(missing_ok=True)
            raise
        except Exception:
            Path(destination_path).unlink(missing_ok=True)
            raise


def _safe_member_path(name):
    if not isinstance(name, str) or '\\' in name or '\x00' in name:
        raise BackupArchiveError('Gói backup chứa đường dẫn không hợp lệ.')
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or '..' in path.parts:
        raise BackupArchiveError('Gói backup chứa đường dẫn không an toàn.')
    if name != 'manifest.json' and path.parts[0] not in ('database', 'uploads'):
        raise BackupArchiveError('Gói backup chứa thành phần ngoài phạm vi cho phép.')
    return path


def _extract_and_verify(archive_path, destination, max_unpacked_bytes):
    destination = Path(destination)
    seen = set()
    unpacked = 0
    try:
        with tarfile.open(archive_path, mode='r:gz') as archive:
            for member in archive:
                relative = _safe_member_path(member.name)
                if member.name in seen or not member.isfile():
                    raise BackupArchiveError('Gói backup có mục trùng hoặc loại file không được hỗ trợ.')
                seen.add(member.name)
                unpacked += member.size
                if unpacked > max_unpacked_bytes:
                    raise BackupArchiveError('Gói backup vượt quá giới hạn giải nén.')
                target = destination.joinpath(*relative.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise BackupArchiveError('Không thể đọc một file trong gói backup.')
                with source, target.open('xb') as output:
                    shutil.copyfileobj(source, output, _CHUNK_SIZE)
    except (tarfile.TarError, OSError) as exc:
        if isinstance(exc, BackupArchiveError):
            raise
        raise BackupArchiveError('Gói backup bị lỗi hoặc không đọc được.') from exc

    manifest_path = destination / 'manifest.json'
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupArchiveError('Manifest backup không hợp lệ.') from exc
    if not isinstance(manifest, dict):
        raise BackupArchiveError('Manifest backup không hợp lệ.')
    if (manifest.get('format') != 'truck-management-backup'
            or manifest.get('format_version') != _FORMAT_VERSION
            or not isinstance(manifest.get('files'), list)):
        raise BackupArchiveError('Phiên bản hoặc cấu trúc backup không được hỗ trợ.')
    _validate_schema_revisions(manifest.get('schema_revisions'))

    expected_paths = set()
    if len(manifest['files']) > 100_000:
        raise BackupArchiveError('Gói backup có quá nhiều file.')
    for item in manifest['files']:
        if (not isinstance(item, dict) or not isinstance(item.get('path'), str)
                or not isinstance(item.get('size'), int) or item['size'] < 0
                or not isinstance(item.get('sha256'), str)
                or len(item['sha256']) != 64
                or any(char not in '0123456789abcdef' for char in item['sha256'])):
            raise BackupArchiveError('Manifest backup chứa thông tin file không hợp lệ.')
        relative = _safe_member_path(item.get('path', ''))
        if relative.parts[0] not in ('database', 'uploads') or item['path'] in expected_paths:
            raise BackupArchiveError('Manifest backup có đường dẫn trùng hoặc không hợp lệ.')
        expected_paths.add(item['path'])
        file_path = destination.joinpath(*relative.parts)
        if not file_path.is_file():
            raise BackupArchiveError('Gói backup bị thiếu file.')
        actual = _hash_file(file_path)
        if actual != {'size': item.get('size'), 'sha256': item.get('sha256')}:
            raise BackupArchiveError('Checksum backup không khớp.')
    if expected_paths != seen - {'manifest.json'}:
        raise BackupArchiveError('Manifest backup không khớp với nội dung gói.')

    database_relative = _safe_member_path(manifest.get('database_file', ''))
    if database_relative.parts[0] != 'database' or manifest.get('database_dialect') not in (
        'sqlite', 'postgresql'
    ):
        raise BackupArchiveError('Thông tin database trong backup không hợp lệ.')
    database_path = destination.joinpath(*database_relative.parts)
    if not database_path.is_file() or manifest['database_file'] not in expected_paths:
        raise BackupArchiveError('Gói backup thiếu database.')
    uploads_path = destination / 'uploads'
    uploads_path.mkdir(exist_ok=True)
    if manifest['database_dialect'] == 'sqlite':
        _validate_sqlite_database(database_path, uploads_path)
    else:
        from deploy.backup_database import verify_postgres_backup
        verify_postgres_backup(database_path)
    return manifest, database_path, uploads_path


@contextmanager
def open_backup_bundle(source_path, passphrase, max_unpacked_bytes):
    _validate_passphrase(passphrase)
    with tempfile.TemporaryDirectory(prefix='truck-backup-') as workspace:
        workspace = Path(workspace)
        archive_path = workspace / 'payload.tar.gz'
        extracted = workspace / 'extracted'
        extracted.mkdir()
        _decrypt_file(source_path, archive_path, passphrase, max_unpacked_bytes)
        manifest, database_path, uploads_path = _extract_and_verify(
            archive_path, extracted, max_unpacked_bytes
        )
        yield manifest, database_path, uploads_path


def create_backup_bundle(engine, uploads_directory, destination_path, passphrase):
    _validate_passphrase(passphrase)
    from deploy.backup_database import backup_database

    uploads_directory = Path(uploads_directory)
    destination_path = Path(destination_path)
    destination_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if destination_path.exists():
        raise BackupArchiveError('File đích backup đã tồn tại.')
    temporary_output = destination_path.parent / ('.' + destination_path.name + '.' + uuid.uuid4().hex)

    try:
        with tempfile.TemporaryDirectory(prefix='truck-backup-build-') as workspace:
            workspace = Path(workspace)
            payload = workspace / 'payload'
            (payload / 'database').mkdir(parents=True)
            staged_uploads = payload / 'uploads'
            if uploads_directory.exists():
                _reject_symlinks(uploads_directory)
                shutil.copytree(uploads_directory, staged_uploads)
            else:
                staged_uploads.mkdir()

            database_path = backup_database(engine, payload / 'database')
            if engine.dialect.name == 'sqlite':
                _validate_sqlite_database(database_path, staged_uploads)
            else:
                _validate_live_upload_references(engine, staged_uploads)

            files = []
            for path in sorted(payload.rglob('*')):
                if path.is_file():
                    relative = path.relative_to(payload).as_posix()
                    metadata = _hash_file(path)
                    files.append({'path': relative, **metadata})
            manifest = {
                'format': 'truck-management-backup',
                'format_version': _FORMAT_VERSION,
                'created_at': datetime.now(timezone.utc).isoformat(),
                'database_dialect': engine.dialect.name,
                'database_file': database_path.relative_to(payload).as_posix(),
                'schema_revisions': _schema_revisions(engine),
                'files': files,
            }
            manifest_path = payload / 'manifest.json'
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True),
                encoding='utf-8',
            )
            archive_path = workspace / 'payload.tar.gz'
            with tarfile.open(archive_path, mode='w:gz') as archive:
                archive.add(manifest_path, arcname='manifest.json')
                for item in files:
                    archive.add(payload / item['path'], arcname=item['path'], recursive=False)
            _encrypt_file(archive_path, temporary_output, passphrase)
        os.replace(temporary_output, destination_path)
    except Exception:
        temporary_output.unlink(missing_ok=True)
        raise
    return destination_path


def _database_path(engine, app_root):
    if engine.dialect.name != 'sqlite' or engine.url.database in (None, '', ':memory:'):
        raise BackupArchiveError('Đường dẫn database SQLite không thể thay thế an toàn.')
    path = Path(engine.url.database)
    return path.resolve() if path.is_absolute() else (Path(app_root).parent / path).resolve()


def _postgres_url(engine):
    url = engine.url
    return URL.create(
        'postgresql',
        username=url.username,
        host=url.host,
        port=url.port,
        database=url.database,
        query=url.query,
    ).render_as_string()


def _restore_postgres(engine, database_path, rollback_path):
    import subprocess

    url = _postgres_url(engine)
    environment = dict(os.environ, PGPASSWORD=engine.url.password or '')
    command = [
        'pg_restore', '--single-transaction', '--clean', '--if-exists',
        '--no-owner', '--exit-on-error', '--dbname', url, str(database_path),
    ]
    try:
        subprocess.run(command, env=environment, check=True)
    except subprocess.CalledProcessError as restore_error:
        try:
            subprocess.run(
                command[:-1] + [str(rollback_path)],
                env=environment,
                check=True,
            )
        except subprocess.CalledProcessError as rollback_error:
            raise RuntimeError(
                'Khôi phục thất bại và tự rollback database cũng thất bại; '
                'giữ nguyên web ở trạng thái dừng và cần xử lý thủ công.'
            ) from rollback_error
        raise RuntimeError('Khôi phục thất bại; database cũ đã được phục hồi.') from restore_error

def _swap_uploads(staged_uploads, uploads_directory):
    uploads_directory = Path(uploads_directory)
    old_uploads = uploads_directory.parent / ('.uploads-before-restore-' + uuid.uuid4().hex)
    moved_old = False
    if uploads_directory.exists():
        os.replace(uploads_directory, old_uploads)
        moved_old = True
    try:
        os.replace(staged_uploads, uploads_directory)
    except Exception:
        if moved_old and old_uploads.exists():
            os.replace(old_uploads, uploads_directory)
        raise
    return old_uploads if moved_old else None


def _restore_sqlite(engine, app_root, database_path):
    live_database = _database_path(engine, app_root)
    live_database.parent.mkdir(parents=True, exist_ok=True)
    staged_database = live_database.parent / ('.db-restore-' + uuid.uuid4().hex)
    transaction_directory = None
    try:
        shutil.copy2(database_path, staged_database)
        transaction_directory = Path(tempfile.mkdtemp(
            prefix='.truck-restore-', dir=str(live_database.parent)
        ))
    except Exception:
        staged_database.unlink(missing_ok=True)
        raise
    old_database = transaction_directory / live_database.name
    old_wal = transaction_directory / (live_database.name + '-wal')
    old_shm = transaction_directory / (live_database.name + '-shm')
    moved_database = False
    placed_database = False
    try:
        if live_database.exists():
            os.replace(live_database, old_database)
            moved_database = True
        for suffix, old_path in (('-wal', old_wal), ('-shm', old_shm)):
            sidecar = Path(str(live_database) + suffix)
            if sidecar.exists():
                os.replace(sidecar, old_path)
        os.replace(staged_database, live_database)
        placed_database = True
        return transaction_directory
    except Exception:
        try:
            if placed_database:
                live_database.unlink(missing_ok=True)
            if moved_database and old_database.exists():
                os.replace(old_database, live_database)
            for sidecar, old_path in (
                (Path(str(live_database) + '-wal'), old_wal),
                (Path(str(live_database) + '-shm'), old_shm),
            ):
                if old_path.exists():
                    os.replace(old_path, sidecar)
        except Exception as rollback_error:
            raise RuntimeError(
                f'Rollback DB thất bại; giữ nguyên file cũ tại {transaction_directory}.'
            ) from rollback_error
        try:
            shutil.rmtree(transaction_directory)
        except OSError as cleanup_error:
            raise RuntimeError(
                f'Rollback đã hoàn tất nhưng chưa dọn được thư mục tạm: {transaction_directory}.'
            ) from cleanup_error
        raise
    finally:
        staged_database.unlink(missing_ok=True)


def restore_backup_bundle(engine, uploads_directory, source_path, passphrase,
                          safety_backup_directory, app_root, max_unpacked_bytes):
    from app import db

    with open_backup_bundle(source_path, passphrase, max_unpacked_bytes) as (
        manifest, database_path, staged_uploads
    ):
        if manifest['database_dialect'] != engine.dialect.name:
            raise BackupArchiveError('Backup không cùng loại database với hệ thống hiện tại.')

        safety_backup_directory = Path(safety_backup_directory)
        safety_backup_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        safety_bundle = safety_backup_directory / (
            'pre-restore-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.tmbak'
        )
        create_backup_bundle(engine, uploads_directory, safety_bundle, passphrase)
        safety_database_path = None
        safety_bundle_context = None
        if engine.dialect.name == 'postgresql':
            safety_bundle_context = open_backup_bundle(
                safety_bundle, passphrase, max_unpacked_bytes
            )
            _, safety_database_path, _ = safety_bundle_context.__enter__()

        uploads_directory = Path(uploads_directory).resolve()
        uploads_directory.parent.mkdir(parents=True, exist_ok=True)
        staged_upload_copy = uploads_directory.parent / ('.uploads-restore-' + uuid.uuid4().hex)
        old_uploads = None
        uploads_swapped = False
        transaction_directory = None
        try:
            shutil.copytree(staged_uploads, staged_upload_copy)
            db.session.remove()
            engine.dispose()
            old_uploads = _swap_uploads(staged_upload_copy, uploads_directory)
            uploads_swapped = True
            if engine.dialect.name == 'postgresql':
                _restore_postgres(engine, database_path, safety_database_path)
            else:
                transaction_directory = _restore_sqlite(engine, app_root, database_path)
        except Exception:
            if uploads_swapped and uploads_directory.exists():
                shutil.rmtree(uploads_directory)
            if old_uploads is not None and old_uploads.exists():
                os.replace(old_uploads, uploads_directory)
            raise
        finally:
            if staged_upload_copy.exists():
                shutil.rmtree(staged_upload_copy)
            if safety_bundle_context is not None:
                safety_bundle_context.__exit__(None, None, None)
        if transaction_directory is not None:
            shutil.rmtree(transaction_directory)
        if old_uploads is not None and old_uploads.exists():
            shutil.rmtree(old_uploads)
        return safety_bundle
