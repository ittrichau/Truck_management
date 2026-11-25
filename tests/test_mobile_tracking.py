"""GPS authorization, session lifecycle, point validation and private APK distribution."""
import os
import re
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ['FLASK_ENV'] = 'testing'

from flask import g
from app import create_app, db
from app.models import User, Truck
from app.mobile_tracking import MobileTrackingState


class MobileTrackingTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app('testing')
        self.files = TemporaryDirectory()
        self.app.config.update(WTF_CSRF_ENABLED=False, RATELIMIT_ENABLED=False,
                               ANDROID_APK_PATH=str(Path(self.files.name) / 'test.apk'))
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.client = self.app.test_client()
        self.admin = self.user('admin', 'admin')
        self.manager = self.user('manager', 'manager')
        self.other_manager = self.user('other-manager', 'manager')
        self.driver = self.user('driver', 'driver', self.manager.id)
        self.other = self.user('other-driver', 'driver', self.other_manager.id)
        self.accountant = self.user('accountant', 'accountant', self.manager.id)
        self.truck = Truck(license_plate='GPS-001', manager_id=self.manager.id)
        self.other_truck = Truck(license_plate='GPS-002', manager_id=self.other_manager.id)
        db.session.add_all([self.truck, self.other_truck])
        db.session.flush()
        self.driver.current_truck_id = self.truck.id
        self.other.current_truck_id = self.other_truck.id
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()
        self.files.cleanup()

    def user(self, name, role, manager_id=None):
        user = User(username=name, full_name=name, role=role, password_hash='unused', manager_id=manager_id)
        db.session.add(user)
        db.session.flush()
        return user

    def login(self, user):
        g.pop('_login_user', None)
        with self.client.session_transaction() as session:
            session.clear()
            if user:
                session['_user_id'] = str(user.id)
                session['_fresh'] = True

    def issue(self, user=None):
        self.login(user or self.driver)
        response = self.client.post('/api/mobile/session')
        self.assertEqual(response.status_code, 200, response.data)
        return response.get_json()['token']

    def point(self, **changes):
        payload = dict(latitude=10.762622, longitude=106.660172, accuracy=12.5,
                       captured_at=datetime.utcnow().isoformat() + 'Z')
        payload.update(changes)
        return payload

    def post_point(self, token, payload=None):
        return self.client.post('/api/mobile/location', headers={'Authorization': 'Bearer ' + token},
                                json=self.point() if payload is None else payload)

    def state(self, user=None):
        db.session.expire_all()
        return db.session.get(MobileTrackingState, (user or self.driver).id)

    def test_only_admin_can_access_pages_and_download(self):
        Path(self.app.config['ANDROID_APK_PATH']).write_bytes(b'PK\x03\x04test-apk')
        for user, expected in ((self.admin, 200), (self.manager, 403), (self.accountant, 403),
                               (self.driver, 403), (None, 302)):
            self.login(user)
            for path in ('/admin/android', '/admin/android/download', '/admin/gps'):
                with self.subTest(user=user, path=path):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, expected)
                    self.assertIn('no-store', response.headers['Cache-Control'])
                    if path.endswith('/download') and expected == 200:
                        self.assertEqual(response.mimetype, 'application/vnd.android.package-archive')
                        self.assertIn('attachment', response.headers['Content-Disposition'])
                        self.assertEqual(response.data, b'PK\x03\x04test-apk')
                    response.close()

    def test_missing_apk_is_explicit_and_menu_is_admin_only(self):
        self.login(self.admin)
        self.assertIn('Chưa có bản APK'.encode(), self.client.get('/admin/android').data)
        self.assertEqual(self.client.get('/admin/android/download').status_code, 404)
        for user in (self.admin, self.manager, self.accountant, self.driver):
            self.login(user)
            page = self.client.get('/profile').get_data(as_text=True)
            self.assertEqual('/admin/android' in page, user.is_admin())
            self.assertEqual('/admin/gps' in page, user.is_admin())

    def test_driver_session_and_bearer_work_without_web_cookie(self):
        token = self.issue()
        state = self.state()
        self.assertNotEqual(state.token_digest, token)
        self.assertEqual(state.token_digest, state.digest(token))
        self.login(None)
        response = self.post_point(token, self.point(user_id=self.other.id, truck_id=self.other_truck.id))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()['accepted'])
        self.assertEqual(self.state().latitude, 10.762622)
        self.assertEqual(self.state().truck_id, self.truck.id)
        self.assertIsNone(db.session.get(MobileTrackingState, self.other.id))

    def test_cookie_alone_never_authorizes_gps(self):
        self.issue()
        self.assertEqual(self.client.post('/api/mobile/location', json=self.point()).status_code, 401)
        self.assertEqual(self.client.post('/api/mobile/stop').status_code, 401)

    def test_rate_limits_are_scoped_by_authenticated_user_on_shared_network(self):
        from app.routes.mobile import gps_rate_key
        driver_token = self.issue(self.driver)
        other_token = self.issue(self.other)
        keys = []
        for token in (driver_token, other_token, 'invalid-token'):
            with self.app.test_request_context('/api/mobile/location',
                    headers={'Authorization': 'Bearer ' + token}, environ_base={'REMOTE_ADDR': '10.0.0.1'}):
                keys.append(gps_rate_key())
        self.assertEqual(keys, ['gps-user:' + str(self.driver.id), 'gps-user:' + str(self.other.id),
                                'gps-ip:10.0.0.1'])

    def test_admin_can_test_without_assigned_truck(self):
        token = self.issue(self.admin)
        self.assertEqual(self.post_point(token).status_code, 200)
        self.assertIsNone(self.state(self.admin).truck_id)
        self.assertIn('Admin thử'.encode(), self.client.get('/admin/gps').data)

    def test_other_roles_and_unassigned_driver_cannot_issue(self):
        for user in (self.manager, self.accountant, None):
            self.login(user)
            self.assertEqual(self.client.post('/api/mobile/session').status_code, 403 if user else 401)
        self.driver.current_truck_id = None
        db.session.commit()
        self.login(self.driver)
        self.assertEqual(self.client.post('/api/mobile/session').status_code, 403)

    def test_csrf_is_required_for_issuing_session_but_not_bearer_ingestion(self):
        self.app.config['WTF_CSRF_ENABLED'] = True
        self.login(self.driver)
        self.assertEqual(self.client.post('/api/mobile/session').status_code, 400)
        html = self.client.get('/profile').get_data(as_text=True)
        csrf = re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)
        response = self.client.post('/api/mobile/session', headers={'X-CSRFToken': csrf})
        self.assertEqual(response.status_code, 200)
        token = response.get_json()['token']
        self.login(None)
        self.assertEqual(self.post_point(token).status_code, 200)
        self.assertEqual(self.client.post('/api/mobile/stop', headers={'Authorization': 'Bearer ' + token}).status_code, 200)

    def test_restart_rotates_token_and_clears_previous_point(self):
        old = self.issue()
        self.post_point(old)
        new = self.issue()
        self.assertNotEqual(old, new)
        self.assertEqual(self.post_point(old).status_code, 401)
        self.assertIsNone(self.state().latitude)
        self.assertEqual(self.post_point(new).status_code, 200)
        self.assertEqual(MobileTrackingState.query.count(), 1)

    def test_stop_revokes_and_preserves_last_point(self):
        token = self.issue()
        self.post_point(token)
        response = self.client.post('/api/mobile/stop', headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.state().tracking_active)
        self.assertIsNone(self.state().token_digest)
        self.assertIsNotNone(self.state().latitude)
        self.assertEqual(self.post_point(token).status_code, 401)

    def test_expired_session_rejected(self):
        token = self.issue()
        self.state().expires_at = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        self.assertEqual(self.post_point(token).status_code, 401)

    def test_disabled_user_password_role_or_assignment_changes_reject_token(self):
        changes = ((self.driver, 'is_active', False), (self.driver, 'password_hash', 'changed'),
                   (self.driver, 'role', 'manager'), (self.driver, 'current_truck_id', None),
                   (self.truck, 'is_active', False), (self.truck, 'manager_id', self.other_manager.id),
                   (self.manager, 'is_active', False), (self.driver, 'manager_id', self.other_manager.id))
        for obj, field, value in changes:
            with self.subTest(field=field, obj=type(obj).__name__):
                token = self.issue()
                original = getattr(obj, field)
                setattr(obj, field, value)
                db.session.commit()
                self.login(None)
                self.assertEqual(self.post_point(token).status_code, 401)
                setattr(obj, field, original)
                db.session.commit()

    def test_invalid_points_do_not_overwrite_valid_point(self):
        token = self.issue()
        self.post_point(token)
        invalid = (dict(latitude=True), dict(latitude='10'), dict(latitude=91), dict(latitude=10**400), dict(latitude=float('nan')),
                   dict(longitude=float('inf')), dict(longitude=-181), dict(accuracy=-1),
                   dict(accuracy=None), dict(captured_at='invalid'), dict(captured_at='2026-11-20T10:00:00'),
                   dict(captured_at=(datetime.utcnow() + timedelta(hours=1)).isoformat() + 'Z'),
                   dict(captured_at=(datetime.utcnow() - timedelta(hours=1)).isoformat() + 'Z'))
        for change in invalid:
            with self.subTest(change=change):
                self.assertEqual(self.post_point(token, self.point(**change)).status_code, 400)
                self.assertEqual(self.state().latitude, 10.762622)
        for payload in ([], 'bad', {'latitude': 1}):
            self.assertEqual(self.post_point(token, payload).status_code, 400)
        response = self.client.post('/api/mobile/location', data='not-json',
                                    headers={'Authorization': 'Bearer ' + token}, content_type='application/json')
        self.assertEqual(response.status_code, 400)

    def test_oversized_payload_rejected(self):
        token = self.issue()
        self.assertEqual(self.post_point(token, self.point(extra='x' * 5000)).status_code, 413)

    def test_delayed_or_duplicate_points_never_overwrite_newer_location(self):
        token = self.issue()
        timestamp = datetime.utcnow()
        current = self.point(captured_at=timestamp.isoformat() + 'Z')
        self.assertTrue(self.post_point(token, current).get_json()['accepted'])
        self.assertFalse(self.post_point(token, current).get_json()['accepted'])
        older = self.point(latitude=20, captured_at=(timestamp - timedelta(seconds=1)).isoformat() + 'Z')
        self.assertFalse(self.post_point(token, older).get_json()['accepted'])
        self.assertEqual(self.state().latitude, current['latitude'])

    def test_point_before_current_session_is_rejected(self):
        token = self.issue()
        payload = self.point(captured_at=(datetime.utcnow() - timedelta(minutes=5)).isoformat() + 'Z')
        self.assertEqual(self.post_point(token, payload).status_code, 400)

    def test_admin_sees_fresh_stale_stopped_states_without_secrets(self):
        token = self.issue()
        self.post_point(token)
        self.login(self.admin)
        html = self.client.get('/admin/gps').get_data(as_text=True)
        self.assertIn('Đang cập nhật', html)
        self.assertIn('10.762622', html)
        self.assertNotIn(token, html)
        self.assertNotIn(self.state().token_digest, html)
        self.state().captured_at = datetime.utcnow() - timedelta(minutes=4)
        db.session.commit()
        self.assertIn('Chờ / mất cập nhật', self.client.get('/admin/gps').get_data(as_text=True))
        self.state().tracking_active = False
        db.session.commit()
        self.assertIn('Đã dừng / hết phiên', self.client.get('/admin/gps').get_data(as_text=True))


