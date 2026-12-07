"""Separate insurance dates, expired-first ordering, and migration safety."""
from datetime import date, timedelta
import unittest
from unittest.mock import patch

from flask import g, template_rendered
from flask_migrate import downgrade, upgrade
from sqlalchemy import inspect, text

import test_truck_insurance as fixtures
from test_truck_document_expiries import DateFields
from app import create_app, db
from app.models import Truck, User
from config import TestingConfig


class TruckListUpdateTests(unittest.TestCase):
    setUp = fixtures.TruckInsuranceTests.setUp
    tearDown = fixtures.TruckInsuranceTests.tearDown
    edit_form = fixtures.TruckInsuranceTests.edit_form

    def login(self, user):
        g.pop('_login_user', None)
        fixtures.TruckInsuranceTests.login(self, user)

    def test_each_document_expiring_today_or_earlier_puts_truck_first(self):
        today = date.today()
        columns = ('inspection_expires_on', 'permit_expires_on',
                   'body_insurance_expiry_date', 'insurance_expiry_date')
        for column in columns:
            for days in (-1, 0, 1, None):
                with self.subTest(column=column, days=days):
                    truck = Truck(**{column: today + timedelta(days=days) if days is not None else None})
                    self.assertEqual(truck.has_expired_documents(today), days is not None and days <= 0)

    def test_list_groups_expired_first_keeps_plate_order_and_scope_without_writes(self):
        today = date.today()
        self.truck.license_plate = 'B-VALID'
        self.truck.inspection_expires_on = self.truck.permit_expires_on = None
        self.truck.insurance_expiry_date = today + timedelta(days=1)
        other = User(username='other-list-manager', full_name='Other', role='manager', password_hash='unused')
        db.session.add(other); db.session.flush()
        rows = [
            Truck(license_plate='A-MISSING', manager_id=self.manager.id),
            Truck(license_plate='Y-EXPIRED', manager_id=self.manager.id,
                  insurance_expiry_date=today - timedelta(days=1)),
            Truck(license_plate='C-TODAY', manager_id=self.manager.id, body_insurance_expiry_date=today),
            Truck(license_plate='D-INACTIVE', manager_id=self.manager.id, is_active=False,
                  inspection_expires_on=today - timedelta(days=1)),
            Truck(license_plate='E-FOREIGN', manager_id=other.id, permit_expires_on=today),
        ]
        db.session.add_all(rows); db.session.commit()
        before = db.session.execute(text('SELECT * FROM trucks ORDER BY id')).all()
        captured = []
        def capture(sender, template, context, **extra):
            captured.append(context['truck_data'])
        with template_rendered.connected_to(capture, self.app):
            response = self.client.get('/trucks')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['truck'].license_plate for item in captured[0]],
                         ['C-TODAY', 'Y-EXPIRED', 'A-MISSING', 'B-VALID'])
        self.assertEqual(captured[0][-1]['current_driver'].id, self.driver.id)
        self.assertEqual(db.session.execute(text('SELECT * FROM trucks ORDER BY id')).all(), before)

    def test_create_saves_two_independent_insurance_dates(self):
        response = self.client.post('/trucks/create', data={
            'license_plate': 'TWO-POLICIES', 'insurance_expiry_date': '2027-01-02',
            'body_insurance_expiry_date': '2028-02-29',
        })
        self.assertEqual(response.status_code, 302)
        truck = Truck.query.filter_by(license_plate='TWO-POLICIES').one()
        self.assertEqual(truck.insurance_expiry_date, date(2027, 1, 2))
        self.assertEqual(truck.body_insurance_expiry_date, date(2028, 2, 29))

    def test_edit_body_insurance_preserves_personnel_date_and_driver(self):
        form = self.edit_form()
        del form['insurance_expiry_date']
        form['body_insurance_expiry_date'] = '2028-02-29'
        self.assertEqual(self.client.post(f'/trucks/{self.truck.id}/edit', data=form).status_code, 302)
        db.session.expire_all()
        self.assertEqual(self.truck.insurance_expiry_date, date(2027, 3, 20))
        self.assertEqual(self.truck.body_insurance_expiry_date, date(2028, 2, 29))
        self.assertEqual(self.driver.current_truck_id, self.truck.id)
        html = self.client.get(f'/trucks/{self.truck.id}/edit').get_data(as_text=True)
        fields = DateFields(html).inputs
        self.assertEqual(fields['insurance_expiry_date']['value'], '2027-03-20')
        self.assertEqual(fields['body_insurance_expiry_date']['value'], '2028-02-29')
        self.assertIn('Ngày hết hạn bảo hiểm nhân sự', html)
        self.assertIn('Ngày hết hạn bảo hiểm thân xe', html)

    def test_omitted_body_date_preserves_it_and_blank_clears_only_body(self):
        self.truck.body_insurance_expiry_date = date(2028, 2, 29); db.session.commit()
        form = self.edit_form()
        self.assertEqual(self.client.post(f'/trucks/{self.truck.id}/edit', data=form).status_code, 302)
        self.assertEqual(self.truck.body_insurance_expiry_date, date(2028, 2, 29))
        form['body_insurance_expiry_date'] = ''
        self.assertEqual(self.client.post(f'/trucks/{self.truck.id}/edit', data=form).status_code, 302)
        self.assertIsNone(self.truck.body_insurance_expiry_date)
        self.assertEqual(self.truck.insurance_expiry_date, date(2028, 2, 29))

    def test_invalid_body_date_rejects_create_and_whole_edit_preserving_input(self):
        for value in ('2027-02-29', '2026-13-01', '2026-1-1', 'bad-date'):
            with self.subTest(value=value):
                form = self.edit_form()
                form.update(license_plate='INVALID-BODY', body_insurance_expiry_date=value,
                            current_driver_id='')
                for path in ('/trucks/create', f'/trucks/{self.truck.id}/edit'):
                    response = self.client.post(path, data=form)
                    self.assertEqual(response.status_code, 200)
                    html = response.get_data(as_text=True)
                    self.assertIn('Ngày hết hạn bảo hiểm thân xe không hợp lệ.', html)
                    self.assertEqual(DateFields(html).inputs['insurance_expiry_date']['value'], '2028-02-29')
                db.session.expire_all()
                self.assertIsNone(Truck.query.filter_by(license_plate='INVALID-BODY').first())
                self.assertEqual(self.truck.insurance_expiry_date, date(2027, 3, 20))
                self.assertIsNone(self.truck.body_insurance_expiry_date)
                self.assertEqual(self.driver.current_truck_id, self.truck.id)

    def test_body_expiry_boundaries_and_independent_columns(self):
        self.truck.inspection_expires_on = self.truck.permit_expires_on = None
        self.truck.insurance_expiry_date = date(2028, 3, 4)
        for days, label in ((None, 'Chưa nhập'), (-1, 'Quá hạn 1 ngày'), (0, 'Hết hạn hôm nay'),
                            (1, 'Còn 1 ngày'), (15, 'Còn 15 ngày'), (16, None)):
            with self.subTest(days=days):
                self.truck.body_insurance_expiry_date = date.today() + timedelta(days=days) if days is not None else None
                db.session.commit()
                self.assertEqual(self.truck.body_insurance_days_until_expiry(), days)
                html = self.client.get('/trucks').get_data(as_text=True)
                self.assertIn('Hết hạn bảo hiểm thân xe', html)
                self.assertIn('Hết hạn bảo hiểm nhân sự', html)
                self.assertIn('04/03/2028', html)
                if label: self.assertIn(label, html)
                else: self.assertNotIn('Còn 16 ngày', html)

    def test_body_date_obeys_existing_access_and_csrf(self):
        other = User(username='body-other-manager', full_name='Other', role='manager', password_hash='unused')
        db.session.add(other); db.session.commit()
        form = self.edit_form(); form['body_insurance_expiry_date'] = '2028-02-29'
        self.login(other)
        self.assertEqual(self.client.post(f'/trucks/{self.truck.id}/edit', data=form).status_code, 404)
        self.login(self.driver)
        self.assertEqual(self.client.post(f'/trucks/{self.truck.id}/edit', data=form).status_code, 302)
        self.assertEqual(self.client.post('/trucks/create', data={**form, 'license_plate': 'BLOCKED-BODY'}).status_code, 302)
        self.login(self.manager); self.app.config['WTF_CSRF_ENABLED'] = True
        self.assertEqual(self.client.post(f'/trucks/{self.truck.id}/edit', data=form).status_code, 400)
        self.assertIsNone(self.truck.body_insurance_expiry_date)
        self.assertEqual(self.driver.current_truck_id, self.truck.id)


