"""Customer statements use all filtered rows and preserve financial/access boundaries."""
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from flask import g, template_rendered

from app import create_app, db
from app.models import Customer, Phoi, PhoiCargoItem, PhoiReturnTrip, Truck, User
from config import TestingConfig


class StatementHTML(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.rows = []
        self.links = []
        self.current = None
        self.cell = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a':
            self.links.append(attrs.get('href', ''))
        if tag == 'tr':
            self.current = []
            self.rows.append(self.current)
        if tag in ('td', 'th') and self.current is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.cell is not None:
            self.current.append(' '.join(''.join(self.cell).split()))
            self.cell = None
        if tag == 'tr':
            self.current = None


class DebtPrintTests(unittest.TestCase):
    def setUp(self):
        with patch('app.get_config', return_value=TestingConfig):
            self.app = create_app('testing')
        self.app.config.update(SECRET_KEY='debt-print-tests', RATELIMIT_ENABLED=False)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.client = self.app.test_client()
        self.manager = User(username='statement-manager', role='manager', full_name='Quản lý')
        self.other_manager = User(username='statement-other', role='manager', full_name='Quản lý khác')
        self.driver = User(username='statement-driver', full_name='Tài xế', role='driver', manager=self.manager)
        self.accountant = User(username='statement-accountant', full_name='Kế toán', role='accountant', manager=self.manager)
        self.admin = User(username='statement-admin', full_name='Chủ xe', role='admin')
        for user in (self.manager, self.other_manager, self.driver, self.accountant, self.admin):
            user.set_password('test-password')
        self.truck = Truck(license_plate='71H-PRINT', manager=self.manager)
        self.other_truck = Truck(license_plate='71H-PRIVATE', manager=self.other_manager)
        self.customer = Customer(name='Khách <Đối chiếu>', contact_phone='0901234567', managers=[self.manager])
        self.other_customer = Customer(name='Khách hàng khác', managers=[self.manager])
        self.private_customer = Customer(name='Khách riêng', managers=[self.other_manager])
        db.session.add_all([self.truck, self.other_truck, self.customer, self.other_customer, self.private_customer,
                            self.driver, self.accountant, self.admin])
        db.session.flush()
        self.main = []
        for index in range(22):
            self.main.append(self.phoi(f'P-{index:03}', self.customer))
        self.main[0].payment_method = 'per_ton'
        self.main[0].cargo_weight_tons = Decimal('18.500')
        self.main[0].price_per_ton = Decimal('300000')
        self.main[0].revenue_full = Decimal('5550000')
        self.main[0].revenue_collected = Decimal('1000000')
        self.main[0].manager_revenue_collected = Decimal('500000')
        self.main[1].revenue_collected = Decimal('100000')
        # Stale weights/prices on a fixed trip must never become billable tons.
        self.main[2].cargo_weight_tons = Decimal('99.999')
        self.main[2].price_per_ton = Decimal('999999')
        self.returning = PhoiReturnTrip(
            phoi=self.main[0], customer=self.customer, trip_order=1,
            return_date=date(2026, 12, 14), origin='Cần Thơ', destination='Hồ Chí Minh',
            cargo_description='Hàng về', payment_method='per_ton', cargo_weight_tons=Decimal('0.500'),
            price_per_ton=Decimal('300000'), revenue_full=Decimal('150000'), revenue_collected=Decimal('50000'),
        )
        db.session.add(self.returning)
        shared = self.phoi('SHARED', self.other_customer)
        shared_return = PhoiReturnTrip(
            phoi=shared, customer=self.other_customer, trip_order=1,
            return_date=date(2026, 12, 15), origin='C', destination='D', revenue_full=900000,
        )
        self.outbound_cargo = PhoiCargoItem(
            phoi=shared, customer=self.customer, item_order=2, cargo_description='Hàng ghép đi',
            payment_method='per_ton', cargo_weight_tons=Decimal('2.250'), price_per_ton=Decimal('100000'),
            revenue_full=Decimal('225000'), manager_revenue_collected=Decimal('25000'),
        )
        self.return_cargo = PhoiCargoItem(
            phoi=shared, return_trip=shared_return, customer=self.customer, item_order=2,
            cargo_description='Hàng ghép về', payment_method='per_ton', cargo_weight_tons=Decimal('1.125'),
            price_per_ton=Decimal('200000'), revenue_full=Decimal('225000'), revenue_collected=Decimal('125000'),
        )
        db.session.add_all([self.returning, shared_return, self.outbound_cargo, self.return_cargo])
        self.foreign = self.phoi('FOREIGN-SECRET', self.customer, truck=self.other_truck)
        self.phoi('PRIVATE-SECRET', self.private_customer, truck=self.other_truck)
        self.phoi('DRAFT-SECRET', self.customer, status='draft')
        db.session.commit()
        self.login(self.manager)

    def phoi(self, number, customer, **changes):
        values = dict(phoi_number=number, truck=self.truck, driver=self.driver, customer=customer,
                      departure_date=date(2026, 12, 13), origin='Hồ Chí Minh', destination='Cần Thơ',
                      cargo_description='Hàng đi', payment_method='fixed', revenue_full=Decimal('100000'),
                      revenue_collected=Decimal('0'), manager_revenue_collected=Decimal('0'),
                      driver_wage=Decimal('10000'), status='confirmed')
        values.update(changes)
        phoi = Phoi(**values)
        db.session.add(phoi)
        db.session.flush()
        return phoi

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.context.pop()

    def login(self, user):
        g.pop('_login_user', None)
        with self.client.session_transaction() as session:
            session.clear()
            if user:
                session['_user_id'] = str(user.id)
                session['_fresh'] = True

    def url(self, printing=True):
        return f'/debts/customer/{self.customer.id}' + ('/print' if printing else '')

    def capture(self, path):
        contexts = []
        def receive(sender, template, context, **extra):
            contexts.append(context)
        template_rendered.connect(receive, self.app)
        try:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            return response.get_data(as_text=True), contexts[-1]
        finally:
            template_rendered.disconnect(receive, self.app)

    def test_statement_includes_all_25_rows_and_exact_filtered_totals(self):
        detail, detail_context = self.capture(self.url(False) + '?payment_status=all')
        html, context = self.capture(self.url() + '?payment_status=all&all=0')
        self.assertEqual(len(detail_context['rows']), 20)
        self.assertEqual(len(context['rows']), 25)
        self.assertEqual(html.count('data-debt-row'), 25)
        self.assertIn('Thời gian chuyến:</strong> 13/12/2026 — 15/12/2026', html)
        self.assertNotIn('Từ đầu', html)
        self.assertNotIn('Đến nay', html)
        self.assertEqual(context['total_revenue_full'], Decimal('8250000'))
        self.assertEqual(context['total_revenue_collected'], Decimal('1800000'))
        self.assertEqual(context['total_outstanding'], Decimal('6450000'))
        self.assertEqual(detail_context['total_outstanding'], context['total_outstanding'])
        parsed = StatementHTML(html)
        self.assertEqual(parsed.rows[-1], ['Tổng cộng · 25 dòng cước', '22.375', '', '8,250,000', '1,800,000', '6,450,000'])
        self.assertIn('Khách &lt;Đối chiếu&gt;', html)
        self.assertNotIn('FOREIGN-SECRET', html)
        self.assertNotIn('DRAFT-SECRET', html)
        self.assertNotIn('Khách hàng khác', html)
        self.assertNotIn('Điều chỉnh tiền thu', html)
        self.assertNotIn('method="POST"', html)
        self.assertIn('value="unpaid"', html)
        self.assertIn('value="all" selected', html)
        self.assertNotIn('value="paid"', html)
        self.assertIn('Số tấn', detail)

    def test_tons_and_prices_follow_each_trip_and_cargo_row(self):
        html, _ = self.capture(self.url() + '?payment_status=all')
        parsed = StatementHTML(html)
        data = [row for row in parsed.rows if len(row) == 9 and row[0].isdigit()]
        self.assertEqual({row[2] for row in data}, {'71H-PRINT'})
        self.assertNotIn('P-000', html)
        self.assertNotIn('SHARED', html)
        self.assertNotIn('Về #', html)
        self.assertNotIn('Theo tấn', html)
        self.assertNotIn('theo tấn', html)
        self.assertEqual({row[4] for row in data}, {'18.500', '0.500', '2.250', '1.125', '—'})
        self.assertEqual(next(row for row in data if 'Hàng ghép đi' in row[3])[4:6], ['2.250', '100,000'])
        self.assertEqual(next(row for row in data if 'Hàng ghép về' in row[3])[4:6], ['1.125', '200,000'])
        self.assertNotIn('99.999', html)
        self.assertNotIn('999,999', html)
        detail, _ = self.capture(self.url(False) + '?payment_status=all&all=1')
        for value in ('18.500', '0.500', '2.250', '1.125', 'Bao chuyến'):
            self.assertIn(value, detail)
        self.assertNotIn('99.999', detail)

    def test_print_link_preserves_filters_and_ignores_screen_pagination(self):
        query = f'?payment_status=all&start_date=2026-12-14&end_date=2026-12-15&truck_id={self.truck.id}'
        html, _ = self.capture(self.url(False) + query)
        link = next(link for link in StatementHTML(html).links if '/print?' in link)
        self.assertEqual(parse_qs(urlparse(link).query), parse_qs(query[1:]))
        printed, context = self.capture(link)
        self.assertEqual(len(context['rows']), 2)
        self.assertEqual(context['total_outstanding'], Decimal('200000'))
        self.assertEqual(StatementHTML(printed).rows[-1][1], '1.625')
        self.assertIn('Thời gian chuyến:</strong> 14/12/2026 — 15/12/2026', printed)
        self.assertIn(f'name="truck_id" value="{self.truck.id}"', printed)
        self.assertIn('name="start_date" value="2026-12-14"', printed)
        self.assertIn('name="end_date" value="2026-12-15"', printed)
        unpaid_html, unpaid = self.capture(link.replace('payment_status=all', 'payment_status=unpaid'))
        self.assertEqual(unpaid['total_outstanding'], context['total_outstanding'])
        self.assertEqual(len(unpaid['rows']), 2)
        self.assertIn('value="unpaid" selected', unpaid_html)
        wide_range, _ = self.capture(self.url() + '?payment_status=all&start_date=2026-12-01&end_date=2026-12-31')
        self.assertIn('Thời gian chuyến:</strong> 13/12/2026 — 15/12/2026', wide_range)
        self.assertIn('name="start_date" value="2026-12-01"', wide_range)
        self.assertIn('name="end_date" value="2026-12-31"', wide_range)

    def test_paid_unpaid_empty_and_out_of_scope_filters(self):
        paid_html, paid = self.capture(self.url() + '?payment_status=paid')
        self.assertEqual(len(paid['rows']), 1)
        self.assertEqual(paid['total_outstanding'], 0)
        self.assertIn('Thời gian chuyến:</strong> 13/12/2026 — 13/12/2026', paid_html)
        _, unpaid = self.capture(self.url())
        self.assertEqual(len(unpaid['rows']), 24)
        for query in (f'?truck_id={self.other_truck.id}', '?start_date=2027-01-01', '?end_date=2026-01-01'):
            html, context = self.capture(self.url() + query)
            self.assertEqual(context['rows'], [])
            self.assertEqual(context['total_outstanding'], 0)
            self.assertIn('Không có chuyến nào khớp', html)
            self.assertIn('Thời gian chuyến:</strong> Không có chuyến', html)
        _, invalid = self.capture(self.url() + '?start_date=bad&end_date=bad')
        self.assertEqual(invalid['start_date'], '')
        self.assertEqual(invalid['end_date'], '')

    def test_missing_values_are_explicit_and_fractional_money_is_preserved(self):
        self.main[0].cargo_weight_tons = None
        self.main[0].price_per_ton = None
        self.return_cargo.revenue_full = Decimal('225000.25')
        db.session.commit()
        html, _ = self.capture(self.url() + '?payment_status=all')
        self.assertIn('1 dòng chưa có khối lượng', html)
        self.assertIn('225,000.25', html)
        self.assertEqual(StatementHTML(html).rows[-1][1], '3.875')
        detail, _ = self.capture(self.url(False) + '?all=1')
        self.assertIn('Chưa có số tấn', detail)

    def test_print_permissions_phone_and_customer_isolation(self):
        self.assertEqual(self.client.get(f'/debts/customer/{self.private_customer.id}/print').status_code, 404)
        self.assertEqual(self.client.get('/debts/customer/999999/print').status_code, 404)
        html, _ = self.capture(self.url())
        self.assertIn('0901234567', html)
        self.login(self.accountant)
        html, _ = self.capture(self.url())
        self.assertNotIn('0901234567', html)
        self.assertNotIn('FOREIGN-SECRET', html)
        self.login(self.admin)
        _, context = self.capture(self.url())
        self.assertIn(self.foreign.id, [row['phoi'].id for row in context['rows']])
        for user in (self.driver, None):
            self.login(user)
            self.assertEqual(self.client.get(self.url()).status_code, 302)

    def test_get_does_not_write_or_change_financial_results(self):
        def snapshot():
            return [(p.id, p.balance(), p.owner_profit(), p.total_revenue_full(), p.total_revenue_collected())
                    for p in Phoi.query.order_by(Phoi.id)]
        before = snapshot()
        writes = []
        from sqlalchemy import event
        def record(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().split()[0].upper() in ('UPDATE', 'INSERT', 'DELETE'):
                writes.append(statement)
        event.listen(db.engine, 'before_cursor_execute', record)
        try:
            self.capture(self.url() + '?payment_status=all')
            self.capture(self.url(False) + '?payment_status=all')
        finally:
            event.remove(db.engine, 'before_cursor_execute', record)
        self.assertEqual(writes, [])
        self.assertEqual(snapshot(), before)


if __name__ == '__main__':
    unittest.main()
