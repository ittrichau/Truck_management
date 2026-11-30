"""Exercise searchable selects in offline Chrome, with only in-memory test data."""
from pathlib import Path
import re
import shutil
import subprocess
import unittest
from uuid import uuid4

import test_trip_planning as fixtures


ROOT = Path(__file__).resolve().parents[1]
CHROME = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
STATIC = ROOT / 'app/static'


@unittest.skipUnless(CHROME.exists(), 'Chrome required')
class SearchableSelectBrowserTests(unittest.TestCase):
    def check_browser(self, html, checks, widths=(390, 1440)):
        folder = ROOT / f'.select-browser-{uuid4().hex}'
        folder.mkdir()
        try:
            html = re.sub(r'<link\b[^>]*href="https?://[^>]*>', '', html)
            html = re.sub(r'<script\b[^>]*src="https?://[^>]*></script>', '', html)
            html = re.sub(r'<link\b[^>]*href="/static/([^"?]+)"[^>]*>',
                          lambda match: '<style>' + (STATIC / match[1]).read_text(encoding='utf-8') + '</style>', html)
            html = re.sub(r'<script src="/static/([^"?]+)"></script>',
                          lambda match: '<script>' + (STATIC / match[1]).read_text(encoding='utf-8') + '</script>', html)
            html = html.replace('<head>', '<head><script>window.htmx={config:{}};</script>')
            harness = r"""
            window.addEventListener('load', () => setTimeout(async () => {
              const check = (condition, message) => { if (!condition) throw new Error(message); };
              const tick = () => new Promise(resolve => setTimeout(resolve, 20));
              const popup = () => document.getElementById('searchable-select-listbox');
              const key = (input, value) => input.dispatchEvent(new KeyboardEvent('keydown', {key:value, bubbles:true, cancelable:true}));
              const search = (input, query) => { input.focus(); input.value=query; input.dispatchEvent(new Event('input', {bubbles:true})); };
              const pick = (select, value) => {
                const input = select._searchableSelect.input;
                search(input, select.querySelector(`option[value="${value}"]`).label);
                popup().querySelector('[data-index]').click();
              };
              try {
                CHECKS
                document.documentElement.dataset.selectChecks = 'passed';
              } catch (error) {
                document.documentElement.dataset.selectChecks = 'failed: ' + error.message;
              }
            }, 50));
            """.replace('CHECKS', checks)
            html = html.replace('</body>', '<script>' + harness + '</script></body>')
            sample = folder / 'sample.html'
            sample.write_text(html, encoding='utf-8')
            for width in widths:
                with self.subTest(width=width):
                    startup = subprocess.STARTUPINFO()
                    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    startup.wShowWindow = subprocess.SW_HIDE
                    result = subprocess.run([
                        str(CHROME), '--headless=new', '--disable-gpu', '--no-first-run',
                        '--disable-background-networking', f'--user-data-dir={folder}/chrome-{width}',
                        f'--window-size={width},900', '--dump-dom', '--virtual-time-budget=2000', sample.as_uri(),
                    ], capture_output=True, text=True, encoding='utf-8', timeout=40, startupinfo=startup)
                    self.assertEqual(result.returncode, 0, result.stderr[-1500:])
                    marker = re.search(r'data-select-checks="([^"]+)"', result.stdout)
                    self.assertIsNotNone(marker, result.stderr[-1500:])
                    self.assertEqual(marker[1], 'passed')
        finally:
            if folder.resolve().parent == ROOT and folder.name.startswith('.select-browser-'):
                shutil.rmtree(folder)

    def test_search_keyboard_ids_validation_reset_and_dynamic_options(self):
        html = """<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <link href="/static/css/style.css" rel="stylesheet"></head><body>
        <form id="form"><label for="customer">Khách hàng *</label>
        <select name="customer_id" id="customer" required><option value="">Chọn khách</option>
        <option value="1">Đặng Văn Ánh</option><option value="2">Công ty Bình An</option>
        <option value="3">Công ty Bình An</option><option value="4" disabled>Ẩn khóa</option>
        <option value="5" hidden>Ẩn khác</option></select>
        <select name="status"><option>Trạng thái</option></select>
        <button type="reset">Đặt lại</button></form>
        <script src="/static/js/app.js"></script>
        <script src="/static/js/searchable_select.js"></script></body></html>"""
        checks = r"""
        const select = document.getElementById('customer');
        const input = select._searchableSelect.input;
        const form = document.getElementById('form');
        check(!document.querySelector('select[name="status"]')._searchableSelect, 'leave status select unchanged');
        check(input.getAttribute('aria-label') === 'Khách hàng', 'accessible label');
        check(!input.name && new FormData(form).getAll('customer_id').length === 1, 'no duplicate form fields');
        let changes = 0;
        select.addEventListener('change', () => { changes++; });
        search(input, 'DANG anh');
        check(popup().querySelectorAll('[data-index]').length === 1, 'accent insensitive partial token search');
        key(input, 'Enter');
        check(select.value === '1' && changes === 1 && input.value === 'Đặng Văn Ánh', 'keyboard choose and change');
        check(new FormData(form).get('customer_id') === '1', 'submit ID');
        search(input, 'binh an');
        check(popup().querySelectorAll('[data-index]').length === 2, 'keep duplicate names distinct');
        key(input, 'ArrowDown'); key(input, 'Enter');
        check(select.value === '3' && changes === 2, 'duplicate name maps to correct ID');
        search(input, 'khong ton tai');
        check(popup().textContent.includes('Không tìm thấy kết quả'), 'no result message');
        key(input, 'Enter');
        check(select.value === '3' && !popup().hidden, 'unknown text cannot create ID');
        key(input, 'Escape');
        check(input.value === 'Công ty Bình An' && popup().hidden, 'escape restores selection');
        search(input, 'dang'); input.blur();
        check(select.value === '3' && input.value === 'Công ty Bình An', 'blur discards uncommitted search');
        search(input, 'an');
        check(!popup().textContent.includes('Ẩn'), 'exclude disabled and hidden');
        const rect = popup().getBoundingClientRect();
        check(rect.left >= 0 && rect.right <= window.innerWidth + 1, 'popup stays within viewport');
        key(input, 'Escape');
        select.disabled = true; await tick();
        check(input.disabled && !new FormData(form).has('customer_id'), 'disabled state and form data');
        select.disabled = false; await tick();
        form.reset(); await tick();
        check(select.value === '' && input.value === '', 'reset selection');
        check(!form.checkValidity() && input.classList.contains('is-invalid'), 'required validation and focus');
        check(document.activeElement === input, 'invalid control focus');
        pick(select, '1'); await tick();
        check(form.checkValidity() && !input.classList.contains('is-invalid'), 'clear required error after choosing');
        const option = new Option('Khách mới', '6'); select.append(option); await tick();
        pick(select, '6');
        check(select.value === '6', 'options added dynamically');
        const dynamic = document.createElement('select');
        dynamic.name = 'return_trip_customer_id[]';
        dynamic.innerHTML = '<option value="">Chọn</option><option value="9">Khách về</option>';
        form.append(dynamic); await tick();
        pick(dynamic, '9');
        check(new FormData(form).get('return_trip_customer_id[]') === '9', 'dynamic row submits array ID');
        dynamic._searchableSelect.input.focus(); dynamic.closest('.searchable-select').remove(); await tick();
        check(popup().hidden, 'remove open row');
        search(input, '');
        popup().querySelector('[data-index="0"]').click(); await tick();
        check(select.value === '' && !form.checkValidity(), 'explicit clear remains required');
        """
        self.check_browser(html, checks)

    def test_existing_forms_assignment_locks_and_dynamic_customer_rows(self):
        fixture = fixtures.TripPlanningTests()
        fixture.setUp()
        try:
            fixture.customer.name = 'Đặng Ánh'
            fixture.return_customer.name = 'Bình An'
            fixtures.db.session.commit()
            plan = fixture.plan()
            phoi = fixture.phoi()
            pages = {
                '/phoi/create': 'phoi', f'/phoi/{phoi.id}/edit': 'phoi',
                '/planning/create': 'planning', f'/planning/{plan.id}/edit': 'planning',
                '/fuel/create': 'fuel', '/reports': 'filter', '/debts': 'filter',
                '/drivers/create': 'filter', f'/trucks/{fixture.truck.id}/edit': 'filter',
            }
            for path, kind in pages.items():
                with self.subTest(path=path):
                    response = fixture.client.get(path)
                    self.assertEqual(response.status_code, 200)
                    checks = r"""
                    const selects = [...document.querySelectorAll('select')].filter(select => select._searchableSelect);
                    check(selects.length > 0, 'enhance existing form');
                    for (const select of selects) {
                        check(select._searchableSelect.input.disabled === select.matches(':disabled'), 'initial lock');
                        check(select._searchableSelect.input.value === (select.value ? select.selectedOptions[0].label.trim().replace(/\s+/g,' ') : ''), 'initial selected display');
                    }
                    """
                    if kind == 'phoi':
                        checks += r"""
                        const truck = document.getElementById('truck_id');
                        const driver = document.getElementById('driver_id');
                        pick(truck, 'TRUCK'); await tick();
                        check(driver.disabled && driver.value, 'default driver lock');
                        const mode = document.getElementById('substitute-mode');
                        mode.checked = true; mode.dispatchEvent(new Event('change', {bubbles:true})); await tick();
                        check(!driver._searchableSelect.input.disabled, 'substitute unlock');
                        mode.checked = false; mode.dispatchEvent(new Event('change', {bubbles:true})); await tick();
                        check(driver._searchableSelect.input.disabled, 'restore default lock');
                        const customer = document.querySelector('[name="customer_id"]');
                        pick(customer, 'CUSTOMER'); await tick();
                        document.querySelector('[data-add-cargo]').click(); await tick();
                        const shared = document.querySelector('select[data-cargo-field="customer_id"]');
                        check(shared._searchableSelect, 'shared customer search');
                        search(shared._searchableSelect.input, 'dang anh');
                        check(popup().textContent.includes('Không tìm thấy'), 'duplicate customer excluded');
                        pick(shared, 'RETURN_CUSTOMER'); await tick();
                        check(JSON.parse(document.querySelector('[name="cargo_items"]').value)[0].customer_id === 'RETURN_CUSTOMER', 'shared customer serialization');
                        addReturnTrip(); await tick();
                        const returning = document.querySelector('[name="return_trip_customer_id[]"]');
                        check(returning._searchableSelect, 'return customer search');
                        pick(returning, 'RETURN_CUSTOMER'); await tick();
                        check(new FormData(document.getElementById('phoi-form')).getAll('return_trip_customer_id[]').includes('RETURN_CUSTOMER'), 'return form array');
                        """.replace('RETURN_CUSTOMER', str(fixture.return_customer.id)).replace('CUSTOMER', str(fixture.customer.id)).replace('TRUCK', str(fixture.truck.id))
                    elif kind == 'planning':
                        checks += r"""
                        document.getElementById('add-return-plan').click(); await tick();
                        const returning = document.querySelector('[name="return_customer_id[]"]');
                        check(returning._searchableSelect, 'plan return search');
                        pick(returning, 'RETURN_CUSTOMER');
                        check(new FormData(document.getElementById('planning-form')).get('return_customer_id[]') === 'RETURN_CUSTOMER', 'plan return ID');
                        """.replace('RETURN_CUSTOMER', str(fixture.return_customer.id))
                    elif kind == 'fuel':
                        checks += r"""
                        const truck = document.getElementById('truck_select');
                        pick(truck, 'TRUCK'); await tick();
                        const phoi = document.getElementById('phoi_id');
                        check(!phoi._searchableSelect.input.disabled, 'truck enables eligible fuel phoi');
                        pick(phoi, 'PHOI');
                        check(new FormData(truck.form).get('phoi_id') === 'PHOI', 'fuel phoi selection');
                        """.replace('TRUCK', str(fixture.truck.id)).replace('PHOI', str(phoi.id))
                    self.check_browser(response.get_data(as_text=True), checks)
        finally:
            fixture.tearDown()


if __name__ == '__main__':
    unittest.main()
