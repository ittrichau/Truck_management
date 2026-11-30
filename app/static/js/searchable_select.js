/* Enhance resource selects without changing their options, names or submitted IDs. */
(() => {
    'use strict';
    const names = ['truck_id', 'driver_id', 'customer_id', 'current_truck_id',
        'current_driver_id', 'return_trip_customer_id[]', 'return_customer_id[]',
        'phoi_id', 'manager_id', 'user'];
    const selector = names.map(name => `select[name="${name}"]`).join(',') +
        ',select[data-cargo-field="customer_id"]';
    const normalize = value => String(value).normalize('NFD').replace(/[\u0300-\u036f]/g, '')
        .replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase().trim().replace(/\s+/g, ' ');
    const labelOf = option => option ? option.label.trim().replace(/\s+/g, ' ') : '';
    let active = null;
    let matches = [];
    let highlighted = -1;
    let sequence = 0;
    let popup;

    function close() {
        if (!active) return;
        const control = active;
        active = null;
        popup.hidden = true;
        control.input.setAttribute('aria-expanded', 'false');
        control.input.removeAttribute('aria-activedescendant');
        control.sync();
    }

    function position() {
        if (!active) return;
        const rect = active.input.getBoundingClientRect();
        if (!rect.width || !rect.height) { close(); return; }
        const viewport = window.visualViewport;
        const top = viewport?.offsetTop || 0;
        const bottom = top + (viewport?.height || window.innerHeight);
        const below = bottom - rect.bottom - 8;
        const above = rect.top - top - 8;
        const upwards = below < 180 && above > below;
        popup.style.left = `${rect.left}px`;
        popup.style.width = `${rect.width}px`;
        popup.style.maxHeight = `${Math.max(48, Math.min(280, upwards ? above : below))}px`;
        popup.style.top = `${upwards ? rect.top - popup.offsetHeight - 4 : rect.bottom + 4}px`;
    }

    function highlight(index) {
        highlighted = index;
        Array.from(popup.children).forEach((item, number) => {
            item.classList.toggle('active', number === index);
        });
        const item = popup.children[index];
        if (item && matches[index]) {
            active.input.setAttribute('aria-activedescendant', item.id);
            if (item.offsetTop < popup.scrollTop) popup.scrollTop = item.offsetTop;
            else if (item.offsetTop + item.offsetHeight > popup.scrollTop + popup.clientHeight) {
                popup.scrollTop = item.offsetTop + item.offsetHeight - popup.clientHeight;
            }
        } else {
            active.input.removeAttribute('aria-activedescendant');
        }
    }

    function render(query = '') {
        const tokens = normalize(query).split(' ').filter(Boolean);
        matches = Array.from(active.select.options).filter(option =>
            !option.disabled && !option.hidden && !option.closest('optgroup')?.disabled &&
            !option.closest('optgroup')?.hidden &&
            tokens.every(token => normalize(labelOf(option)).includes(token)));
        popup.replaceChildren(...matches.map((option, index) => {
            const item = document.createElement('div');
            item.id = `searchable-option-${index}`;
            item.className = 'searchable-select-option';
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', String(option.selected));
            item.dataset.index = index;
            item.textContent = labelOf(option);
            return item;
        }));
        if (!matches.length) {
            const empty = document.createElement('div');
            empty.className = 'searchable-select-empty';
            empty.setAttribute('role', 'status');
            empty.textContent = 'Không tìm thấy kết quả';
            popup.append(empty);
        }
        popup.hidden = false;
        active.input.setAttribute('aria-expanded', 'true');
        highlight(query ? (matches.length ? 0 : -1) : matches.indexOf(active.select.selectedOptions[0]));
        position();
    }

    function open(control) {
        if (control.select.disabled || control.input.disabled) return;
        if (active !== control) {
            close();
            active = control;
            control.input.select();
        }
        render();
    }

    function choose(index) {
        const option = matches[index];
        if (!active || !option || active.select.disabled || option.disabled || option.hidden) return;
        const select = active.select;
        const changed = select.selectedIndex !== option.index;
        select.selectedIndex = option.index;
        close();
        if (changed) {
            select.dispatchEvent(new Event('input', { bubbles: true }));
            select.dispatchEvent(new Event('change', { bubbles: true }));
        }
        queueMicrotask(syncAll);
    }

    function initialize(select) {
        if (select._searchableSelect || select.multiple || select.size > 1) return;
        const input = document.createElement('input');
        input.type = 'text';
        input.className = select.className + ' searchable-select-input';
        input.id = `searchable-input-${++sequence}`;
        input.autocomplete = 'off';
        input.spellcheck = false;
        input.setAttribute('role', 'combobox');
        input.setAttribute('aria-autocomplete', 'list');
        input.setAttribute('aria-controls', popup.id);
        input.setAttribute('aria-expanded', 'false');
        input.setAttribute('aria-label', select.getAttribute('aria-label') || requiredFieldLabel(select));
        if (select.hasAttribute('aria-describedby')) input.setAttribute('aria-describedby', select.getAttribute('aria-describedby'));
        input.title = 'Gõ để tìm, dùng ↑ ↓ và Enter để chọn';
        const wrapper = document.createElement('div');
        wrapper.className = 'searchable-select';
        select.before(wrapper);
        wrapper.append(select, input);
        select.classList.add('searchable-select-native');
        select.tabIndex = -1;
        select.setAttribute('aria-hidden', 'true');
        const control = { select, input, sync() {
            input.disabled = select.matches(':disabled');
            input.setAttribute('aria-required', String(select.required));
            input.classList.toggle('is-invalid', select.classList.contains('is-invalid'));
            input.setAttribute('aria-invalid', String(select.classList.contains('is-invalid')));
            input.placeholder = labelOf(Array.from(select.options).find(option => !option.value)) || 'Gõ để tìm và chọn';
            if (active !== control) input.value = select.value ? labelOf(select.selectedOptions[0]) : '';
        } };
        select._searchableSelect = control;
        control.sync();
        input.addEventListener('focus', () => open(control));
        input.addEventListener('click', () => { if (active !== control) open(control); });
        input.addEventListener('input', () => {
            if (active !== control) { close(); active = control; }
            render(input.value);
        });
        input.addEventListener('blur', () => { if (active === control) close(); });
        input.addEventListener('keydown', event => {
            if (event.isComposing) return;
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault();
                if (active !== control) open(control);
                const direction = event.key === 'ArrowDown' ? 1 : -1;
                highlight(matches.length ? (highlighted < 0 ? (direction > 0 ? 0 : matches.length - 1)
                    : (highlighted + direction + matches.length) % matches.length) : -1);
            } else if (event.key === 'Enter' && active === control) {
                event.preventDefault();
                choose(highlighted);
            } else if (event.key === 'Escape' && active === control) {
                event.preventDefault();
                close();
            } else if (event.key === 'Tab' && active === control) {
                close();
            }
        });
        select.addEventListener('focus', () => input.focus());
        select.addEventListener('invalid', event => {
            event.preventDefault();
            select.classList.add('is-invalid');
            control.sync();
            input.focus();
        });
        Array.from(select.labels || []).forEach(label => label.addEventListener('click', event => {
            if (event.target === label) { event.preventDefault(); input.focus(); }
        }));
    }

    function scan(root) {
        if (root.matches?.(selector)) initialize(root);
        root.querySelectorAll?.(selector).forEach(initialize);
    }

    function syncAll() {
        document.querySelectorAll(selector).forEach(select => select._searchableSelect?.sync());
        if (active && (!active.select.isConnected || active.input.disabled)) close();
    }

    document.addEventListener('DOMContentLoaded', () => {
        popup = document.createElement('div');
        popup.id = 'searchable-select-listbox';
        popup.className = 'searchable-select-listbox';
        popup.setAttribute('role', 'listbox');
        popup.setAttribute('aria-label', 'Kết quả tìm kiếm');
        popup.hidden = true;
        document.body.append(popup);
        popup.addEventListener('pointerdown', event => event.preventDefault());
        popup.addEventListener('click', event => {
            const item = event.target.closest('[data-index]');
            if (item) choose(Number(item.dataset.index));
        });
        // Run after page-specific initialization has applied assignment locks and defaults.
        setTimeout(() => { scan(document); syncAll(); }, 0);
        new MutationObserver(mutations => {
            let changed = false;
            mutations.forEach(mutation => {
                if (popup.contains(mutation.target)) return;
                if (mutation.type === 'childList') mutation.addedNodes.forEach(node => {
                    if (node instanceof HTMLElement) scan(node);
                });
                if (mutation.target.closest?.('select')?.matches(selector) || mutation.target.matches?.('fieldset')) changed = true;
            });
            if (changed) {
                syncAll();
                if (active) render(active.input.value === labelOf(active.select.selectedOptions[0]) ? '' : active.input.value);
            }
            if (active && !active.select.isConnected) close();
        }).observe(document.body, { subtree: true, childList: true, characterData: true,
            attributes: true, attributeFilter: ['disabled', 'hidden', 'selected', 'label', 'value', 'required', 'class'] });
        document.addEventListener('change', () => queueMicrotask(syncAll));
        document.addEventListener('reset', () => setTimeout(() => { close(); syncAll(); }, 0));
        document.addEventListener('pointerdown', event => {
            if (active && event.target !== active.input && !popup.contains(event.target)) close();
        });
        document.addEventListener('scroll', event => { if (!popup.contains(event.target)) close(); }, true);
        window.addEventListener('resize', position);
        window.visualViewport?.addEventListener('resize', position);
        window.addEventListener('pageshow', syncAll);
    });
})();