class MobileMigrationTests(unittest.TestCase):
    def test_upgrade_downgrade_preserve_existing_business_tables(self):
        from unittest.mock import patch
        from flask_migrate import upgrade, downgrade
        from sqlalchemy import inspect, text
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        migration_dir = str(Path(__file__).resolve().parents[1] / 'migrations')
        config = Config()
        config.set_main_option('script_location', migration_dir)
        self.assertEqual(ScriptDirectory.from_config(config).get_heads(), ['d8e9f0a1b2c3'])
        with TemporaryDirectory() as directory:
            uri = 'sqlite:///' + str(Path(directory) / 'migration.db').replace('\\', '/')
            from config import TestingConfig
            with patch.object(TestingConfig, 'SQLALCHEMY_DATABASE_URI', uri):
                app = create_app('testing')
            with app.app_context():
                upgrade(directory=migration_dir, revision='b8d2c4f6a091')
                db.session.execute(text("INSERT INTO users (username, password_hash, full_name, role, is_active) "
                                        "VALUES ('gps-migration', 'hash', 'Keep me', 'admin', 1)"))
                db.session.commit()
                baseline = set(inspect(db.engine).get_table_names())
                upgrade(directory=migration_dir)
                self.assertEqual(set(inspect(db.engine).get_table_names()), baseline | {'mobile_tracking_states'})
                db.session.execute(text("INSERT INTO mobile_tracking_states "
                    "(user_id, credential_digest, expires_at, started_at, tracking_active) "
                    "VALUES (1, 'hash', '2026-11-21', '2026-11-20', 0)"))
                db.session.commit()
                downgrade(directory=migration_dir, revision='b8d2c4f6a091')
                self.assertEqual(set(inspect(db.engine).get_table_names()), baseline)
                self.assertEqual(db.session.execute(text('SELECT full_name FROM users')).scalar(), 'Keep me')
                db.session.remove()
                db.engine.dispose()

    def test_merge_upgrades_from_each_branch_preserve_existing_data(self):
        from unittest.mock import patch
        from flask_migrate import upgrade
        from sqlalchemy import inspect, text
        from config import TestingConfig
        migration_dir = str(Path(__file__).resolve().parents[1] / 'migrations')
        for branch in ('c1d2e3f4a5b6', 'c7e8f901a2b3'):
            with self.subTest(branch=branch), TemporaryDirectory() as directory:
                uri = 'sqlite:///' + str(Path(directory) / 'merge.db').replace('\\', '/')
                with patch.object(TestingConfig, 'SQLALCHEMY_DATABASE_URI', uri):
                    app = create_app('testing')
                with app.app_context():
                    try:
                        upgrade(directory=migration_dir, revision=branch)
                        db.session.execute(text("INSERT INTO users (id, username, password_hash, full_name, role, is_active) "
                                                "VALUES (1, 'merge-admin', 'hash', 'Keep me', 'admin', 1)"))
                        db.session.execute(text("INSERT INTO trucks (id, license_plate, inspection_date, inspection_expiry_months) "
                                                "VALUES (1, 'MERGE-001', '2026-01-31', 1)"))
                        if branch == 'c1d2e3f4a5b6':
                            db.session.execute(text("INSERT INTO mobile_tracking_states "
                                "(user_id, credential_digest, expires_at, started_at, tracking_active, latitude, longitude) "
                                "VALUES (1, 'hash', '2026-11-26', '2026-11-25', 0, 10.762622, 106.660172)"))
                        else:
                            db.session.execute(text("UPDATE trucks SET inspection_expires_on='2028-02-29' WHERE id=1"))
                        db.session.commit()
                        upgrade(directory=migration_dir)
                        self.assertEqual(db.session.execute(text('SELECT version_num FROM alembic_version')).scalars().all(),
                                         ['d8e9f0a1b2c3'])
                        self.assertIn('mobile_tracking_states', inspect(db.engine).get_table_names())
                        expiry = db.session.execute(text('SELECT inspection_expires_on FROM trucks WHERE id=1')).scalar()
                        self.assertEqual(expiry, '2026-02-28' if branch == 'c1d2e3f4a5b6' else '2028-02-29')
                        self.assertEqual(db.session.execute(text('SELECT full_name FROM users WHERE id=1')).scalar(), 'Keep me')
                        if branch == 'c1d2e3f4a5b6':
                            self.assertEqual(tuple(db.session.execute(text('SELECT latitude, longitude FROM mobile_tracking_states')).one()),
                                             (10.762622, 106.660172))
                    finally:
                        db.session.remove()
                        db.engine.dispose()


if __name__ == '__main__':
    unittest.main()
