"""Borrowed drivers get access to their assigned trip, without sharing tenant catalogs."""
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from uuid import uuid4

from flask import g, template_rendered
from PIL import Image

from app import create_app, db
from app.models import Customer, FuelLog, Phoi, Truck, User
from config import TestingConfig


ROOT = Path(__file__).resolve().parents[1]


class FormControls(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.controls = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('input', 'select') and attrs.get('id'):
            self.controls[attrs['id']] = attrs


class CrossManagerSubstituteTests(unittest.TestCase):
    def setUp(self):
        with patch('app.get_config', return_value=TestingConfig):
            self.app = create_app('testing')
        self.uploads = ROOT / f'.substitute-test-{uuid4().hex}'
        self.uploads.mkdir()
        self.app.config.update(SECRET_KEY='substitute-tests', RATELIMIT_ENABLED=False,
                               PHOI_ATTACHMENT_UPLOAD_FOLDER=str(self.uploads))
        self.context = self.app.app_context()
        self.context.push()
        self.assertEqual(str(db.engine.url), 'sqlite:///:memory:')
        db.create_all()
        self.client = self.app.test_client()
        self.a = self.user('manager-a', 'manager')
        self.b = self.user('manager-b', 'manager')
        self.admin = self.user('admin', 'admin')
        self.accountant = self.user('accountant-b', 'accountant', self.b)
        self.da = self.user('borrowed-driver', 'driver', self.a)
        self.db = self.user('default-driver-b', 'driver', self.b)
        self.unused = self.user('unrelated-driver-a', 'driver', self.a)
        self.inactive = self.user('inactive-driver', 'driver', self.a, active=False)
        self.unassigned = self.user('unassigned-driver', 'driver')
        self.ta = Truck(license_plate='TRUCK-A', manager_id=self.a.id)
        self.tb = Truck(license_plate='TRUCK-B', manager_id=self.b.id)
        self.spare = Truck(license_plate='SPARE-B', manager_id=self.b.id)
        self.ca = Customer(name='CUSTOMER-A', managers=[self.a])
        self.cb = Customer(name='CUSTOMER-B', managers=[self.b], default_origin='B origin')
        self.cb2 = Customer(name='SECOND-B', managers=[self.b])
        self.cb3 = Customer(name='THIRD-B', managers=[self.b])
        db.session.add_all([self.ta, self.tb, self.spare, self.ca, self.cb, self.cb2, self.cb3])
        db.session.flush()
        self.da.current_truck_id = self.ta.id
        self.db.current_truck_id = self.tb.id
        db.session.commit()
        self.login(self.b)

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.context.pop()
        if self.uploads.resolve().parent == ROOT and self.uploads.name.startswith('.substitute-test-'):
            shutil.rmtree(self.uploads)

    def user(self, username, role, manager=None, active=True):
        user = User(username=username, full_name=username, role=role, password_hash='unused',
                    manager_id=manager.id if manager else None, is_active=active)
        db.session.add(user)
        db.session.flush()
        return user

    def login(self, user):
        g.pop('_login_user', None)
        with self.client.session_transaction() as session:
            session.clear()
            session['_user_id'] = str(user.id)
            session['_fresh'] = True

    def render(self, path):
        contexts = []
        def capture(sender, template, context, **extra):
            contexts.append(context)
        with template_rendered.connected_to(capture, self.app):
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return contexts[-1], response.get_data(as_text=True)

    def form(self, **values):
        data = dict(truck_id=str(self.tb.id), driver_id=str(self.da.id), is_substitute='1',
                    customer_id=str(self.cb.id), origin='Start', destination='End',
                    cargo_description='Outbound cargo',
                    departure_date='2026-11-30', km_end='500', payment_method='fixed',
                    revenue_full='1000000', revenue_collected='100000', driver_wage='200000')
        data.update(values)
        return data

    def create(self, **values):
        response = self.client.post('/phoi/create', data=self.form(**values))
        self.assertEqual(response.status_code, 302)
        db.session.expire_all()
        return Phoi.query.order_by(Phoi.id.desc()).one()

    def photo(self):
        stream = BytesIO()
        Image.new('RGB', (4, 4), 'white').save(stream, 'PNG')
        stream.seek(0)
        return stream, 'receipt.png'

    def fuel(self, phoi, **values):
        data = dict(truck_id=str(phoi.truck_id), phoi_id=str(phoi.id),
                    liters='10.125', price_per_liter='20000', refuel_date='2026-11-30',
                    paid_by='driver', receipts=self.photo())
        data.update(values)
        return self.client.post('/fuel/create', data=data)

    def assert_assignments_unchanged(self):
        db.session.expire_all()
        self.assertEqual((self.da.manager_id, self.da.current_truck_id), (self.a.id, self.ta.id))
        self.assertEqual((self.db.manager_id, self.db.current_truck_id), (self.b.id, self.tb.id))
        self.assertEqual(self.tb.manager_id, self.b.id)

    def test_staff_can_choose_all_active_drivers_without_foreign_truck_defaults(self):
        for actor in (self.b, self.accountant, self.admin):
            with self.subTest(role=actor.role):
                self.login(actor)
                context, html = self.render('/phoi/create')
                self.assertEqual({d.id for d in context['drivers']},
                                 {self.da.id, self.db.id, self.unused.id, self.unassigned.id})
                self.assertIn('borrowed-driver (borrowed-driver) — manager-a', html)
                self.assertIn('Chưa phân công quản lý', html)
                self.assertIn('disabled', FormControls(html).controls['driver_id'])
                if not actor.is_admin():
                    self.assertNotIn(self.ta.id, {t.id for t in context['trucks']})
                    self.assertNotIn(self.ta.id, context['driver_by_truck_id'])

    def test_staff_create_cross_manager_trip_without_transferring_accounts(self):
        for actor in (self.b, self.accountant, self.admin):
            with self.subTest(role=actor.role):
                self.login(actor)
                phoi = self.create()
                self.assertEqual((phoi.driver_id, phoi.truck_id, phoi.is_substitute),
                                 (self.da.id, self.tb.id, True))
                self.assert_assignments_unchanged()
                phoi.status = 'cancelled'
                db.session.commit()
                db.session.delete(phoi)
                db.session.commit()

    def test_unassigned_driver_can_be_borrowed_without_becoming_owned(self):
        phoi = self.create(driver_id=str(self.unassigned.id))
        self.assertEqual(phoi.driver_id, self.unassigned.id)
        self.assertIsNone(self.unassigned.manager_id)
        self.assertIsNone(self.unassigned.current_truck_id)
        self.login(self.unassigned)
        context, _ = self.render(f'/phoi/{phoi.id}/edit')
        self.assertTrue(context['assignment_locked'])
        self.assertEqual(self.fuel(phoi).status_code, 302)
        self.assertTrue(FuelLog.query.one().is_substitute)

    def test_invalid_driver_foreign_truck_and_foreign_customer_roll_back(self):
        for values in ({'driver_id': str(self.inactive.id)}, {'driver_id': str(self.b.id)},
                       {'driver_id': '999999'}, {'driver_id': ''},
                       {'truck_id': str(self.ta.id)}, {'customer_id': str(self.ca.id)}):
            with self.subTest(values=values):
                response = self.client.post('/phoi/create', data=self.form(**values))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(Phoi.query.count(), 0)
                self.assert_assignments_unchanged()

    def test_default_mode_and_default_account_assignment_stay_scoped(self):
        phoi = self.create(is_substitute='0')
        self.assertEqual(phoi.driver_id, self.db.id)
        self.assertFalse(phoi.is_substitute)
        self.login(self.admin)
        response = self.client.post(f'/drivers/{self.da.id}/edit', data={
            'full_name': 'Must not change', 'role': 'driver', 'current_truck_id': self.spare.id})
        self.assertEqual(response.status_code, 400)
        self.assert_assignments_unchanged()

    def test_driver_cannot_self_assign_foreign_truck_on_create(self):
        self.login(self.da)
        context, html = self.render('/phoi/create')
        self.assertNotIn(self.tb.id, {t.id for t in context['trucks']})
        self.assertNotIn('driver_id', FormControls(html).controls)
        self.assertEqual(self.client.post('/phoi/create', data=self.form()).status_code, 200)
        self.assertEqual(Phoi.query.count(), 0)

    def test_borrowed_driver_edits_actual_form_and_keeps_assigned_truck(self):
        phoi = self.create()
        self.login(self.da)
        context, html = self.render(f'/phoi/{phoi.id}/edit')
        self.assertEqual({t.id for t in context['trucks']}, {self.tb.id})
        self.assertTrue(context['assignment_locked'])
        controls = FormControls(html).controls
        self.assertIn('disabled', controls['truck_id'])
        self.assertIn('disabled', controls['substitute-mode'])
        self.assertIn('checked', controls['substitute-mode'])
        data = self.form(origin='Edited by borrowed driver')
        del data['truck_id']
        del data['driver_id']
        data['locked_truck_id'] = controls['locked_truck_id']['value']
        self.assertEqual(self.client.post(f'/phoi/{phoi.id}/edit', data=data).status_code, 302)
        db.session.refresh(phoi)
        self.assertEqual(phoi.origin, 'Edited by borrowed driver')
        self.assertEqual((phoi.driver_id, phoi.truck_id, phoi.customer_id),
                         (self.da.id, self.tb.id, self.cb.id))
        self.assert_assignments_unchanged()

    def test_driver_cannot_move_assigned_trip_or_disable_substitute_mode(self):
        phoi = self.create()
        self.login(self.da)
        for changes in ({'truck_id': str(self.ta.id)}, {'truck_id': str(self.spare.id)},
                        {'is_substitute': '0'}, {'is_substitute': ''}):
            with self.subTest(changes=changes):
                response = self.client.post(f'/phoi/{phoi.id}/edit', data=self.form(origin='Bad', **changes))
                self.assertEqual(response.status_code, 200)
                db.session.refresh(phoi)
                self.assertEqual((phoi.origin, phoi.truck_id, phoi.driver_id, phoi.is_substitute),
                                 ('Start', self.tb.id, self.da.id, True))

    def test_trip_customers_cover_return_and_shared_cargo_without_catalog_access(self):
        phoi = self.create()
        self.login(self.da)
        context, _ = self.render(f'/phoi/{phoi.id}/edit')
        self.assertEqual({c.id for c in context['customers']}, {self.cb.id, self.cb2.id, self.cb3.id})
        data = self.form()
        data.update({
            'cargo_items': json.dumps([{'customer_id': self.cb2.id, 'cargo_description': 'Cargo',
                                       'payment_method': 'fixed', 'revenue_full': '200000'}]),
            'return_trip_origin[]': 'Return', 'return_trip_destination[]': 'End',
            'return_trip_customer_id[]': str(self.cb2.id), 'return_trip_payment_method[]': 'fixed',
            'return_trip_cargo[]': 'Return cargo',
            'return_trip_revenue_full[]': '300000',
            'return_trip_cargo_items[]': json.dumps([{'customer_id': self.cb3.id,
                'cargo_description': 'Return cargo', 'payment_method': 'fixed', 'revenue_full': '100000'}]),
        })
        self.assertEqual(self.client.post(f'/phoi/{phoi.id}/edit', data=data).status_code, 302)
        self.assertEqual(phoi.return_trips.one().customer_id, self.cb2.id)
        self.assertEqual({row.customer_id for row in phoi.cargo_items.all()}, {self.cb2.id, self.cb3.id})
        self.assertEqual(self.client.get(f'/api/customers/{self.cb.id}').status_code, 404)
        self.assertEqual(self.client.get(f'/customers/{self.cb.id}/edit').status_code, 302)
        self.assertEqual({c['id'] for c in self.client.get('/api/customers').get_json()}, {self.ca.id})
        # Their own group's customer must not be newly introduced into the borrowed trip.
        response = self.client.post(f'/phoi/{phoi.id}/edit', data=self.form(customer_id=str(self.ca.id)))
        self.assertEqual(response.status_code, 200)
        db.session.refresh(phoi)
        self.assertEqual(phoi.customer_id, self.cb.id)
        self.assertEqual(phoi.cargo_items.count(), 2)

    def test_historical_customer_retained_after_revocation_without_catalog_grant(self):
        phoi = self.create()
        self.cb.managers = []
        self.cb.is_active = False
        db.session.commit()
        self.login(self.da)
        context, _ = self.render(f'/phoi/{phoi.id}/edit')
        self.assertIn(self.cb.id, {c.id for c in context['customers']})
        self.assertEqual(self.client.post(f'/phoi/{phoi.id}/edit', data=self.form()).status_code, 302)
        self.assertEqual(phoi.customer_id, self.cb.id)
        self.assertEqual(self.client.get(f'/api/customers/{self.cb.id}').status_code, 404)

    def test_fuel_creation_and_receipt_stay_with_driver_and_truck_owner(self):
        phoi = self.create()
        self.login(self.da)
        context, _ = self.render(f'/fuel/create?phoi_id={phoi.id}')
        self.assertIn(self.tb.id, {t.id for t in context['trucks']})
        self.assertNotIn(self.spare.id, {t.id for t in context['trucks']})
        self.assertEqual(self.fuel(phoi).status_code, 302)
        log = FuelLog.query.one()
        self.assertEqual((log.truck_id, log.created_by_id, log.is_substitute), (self.tb.id, self.da.id, True))
        self.assertEqual(log.total_cost, Decimal('202500'))
        self.assertEqual([p.id for p in log.phois.all()], [phoi.id])
        receipt = log.receipts.one()
        receipt_url = f'/fuel/{log.id}/receipts/{receipt.id}'
        response = self.client.get(receipt_url)
        self.assertEqual(response.status_code, 200)
        response.close()
        self.assertEqual(self.client.get(f'/fuel/{log.id}/edit').status_code, 200)
        for actor, expected in ((self.a, 404), (self.b, 200), (self.accountant, 200), (self.unused, 404)):
            self.login(actor)
            response = self.client.get(receipt_url)
            self.assertEqual(response.status_code, expected)
            response.close()

    def test_fuel_rejects_other_trips_wrong_truck_and_completed_trip(self):
        phoi = self.create()
        other = Phoi(phoi_number='OTHER-B', truck_id=self.spare.id, driver_id=self.db.id,
                     departure_date=date(2026, 11, 30), origin='Other', destination='End', status='draft')
        db.session.add(other)
        db.session.commit()
        self.login(self.da)
        for changes in ({'truck_id': str(self.ta.id)}, {'truck_id': str(self.spare.id)},
                        {'phoi_id': str(other.id)}, {'phoi_id': ''}):
            with self.subTest(changes=changes):
                self.assertEqual(self.fuel(phoi, **changes).status_code, 200)
                self.assertEqual(FuelLog.query.count(), 0)
        for status in ('confirmed', 'cancelled'):
            phoi.status = status
            db.session.commit()
            context, _ = self.render('/fuel/create')
            self.assertNotIn(self.tb.id, {t.id for t in context['trucks']})
            self.fuel(phoi)
            self.assertEqual(FuelLog.query.count(), 0)

    def test_trip_lifecycle_keeps_finances_and_confirmation_under_truck_owner(self):
        phoi = self.create()
        self.login(self.da)
        self.client.post(f'/phoi/{phoi.id}/submit')
        self.assertEqual(phoi.status, 'draft')  # Fuel remains mandatory.
        self.assertEqual(self.fuel(phoi).status_code, 302)
        self.client.post(f'/phoi/{phoi.id}/submit')
        self.assertEqual(phoi.status, 'submitted')
        self.login(self.a)
        self.assertEqual(self.client.get(f'/phoi/{phoi.id}').status_code, 404)
        self.assertEqual(self.client.post(f'/phoi/{phoi.id}/confirm').status_code, 404)
        self.login(self.accountant)
        self.assertEqual(self.client.post(f'/phoi/{phoi.id}/confirm').status_code, 302)
        self.assertEqual(phoi.status, 'submitted')
        self.login(self.b)
        self.assertEqual(self.client.post(f'/phoi/{phoi.id}/confirm', data={
            'outbound_collection_status': 'unpaid', 'driver_wage': '200000',
            'toll_fee_status': 'incurred', 'toll_fee_amount': '50000',
        }).status_code, 302)
        db.session.refresh(phoi)
        self.assertEqual(phoi.status, 'confirmed')
        self.assertEqual(phoi.confirmed_by_id, self.b.id)
        self.assertEqual(phoi.balance(), Decimal('302500'))
        self.assertEqual(phoi.owner_profit(), Decimal('547500'))
        self.login(self.da)
        self.assertEqual(self.client.get(f'/phoi/{phoi.id}/print').status_code, 200)
        self.assertEqual(self.client.post(f'/phoi/{phoi.id}/edit', data=self.form(origin='Bad')).status_code, 302)
        self.assertEqual(phoi.origin, 'Start')
        self.assert_assignments_unchanged()

    def test_borrowed_driver_filter_does_not_grant_account_or_other_trip_access(self):
        phoi = self.create()
        context, _ = self.render(f'/phoi?driver_id={self.da.id}')
        self.assertEqual({p.id for p in context['phois'].items}, {phoi.id})
        self.assertEqual({d.id for d in context['drivers']}, {self.da.id, self.db.id})
        self.assertEqual(self.client.get(f'/drivers/{self.da.id}/edit').status_code, 404)
        self.assertEqual(self.client.post(f'/drivers/{self.da.id}/delete').status_code, 404)
        self.assertEqual(self.client.get(f'/trucks/{self.ta.id}/edit').status_code, 404)
        self.login(self.a)
        context, _ = self.render('/phoi')
        self.assertEqual(context['phois'].total, 0)

    def test_reassignment_revokes_old_driver_trip_and_fuel_truck_access(self):
        phoi = self.create()
        self.assertEqual(self.client.post(f'/phoi/{phoi.id}/edit', data=self.form(
            driver_id=str(self.db.id))).status_code, 302)
        self.login(self.da)
        self.assertEqual(self.client.get(f'/phoi/{phoi.id}').status_code, 404)
        context, _ = self.render('/fuel/create')
        self.assertNotIn(self.tb.id, {t.id for t in context['trucks']})
        self.assertEqual(self.fuel(phoi).status_code, 200)
        self.assertEqual(FuelLog.query.count(), 0)

    def test_staff_cannot_move_a_trip_away_from_its_attached_fuel(self):
        phoi = self.create()
        self.login(self.da)
        self.assertEqual(self.fuel(phoi).status_code, 302)
        self.login(self.b)
        self.assertEqual(self.client.post(f'/phoi/{phoi.id}/edit', data=self.form(
            truck_id=str(self.spare.id))).status_code, 200)
        db.session.refresh(phoi)
        self.assertEqual(phoi.truck_id, self.tb.id)
        self.assertEqual(phoi.fuel_logs[0].truck_id, self.tb.id)


if __name__ == '__main__':
    unittest.main()
