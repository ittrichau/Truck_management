"""Duplicate plates return useful messages without changing trucks or assignments."""
from html import unescape
from unittest.mock import DEFAULT, patch
import unittest

from flask import g

import test_truck_insurance as fixtures
from app import db
from app.models import Truck, User
from app.routes.trucks import _duplicate_plate_message


class TruckPlateDuplicateTests(unittest.TestCase):
    setUp = fixtures.TruckInsuranceTests.setUp
    tearDown = fixtures.TruckInsuranceTests.tearDown
    edit_form = fixtures.TruckInsuranceTests.edit_form

    def login(self, user):
        g.pop('_login_user', None)
        fixtures.TruckInsuranceTests.login(self, user)

    def duplicate(self, *, foreign=False, active=True, unassigned=False):
        owner = self.manager
        if foreign:
            owner = User(username='other-manager', full_name='Nguyễn Văn B',
                         role='manager', password_hash='unused')
            db.session.add(owner)
            db.session.flush()
        truck = Truck(license_plate='51C-123.45', is_active=active,
                      manager_id=None if unassigned else owner.id)
        db.session.add(truck)
        db.session.commit()
        return truck

    def post_edit(self, plate):
        form = self.edit_form()
        form.update(license_plate=plate, brand='MUST-NOT-SAVE', current_km='987654',
                    notes='MUST-NOT-SAVE', current_driver_id='')
        return self.client.post(f'/trucks/{self.truck.id}/edit', data=form)

    def assert_rejected(self, response, expected):
        self.assertEqual(response.status_code, 200)
        self.assertIn(expected, unescape(response.get_data(as_text=True)))
        db.session.expire_all()
        self.assertEqual(self.truck.license_plate, 'INS-001')
        self.assertIsNone(self.truck.brand)
        self.assertEqual(self.truck.current_km, 0)
        self.assertIsNone(self.truck.notes)
        self.assertEqual(self.truck.insurance_expiry_date.isoformat(), '2027-03-20')
        self.assertEqual(self.driver.current_truck_id, self.truck.id)
        self.assertEqual(Truck.query.count(), 2)

    def foreign_message(self):
        return 'Biển số xe "51C-123.45" đã thuộc quản lý "Nguyễn Văn B".'

    def test_edit_duplicate_in_same_manager_preserves_all_changes(self):
        self.duplicate()
        self.assert_rejected(self.post_edit(' 51C-123.45 '), 'Biển số xe đã tồn tại.')

    def test_edit_duplicate_in_other_manager_names_owner(self):
        self.duplicate(foreign=True)
        self.assert_rejected(self.post_edit('51C-123.45'), self.foreign_message())

    def test_edit_soft_deleted_duplicate_still_names_other_manager(self):
        self.duplicate(foreign=True, active=False)
        self.assert_rejected(self.post_edit('51C-123.45'), self.foreign_message())

    def test_edit_unassigned_duplicate_returns_generic_message(self):
        self.duplicate(unassigned=True)
        response = self.post_edit('51C-123.45')
        self.assert_rejected(response, 'Biển số xe đã tồn tại.')
        self.assertNotIn('đã thuộc quản lý', response.get_data(as_text=True))

    def test_unchanged_plate_remains_valid(self):
        response = self.client.post(f'/trucks/{self.truck.id}/edit', data=self.edit_form())
        self.assertEqual(response.status_code, 302)
        db.session.expire_all()
        self.assertEqual(self.truck.license_plate, 'INS-001')
        self.assertEqual(self.driver.current_truck_id, self.truck.id)

    def test_new_plate_saves_and_preserves_driver(self):
        form = self.edit_form()
        form['license_plate'] = '51C-999.99'
        response = self.client.post(f'/trucks/{self.truck.id}/edit', data=form)
        self.assertEqual(response.status_code, 302)
        db.session.expire_all()
        self.assertEqual(self.truck.license_plate, '51C-999.99')
        self.assertEqual(self.driver.current_truck_id, self.truck.id)

    def test_create_duplicate_in_same_manager(self):
        self.duplicate()
        response = self.client.post('/trucks/create', data={'license_plate': '51C-123.45'})
        self.assert_rejected(response, 'Biển số xe đã tồn tại.')

    def test_create_duplicate_in_other_manager_names_owner(self):
        self.duplicate(foreign=True)
        response = self.client.post('/trucks/create', data={'license_plate': '51C-123.45'})
        self.assert_rejected(response, self.foreign_message())

    def test_create_soft_deleted_duplicate_names_owner(self):
        self.duplicate(foreign=True, active=False)
        response = self.client.post('/trucks/create', data={'license_plate': '51C-123.45'})
        self.assert_rejected(response, self.foreign_message())

    def test_edit_conflict_after_precheck_caught_during_autoflush(self):
        self.duplicate(foreign=True)
        # Simulate a competing save after the precheck; exercise the real DB constraint.
        with patch('app.routes.trucks._duplicate_plate_message',
                   wraps=_duplicate_plate_message, side_effect=[None, DEFAULT]):
            self.assert_rejected(self.post_edit('51C-123.45'), self.foreign_message())

    def test_edit_conflict_after_precheck_caught_at_commit(self):
        self.duplicate(foreign=True)
        db.session.autoflush = False
        try:
            with patch('app.routes.trucks._duplicate_plate_message',
                       wraps=_duplicate_plate_message, side_effect=[None, DEFAULT]):
                self.assert_rejected(self.post_edit('51C-123.45'), self.foreign_message())
        finally:
            db.session.autoflush = True

    def test_create_conflict_after_precheck_rolls_back(self):
        self.duplicate(foreign=True)
        with patch('app.routes.trucks._duplicate_plate_message',
                   wraps=_duplicate_plate_message, side_effect=[None, DEFAULT]):
            response = self.client.post('/trucks/create', data={'license_plate': '51C-123.45'})
            self.assert_rejected(response, self.foreign_message())

    def test_admin_edit_compares_truck_owner(self):
        self.duplicate(foreign=True)
        admin = User(username='admin', full_name='Admin', role='admin', password_hash='unused')
        db.session.add(admin)
        db.session.commit()
        self.login(admin)
        self.assert_rejected(self.post_edit('51C-123.45'), self.foreign_message())

    def test_admin_edit_same_owner_returns_generic_message(self):
        self.duplicate()
        admin = User(username='admin', full_name='Admin', role='admin', password_hash='unused')
        db.session.add(admin)
        db.session.commit()
        self.login(admin)
        self.assert_rejected(self.post_edit('51C-123.45'), 'Biển số xe đã tồn tại.')

    def test_manager_name_is_escaped_in_message(self):
        other = self.duplicate(foreign=True)
        other.manager.full_name = '<script>alert(1)</script>'
        db.session.commit()
        response = self.post_edit('51C-123.45')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)
        self.assertNotIn('<script>alert(1)</script>', html)

    def test_accountant_uses_own_managers_scope(self):
        self.duplicate(foreign=True)
        accountant = User(username='accountant', full_name='Kế toán', role='accountant',
                          password_hash='unused', manager_id=self.manager.id)
        db.session.add(accountant)
        db.session.commit()
        self.login(accountant)
        self.assert_rejected(self.post_edit('51C-123.45'), self.foreign_message())

    def test_conflict_message_does_not_grant_access_to_other_truck(self):
        other = self.duplicate(foreign=True)
        response = self.client.post(f'/trucks/{other.id}/edit', data={'license_plate': 'INS-001'})
        self.assertEqual(response.status_code, 404)
        db.session.expire_all()
        self.assertEqual(other.license_plate, '51C-123.45')

    def test_driver_cannot_probe_plate_ownership(self):
        self.duplicate(foreign=True)
        self.login(self.driver)
        for path in ('/trucks/create', f'/trucks/{self.truck.id}/edit'):
            response = self.client.post(path, data={'license_plate': '51C-123.45'})
            self.assertEqual(response.status_code, 302)
            self.assertNotIn('Nguyễn Văn B', response.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
