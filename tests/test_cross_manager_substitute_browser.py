"""Offline Chrome checks for borrowed-driver selection and locked driver forms."""
import unittest

import test_cross_manager_substitute as fixtures
import test_searchable_select_browser as browser


@unittest.skipUnless(browser.CHROME.exists(), 'Chrome required')
class CrossManagerSubstituteBrowserTests(unittest.TestCase):
    check_browser = browser.SearchableSelectBrowserTests.check_browser

    def setUp(self):
        self.fixture = fixtures.CrossManagerSubstituteTests()
        self.fixture.setUp()

    def tearDown(self):
        self.fixture.tearDown()

    def test_staff_can_search_borrowed_driver_and_restore_default_in_create_and_edit(self):
        fixture = self.fixture
        phoi = fixture.create()
        for path in ('/phoi/create', f'/phoi/{phoi.id}/edit'):
            with self.subTest(path=path):
                _, html = fixture.render(path)
                checks = r"""
                const truck = document.getElementById('truck_id');
                const driver = document.getElementById('driver_id');
                const mode = document.getElementById('substitute-mode');
                if (truck.value !== 'TRUCK_B') { pick(truck, 'TRUCK_B'); await tick(); }
                mode.checked = false; mode.dispatchEvent(new Event('change', {bubbles:true})); await tick();
                check(driver._searchableSelect.input.disabled, 'default mode locks driver');
                check(driver.value === 'DEFAULT_DRIVER', 'default driver restored');
                check(!new FormData(truck.form).has('driver_id'), 'locked default is resolved by server');
                mode.checked = true; mode.dispatchEvent(new Event('change', {bubbles:true})); await tick();
                check(!driver._searchableSelect.input.disabled, 'substitute mode enables selection');
                pick(driver, 'BORROWED_DRIVER'); await tick();
                check(driver._searchableSelect.input.value.includes('manager-a'), 'show source manager');
                check(new FormData(truck.form).get('driver_id') === 'BORROWED_DRIVER', 'submit driver ID');
                check(new FormData(truck.form).get('is_substitute') === '1', 'submit substitute flag');
                check(truck.value === 'TRUCK_B', 'borrowing driver does not change truck');
                """.replace('TRUCK_B', str(fixture.tb.id)).replace('DEFAULT_DRIVER', str(fixture.db.id)).replace('BORROWED_DRIVER', str(fixture.da.id))
                self.check_browser(html, checks)

    def test_driver_edit_keeps_assignment_and_uses_trip_customer_defaults(self):
        fixture = self.fixture
        phoi = fixture.create()
        fixture.login(fixture.da)
        _, html = fixture.render(f'/phoi/{phoi.id}/edit')
        checks = r"""
        const truck = document.getElementById('truck_id');
        const mode = document.getElementById('substitute-mode');
        check(mode.checked && mode.disabled, 'keep assigned substitute mode');
        check(truck.value === 'TRUCK_B' && truck._searchableSelect.input.disabled, 'keep borrowed truck');
        const data = new FormData(truck.form);
        check(!data.has('truck_id') && data.get('locked_truck_id') === 'TRUCK_B', 'submit locked borrowed truck');
        check(data.getAll('is_substitute').join(',') === '1', 'disabled checkbox retains substitute flag');
        check(!document.getElementById('driver_id'), 'driver cannot choose another driver');
        let fetched = false;
        window.fetch = () => { fetched = true; throw new Error('Unexpected catalog request'); };
        pick(document.querySelector('[name="customer_id"]'), 'SECOND_CUSTOMER_B'); await tick();
        document.getElementById('origin').value = '';
        pick(document.querySelector('[name="customer_id"]'), 'CUSTOMER_B'); await tick();
        check(document.getElementById('origin').value === 'B origin', 'use trip-scoped customer defaults');
        check(!fetched, 'customer defaults require no global catalog access');
        """.replace('TRUCK_B', str(fixture.tb.id)).replace('SECOND_CUSTOMER_B', str(fixture.cb2.id)).replace('CUSTOMER_B', str(fixture.cb.id))
        self.check_browser(html, checks)

    def test_driver_fuel_form_selects_assigned_foreign_truck_and_trip(self):
        fixture = self.fixture
        phoi = fixture.create()
        fixture.login(fixture.da)
        _, html = fixture.render(f'/fuel/create?phoi_id={phoi.id}')
        checks = r"""
        const truck = document.getElementById('truck_select');
        const phoi = document.getElementById('phoi_id');
        check(truck.value === 'TRUCK_B', 'preselect assigned borrowed truck');
        check(phoi.value === 'PHOI' && !phoi._searchableSelect.input.disabled, 'preselect eligible trip');
        check(truck._searchableSelect.input.value.includes('TRUCK-B'), 'display borrowed truck');
        const data = new FormData(truck.form);
        check(data.get('truck_id') === 'TRUCK_B' && data.get('phoi_id') === 'PHOI', 'submit correct truck and trip');
        """.replace('TRUCK_B', str(fixture.tb.id)).replace('PHOI', str(phoi.id))
        self.check_browser(html, checks)


if __name__ == '__main__':
    unittest.main()
