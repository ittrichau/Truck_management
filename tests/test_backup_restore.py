import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

os.environ['FLASK_ENV'] = 'testing'

from flask import g
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from werkzeug.datastructures import FileStorage

from app import create_app, db
from app.backup_archives import (
    BackupArchiveError,
    _encrypt_file,
    create_backup_bundle,
    open_backup_bundle,
    restore_backup_bundle,
)
from app.models import ActivityLog, User


class BackupArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.uploads = self.root / 'uploads'
        (self.uploads / 'phoi' / '1').mkdir(parents=True)
        (self.uploads / 'phoi' / '1' / 'photo.jpg').write_bytes(b'private-image-content')
        self.source_database = self.root / 'source.sqlite3'
        self.source_engine = create_engine(URL.create('sqlite', database=str(self.source_database)))
        self.extra_engines = []
        with self.source_engine.begin() as connection:
            connection.execute(text('CREATE TABLE records (amount INTEGER NOT NULL)'))
            connection.execute(text('INSERT INTO records VALUES (350000)'))
            connection.execute(text('CREATE TABLE file_refs (storage_key TEXT NOT NULL)'))
            connection.execute(text("INSERT INTO file_refs VALUES ('phoi/1/photo.jpg')"))
        self.bundle = self.root / 'backup.tmbak'
        self.password = 'A-long-backup-passphrase-2026'
        self.app = create_app('testing')
        self.app_context = self.app.app_context()
        self.app_context.push()

    def tearDown(self):
        db.session.remove()
        self.source_engine.dispose()
        for engine in self.extra_engines:
            engine.dispose()
        self.app_context.pop()
        self.temporary.cleanup()

    def test_backup_is_encrypted_and_contains_database_and_uploads(self):
        create_backup_bundle(self.source_engine, self.uploads, self.bundle, self.password)

        encrypted = self.bundle.read_bytes()
        self.assertTrue(encrypted.startswith(b'TRUCKBACKUP\x00\x01'))
        self.assertNotIn(b'private-image-content', encrypted)
        with open_backup_bundle(self.bundle, self.password, 1024 * 1024) as (
            manifest, database_path, restored_uploads
        ):
            self.assertEqual(manifest['database_dialect'], 'sqlite')
            connection = sqlite3.connect(database_path)
            try:
                self.assertEqual(connection.execute('SELECT amount FROM records').fetchone()[0], 350000)
            finally:
                connection.close()
            self.assertEqual(
                (restored_uploads / 'phoi' / '1' / 'photo.jpg').read_bytes(),
                b'private-image-content',
            )

    def test_wrong_password_and_tampered_bundle_are_rejected(self):
        create_backup_bundle(self.source_engine, self.uploads, self.bundle, self.password)
        with self.assertRaises(BackupArchiveError):
            with open_backup_bundle(self.bundle, 'a-different-long-passphrase', 1024 * 1024):
                pass

        damaged = bytearray(self.bundle.read_bytes())
        damaged[-1] ^= 0x01
        damaged_path = self.root / 'damaged.tmbak'
        damaged_path.write_bytes(damaged)
        with self.assertRaises(BackupArchiveError):
            with open_backup_bundle(damaged_path, self.password, 1024 * 1024):
                pass

    def test_backup_fails_if_database_references_a_missing_upload(self):
        (self.uploads / 'phoi' / '1' / 'photo.jpg').unlink()
        with self.assertRaisesRegex(BackupArchiveError, 'Thiếu file đính kèm'):
            create_backup_bundle(self.source_engine, self.uploads, self.bundle, self.password)
        self.assertFalse(self.bundle.exists())

    def test_path_traversal_archive_is_rejected(self):
        import tarfile

        raw_archive = self.root / 'unsafe.tar.gz'
        payload = self.root / 'payload.txt'
        payload.write_text('unsafe', encoding='utf-8')
        with tarfile.open(raw_archive, 'w:gz') as archive:
            archive.add(payload, arcname='../outside.txt')
        unsafe_bundle = self.root / 'unsafe.tmbak'
        _encrypt_file(raw_archive, unsafe_bundle, self.password)

        with self.assertRaises(BackupArchiveError):
            with open_backup_bundle(unsafe_bundle, self.password, 1024 * 1024):
                pass

    def test_restore_replaces_database_and_uploads_and_keeps_recovery_copy(self):
        target_database = self.root / 'target.sqlite3'
        target_engine = create_engine(URL.create('sqlite', database=str(target_database)))
        self.extra_engines.append(target_engine)
        old_uploads = self.root / 'target-uploads'
        old_uploads.mkdir()
        (old_uploads / 'old.jpg').write_bytes(b'old-image')
        with target_engine.begin() as connection:
            connection.execute(text('CREATE TABLE records (amount INTEGER NOT NULL)'))
            connection.execute(text('INSERT INTO records VALUES (1)'))
            connection.execute(text('CREATE TABLE file_refs (storage_key TEXT NOT NULL)'))
            connection.execute(text("INSERT INTO file_refs VALUES ('old.jpg')"))
        create_backup_bundle(self.source_engine, self.uploads, self.bundle, self.password)

        recovery = restore_backup_bundle(
            target_engine,
            old_uploads,
            self.bundle,
            self.password,
            self.root / 'pre-restore',
            self.root / 'app',
            1024 * 1024,
        )

        connection = sqlite3.connect(target_database)
        try:
            self.assertEqual(connection.execute('SELECT amount FROM records').fetchone()[0], 350000)
        finally:
            connection.close()
        self.assertEqual(
            (old_uploads / 'phoi' / '1' / 'photo.jpg').read_bytes(),
            b'private-image-content',
        )
        self.assertTrue(recovery.is_file())

    def test_restore_failure_removes_imported_uploads_when_no_old_directory_existed(self):
        target_database = self.root / 'failed-target.sqlite3'
        target_engine = create_engine(URL.create('sqlite', database=str(target_database)))
        self.extra_engines.append(target_engine)
        target_uploads = self.root / 'new-target-uploads'
        with target_engine.begin() as connection:
            connection.execute(text('CREATE TABLE records (amount INTEGER NOT NULL)'))
            connection.execute(text('INSERT INTO records VALUES (1)'))
        create_backup_bundle(self.source_engine, self.uploads, self.bundle, self.password)

        with patch('app.backup_archives._restore_sqlite', side_effect=RuntimeError('restore failed')):
            with self.assertRaisesRegex(RuntimeError, 'restore failed'):
                restore_backup_bundle(
                    target_engine,
                    target_uploads,
                    self.bundle,
                    self.password,
                    self.root / 'failed-pre-restore',
                    self.root / 'app',
                    1024 * 1024,
                )

        self.assertFalse(target_uploads.exists())
        connection = sqlite3.connect(target_database)
        try:
            self.assertEqual(connection.execute('SELECT amount FROM records').fetchone()[0], 1)
        finally:
            connection.close()


class BackupRouteTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = create_app('testing')
        self.app.instance_path = str(Path(self.temporary.name) / 'instance')
        Path(self.app.instance_path).mkdir()
        self.app.config.update(
            WTF_CSRF_ENABLED=False,
            RATELIMIT_ENABLED=False,
            PHOI_ATTACHMENT_UPLOAD_FOLDER=str(Path(self.temporary.name) / 'uploads'),
        )
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.client = self.app.test_client()
        self.admin = self.create_user('backup-admin', 'admin')
        manager = self.create_user('backup-manager', 'manager')
        self.accountant = self.create_user('backup-accountant', 'accountant', manager.id)

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.context.pop()
        self.temporary.cleanup()

    @staticmethod
    def create_user(username, role, manager_id=None):
        user = User(
            username=username,
            full_name=username,
            role=role,
            password_hash='unused',
            manager_id=manager_id,
        )
        db.session.add(user)
        db.session.commit()
        return user

    def login(self, user):
        g.pop('_login_user', None)
        with self.client.session_transaction() as session:
            session.clear()
            session['_user_id'] = str(user.id)
            session['_fresh'] = True

    def test_backup_page_and_download_are_admin_only(self):
        self.login(self.accountant)
        self.assertEqual(self.client.get('/admin/backups').status_code, 403)
        self.assertEqual(
            self.client.post('/admin/backups/download').status_code,
            403,
        )

        self.login(self.admin)
        self.assertEqual(self.client.get('/admin/backups').status_code, 200)
        response = self.client.post(
            '/admin/backups/download',
            data={
                'backup_password': 'A-long-backup-passphrase-2026',
                'backup_password_confirmation': 'A-long-backup-passphrase-2026',
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'application/octet-stream')
        self.assertTrue(response.data.startswith(b'TRUCKBACKUP\x00\x01'))
        self.assertNotIn(
            'A-long-backup-passphrase-2026',
            ' '.join((log.details or '') for log in ActivityLog.query.all()),
        )
        response.close()

    def test_import_rejects_accountant_before_processing_upload(self):
        self.login(self.accountant)
        response = self.client.post(
            '/admin/backups/import',
            data={'backup_password': 'A-long-backup-passphrase-2026'},
        )
        self.assertEqual(response.status_code, 403)

    def test_admin_can_upload_and_validate_backup_without_restoring_it(self):
        self.login(self.admin)
        page = self.client.get('/admin/backups')
        token = re.search(
            rb'name="csrf_token" value="([^"]+)"',
            page.data,
        ).group(1).decode('ascii')
        bundle = Path(self.temporary.name) / 'source.tmbak'
        create_backup_bundle(
            db.engine,
            self.app.config['PHOI_ATTACHMENT_UPLOAD_FOLDER'],
            bundle,
            'A-long-backup-passphrase-2026',
        )

        with bundle.open('rb') as source:
            response = self.client.post(
                '/admin/backups/import',
                data={
                    'csrf_token': token,
                    'backup_password': 'A-long-backup-passphrase-2026',
                    'backup_file': FileStorage(
                        stream=source,
                        filename='source.tmbak',
                        content_type='application/octet-stream',
                    ),
                },
                content_type='multipart/form-data',
            )
        self.assertEqual(response.status_code, 302)
        staged_files = list((Path(self.app.instance_path) / 'backups' / 'imports').glob('*.tmbak'))
        self.assertEqual(len(staged_files), 1)
        staged = staged_files[0]
        with open_backup_bundle(
            staged,
            'A-long-backup-passphrase-2026',
            self.app.config['BACKUP_MAX_UNPACKED_BYTES'],
        ):
            pass


if __name__ == '__main__':
    unittest.main()