class BodyInsuranceMigrationTests(unittest.TestCase):
    def setUp(self):
        with patch('app.get_config', return_value=TestingConfig):
            self.app = create_app('testing')
        self.context = self.app.app_context(); self.context.push()
        self.assertEqual(str(db.engine.url), 'sqlite:///:memory:')
        upgrade(directory=fixtures.MIGRATIONS, revision='f1a2b3c4d5e6')
        with db.engine.begin() as connection:
            connection.execute(text("INSERT INTO trucks (id, license_plate, insurance_expiry_date, is_active) VALUES (1, 'OLD-PERSONNEL', '2028-02-29', 1), (2, 'INACTIVE', NULL, 0)"))
            connection.execute(text("INSERT INTO users (id, username, full_name, password_hash, role, current_truck_id) VALUES (1, 'body-legacy-driver', 'Driver', 'unused', 'driver', 1)"))

    def tearDown(self):
        db.session.remove(); db.drop_all(); db.engine.dispose(); self.context.pop()

    def test_upgrade_and_empty_rollback_preserve_every_legacy_value_and_assignment(self):
        with db.engine.connect() as connection:
            before = connection.execute(text('SELECT * FROM trucks ORDER BY id')).mappings().all()
        upgrade(directory=fixtures.MIGRATIONS)
        with db.engine.connect() as connection:
            after = connection.execute(text('SELECT * FROM trucks ORDER BY id')).mappings().all()
            for old, new in zip(before, after, strict=True):
                self.assertEqual({key: new[key] for key in old}, dict(old))
                self.assertIsNone(new['body_insurance_expiry_date'])
            self.assertEqual(connection.execute(text('SELECT current_truck_id FROM users')).scalar_one(), 1)
        downgrade(directory=fixtures.MIGRATIONS, revision='f1a2b3c4d5e6')
        self.assertNotIn('body_insurance_expiry_date', {c['name'] for c in inspect(db.engine).get_columns('trucks')})
        upgrade(directory=fixtures.MIGRATIONS)
        self.assertEqual(db.session.get(Truck, 1).insurance_expiry_date, date(2028, 2, 29))

    def test_rollback_refuses_to_drop_body_dates_even_on_inactive_trucks(self):
        upgrade(directory=fixtures.MIGRATIONS)
        with db.engine.begin() as connection:
            connection.execute(text("UPDATE trucks SET body_insurance_expiry_date='2029-01-31' WHERE id=2"))
        with self.assertRaises(SystemExit):
            downgrade(directory=fixtures.MIGRATIONS, revision='f1a2b3c4d5e6')
        with db.engine.connect() as connection:
            self.assertEqual(connection.execute(text('SELECT body_insurance_expiry_date FROM trucks WHERE id=2')).scalar_one(), '2029-01-31')
            self.assertEqual(connection.execute(text('SELECT version_num FROM alembic_version')).scalar_one(), 'a2b3c4d5e6f7')


if __name__ == '__main__':
    unittest.main()
