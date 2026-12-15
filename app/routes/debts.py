from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.models import Customer, Phoi, PhoiReturnTrip, PhoiCargoItem, Truck, adjust_manager_collection, collection_amount

from app.access import phois_query, trucks_query, customers_query, can_access_phoi

bp = Blueprint('debts', __name__)


def _customer_cargo_items(customer_id):
    return PhoiCargoItem.query.join(Phoi).filter(
        PhoiCargoItem.customer_id == customer_id, Phoi.status == 'confirmed',
        Phoi.id.in_(phois_query().with_entities(Phoi.id)),
    ).all()


@bp.route('/debts')
@login_required
def index():
    """Báo cáo công nợ chủ hàng từ các phơi đã xác nhận."""
    if not current_user.is_manager_or_admin():
        flash('Bạn không có quyền truy cập trang công nợ.', 'danger')
        return redirect(url_for('phoi.index'))

    customer_search = request.args.get('customer', '').strip()
    filter_truck_id = request.args.get('truck_id', type=int)
    payment_status = request.args.get('payment_status', 'all')
    start_date = request.args.get('start_date', '').strip()
    end_date = request.args.get('end_date', '').strip()

    start_day = end_day = None
    if start_date:
        try:
            start_day = datetime.strptime(start_date, '%Y-%m-%d').date()
        except ValueError:
            start_date = ''
    if end_date:
        try:
            end_day = datetime.strptime(end_date, '%Y-%m-%d').date()
        except ValueError:
            end_date = ''
    phois = phois_query().filter_by(status='confirmed').order_by(
        Phoi.departure_date.desc(), Phoi.id.desc()
    ).all()

    customer_debts = defaultdict(
        lambda: {
            'customer': None,
            'revenue_full': Decimal('0'),
            'revenue_collected': Decimal('0'),
            'trip_count': 0,
        }
    )

    def add_debt(customer, revenue_full, driver_collected, manager_collected):
        if not customer:
            return
        debt = customer_debts[customer.id]
        debt['customer'] = customer
        debt['revenue_full'] += revenue_full or Decimal('0')
        debt['revenue_collected'] += (
            (driver_collected or Decimal('0')) + (manager_collected or Decimal('0'))
        )
        debt['trip_count'] += 1

    def within_date_range(day):
        return not ((start_day and (not day or day < start_day)) or
                    (end_day and (not day or day > end_day)))

    for phoi in phois:
        if within_date_range(phoi.departure_date):
            if not filter_truck_id or phoi.truck_id == filter_truck_id:
                add_debt(
                    phoi.customer,
                    phoi.revenue_full,
                    phoi.revenue_collected,
                    phoi.manager_revenue_collected,
                )
        for return_trip in phoi.return_trips:
            if within_date_range(return_trip.return_date or phoi.departure_date):
                if not filter_truck_id or phoi.truck_id == filter_truck_id:
                    add_debt(
                        return_trip.customer,
                        return_trip.revenue_full,
                        return_trip.revenue_collected,
                        return_trip.manager_revenue_collected,
                    )
        for row in phoi.cargo_items:
            day = (row.return_trip.return_date if row.return_trip else None) or phoi.departure_date
            if within_date_range(day) and (not filter_truck_id or phoi.truck_id == filter_truck_id):
                add_debt(row.customer, row.revenue_full, row.revenue_collected, row.manager_revenue_collected)

    debts = []
    for debt in customer_debts.values():
        debt['outstanding'] = debt['revenue_full'] - debt['revenue_collected']
        if customer_search and customer_search.casefold() not in debt['customer'].name.casefold():
            continue
        if payment_status == 'unpaid' and debt['outstanding'] <= 0:
            continue
        if payment_status == 'paid' and debt['outstanding'] > 0:
            continue
        debts.append(debt)
    debts.sort(key=lambda debt: (-debt['outstanding'], debt['customer'].name.lower()))

    totals = {
        'revenue_full': sum((debt['revenue_full'] for debt in debts), Decimal('0')),
        'revenue_collected': sum((debt['revenue_collected'] for debt in debts), Decimal('0')),
        'outstanding': sum((debt['outstanding'] for debt in debts), Decimal('0')),
    }
    return render_template(
        'debts/index.html',
        debts=debts,
        totals=totals,
        customer_search=customer_search,
        trucks=trucks_query().order_by(Truck.license_plate).all(),
        filter_truck_id=filter_truck_id,
        payment_status=payment_status,
        start_date=start_date,
        end_date=end_date,
    )


@bp.route('/debts/customer/<int:customer_id>/print', endpoint='customer_print')
@bp.route('/debts/customer/<int:customer_id>')
@login_required
def customer_detail(customer_id):
    """Chi tiết công nợ của một khách hàng — danh sách phơi còn nợ."""
    if not current_user.is_manager_or_admin():
        flash('Bạn không có quyền truy cập trang công nợ.', 'danger')
        return redirect(url_for('phoi.index'))

    customer = customers_query(include_history=True).filter_by(id=customer_id).first_or_404()
    print_view = request.endpoint == 'debts.customer_print'
    show_all = print_view or request.args.get('all') == '1'
    filter_truck_id = request.args.get('truck_id', type=int)
    payment_status = request.args.get('payment_status', 'unpaid')
    start_date = request.args.get('start_date', '').strip()
    end_date = request.args.get('end_date', '').strip()
    start_day = end_day = None
    if start_date:
        try:
            start_day = datetime.strptime(start_date, '%Y-%m-%d').date()
        except ValueError:
            start_date = ''
    if end_date:
        try:
            end_day = datetime.strptime(end_date, '%Y-%m-%d').date()
        except ValueError:
            end_date = ''

    # --- Thu thập tất cả các "dòng nợ" (phơi chính + chuyến về) của khách ---
    debt_rows = []

    # Phơi chính mà khách là chủ hàng
    main_phois = (
        phois_query()
        .filter_by(status='confirmed', customer_id=customer_id)
        .order_by(Phoi.departure_date.desc(), Phoi.id.desc())
        .all()
    )
    for phoi in main_phois:
        rf = phoi.revenue_full or Decimal('0')
        rc = (phoi.revenue_collected or Decimal('0')) + (phoi.manager_revenue_collected or Decimal('0'))
        outstanding = rf - rc
        debt_rows.append({
            'phoi': phoi,
            'return_trip': None,
            'revenue_full': rf,
            'revenue_collected': rc,
            'outstanding': outstanding,
            'date': phoi.departure_date,
            'truck_number': phoi.truck.license_plate if phoi.truck else '',
        })

    # Chuyến về mà khách là chủ hàng (khác với phơi chính)
    return_trips = (
        PhoiReturnTrip.query
        .filter_by(customer_id=customer_id)
        .join(Phoi, PhoiReturnTrip.phoi_id == Phoi.id)
        .filter(Phoi.status == 'confirmed', Phoi.id.in_(phois_query().with_entities(Phoi.id)))
        .order_by(PhoiReturnTrip.return_date.desc(), PhoiReturnTrip.id.desc())
        .all()
    )
    for rt in return_trips:
        # Bỏ qua nếu phơi chính cũng thuộc khách này (tránh đếm 2 lần nếu cùng khách)
        rf = rt.revenue_full or Decimal('0')
        rc = (rt.revenue_collected or Decimal('0')) + (rt.manager_revenue_collected or Decimal('0'))
        outstanding = rf - rc
        debt_rows.append({
            'phoi': rt.phoi,
            'return_trip': rt,
            'revenue_full': rf,
            'revenue_collected': rc,
            'outstanding': outstanding,
            'date': rt.return_date or rt.phoi.departure_date,
            'truck_number': rt.phoi.truck.license_plate if rt.phoi.truck else '',
        })

    for row in _customer_cargo_items(customer_id):
        collected = (row.revenue_collected or Decimal('0')) + (row.manager_revenue_collected or Decimal('0'))
        debt_rows.append({
            'phoi': row.phoi, 'return_trip': row.return_trip, 'cargo_item': row,
            'revenue_full': row.revenue_full, 'revenue_collected': collected,
            'outstanding': row.revenue_full - collected,
            'date': (row.return_trip.return_date if row.return_trip else None) or row.phoi.departure_date,
            'truck_number': row.phoi.truck.license_plate,
        })

    # Sắp xếp: mới nhất trước
    debt_rows.sort(key=lambda r: (r['date'] or r['phoi'].departure_date), reverse=True)

    # Áp dụng bộ lọc trên từng lượt, bao gồm ngày riêng của chuyến về.
    all_rows = []
    for row in debt_rows:
        row_day = row['date']
        if filter_truck_id and row['phoi'].truck_id != filter_truck_id:
            continue
        if start_day and (not row_day or row_day < start_day):
            continue
        if end_day and (not row_day or row_day > end_day):
            continue
        if payment_status == 'unpaid' and row['outstanding'] <= 0:
            continue
        if payment_status == 'paid' and row['outstanding'] > 0:
            continue
        all_rows.append(row)
    total_outstanding = sum((r['outstanding'] for r in all_rows), Decimal('0'))
    total_revenue_full = sum((r['revenue_full'] for r in all_rows), Decimal('0'))
    total_revenue_collected = sum((r['revenue_collected'] for r in all_rows), Decimal('0'))

    displayed_rows = all_rows if show_all else all_rows[:20]
    has_more = len(all_rows) > 20 and not show_all
    trucks = trucks_query().order_by(Truck.license_plate).all()

    return render_template(
        'debts/customer_print.html' if print_view else 'debts/customer_detail.html',
        customer=customer,
        rows=displayed_rows,
        total_outstanding=total_outstanding,
        total_revenue_full=total_revenue_full,
        total_revenue_collected=total_revenue_collected,
        total_count=len(all_rows),
        show_all=show_all,
        has_more=has_more,
        trucks=trucks,
        filter_truck_id=filter_truck_id,
        payment_status=payment_status,
        start_date=start_date,
        end_date=end_date,
    )


@bp.route('/debts/customer/<int:customer_id>/collect', methods=['POST'])
@login_required
def collect_payment(customer_id):
    """Thu tiền từ khách — phân bổ vào manager_revenue_collected của các phơi cũ nhất trước."""
    if not current_user.is_manager_or_admin():
        flash('Bạn không có quyền thực hiện thao tác này.', 'danger')
        return redirect(url_for('phoi.index'))

    customer = customers_query(include_history=True).filter_by(id=customer_id).first_or_404()

    try:
        amount = collection_amount(request.form.get('amount', ''))
        if amount <= 0:
            raise ValueError
    except ValueError:
        flash('Số tiền không hợp lệ.', 'danger')
        return redirect(url_for('debts.customer_detail', customer_id=customer_id))

    notes = request.form.get('notes', '').strip()

    # --- Thu thập tất cả dòng còn nợ, sắp xếp CŨ NHẤT trước để phân bổ ---
    debt_rows = []

    main_phois = (
        phois_query()
        .filter_by(status='confirmed', customer_id=customer_id)
        .order_by(Phoi.departure_date.asc(), Phoi.id.asc())
        .all()
    )
    for phoi in main_phois:
        rf = phoi.revenue_full or Decimal('0')
        rc = (phoi.revenue_collected or Decimal('0')) + (phoi.manager_revenue_collected or Decimal('0'))
        if rf - rc > 0:
            debt_rows.append({'type': 'phoi', 'obj': phoi, 'outstanding': rf - rc})

    return_trips = (
        PhoiReturnTrip.query
        .filter_by(customer_id=customer_id)
        .join(Phoi, PhoiReturnTrip.phoi_id == Phoi.id)
        .filter(Phoi.status == 'confirmed', Phoi.id.in_(phois_query().with_entities(Phoi.id)))
        .order_by(PhoiReturnTrip.return_date.asc(), PhoiReturnTrip.id.asc())
        .all()
    )
    for rt in return_trips:
        rf = rt.revenue_full or Decimal('0')
        rc = (rt.revenue_collected or Decimal('0')) + (rt.manager_revenue_collected or Decimal('0'))
        if rf - rc > 0:
            debt_rows.append({'type': 'return_trip', 'obj': rt, 'outstanding': rf - rc})

    for row in _customer_cargo_items(customer_id):
        outstanding = row.revenue_full - (row.revenue_collected or Decimal('0')) - (row.manager_revenue_collected or Decimal('0'))
        if outstanding > 0:
            debt_rows.append({'type': 'cargo_item', 'obj': row, 'outstanding': outstanding})

    # Sắp xếp cũ nhất trước
    def row_date(r):
        obj = r['obj']
        if r['type'] == 'phoi':
            return (obj.departure_date, obj.id)
        if r['type'] == 'cargo_item':
            return ((obj.return_trip.return_date if obj.return_trip else None) or obj.phoi.departure_date, obj.id)
        return (obj.return_date or obj.phoi.departure_date, obj.id)

    debt_rows.sort(key=row_date)

    # --- Phân bổ tiền ---
    remaining = amount
    for row in debt_rows:
        if remaining <= 0:
            break
        obj = row['obj']
        can_apply = min(remaining, row['outstanding'])
        obj.manager_revenue_collected = (obj.manager_revenue_collected or Decimal('0')) + can_apply
        remaining -= can_apply

    db.session.commit()

    applied = amount - remaining
    msg = f'Đã ghi nhận thu {"{:,.0f}".format(applied)} đ từ {customer.name}.'
    if remaining > 0:
        msg += f' Lưu ý: {"{:,.0f}".format(remaining)} đ vượt quá tổng nợ và chưa được phân bổ.'
    if notes:
        msg += f' Ghi chú: {notes}.'
    flash(msg, 'success')
    return redirect(url_for('debts.customer_detail', customer_id=customer_id))


@bp.route('/debts/customer/<int:customer_id>/adjust/<trip_type>/<int:trip_id>', methods=['GET', 'POST'])
@login_required
def adjust_payment(customer_id, trip_type, trip_id):
    """Correct only the manager's collection, scoped to this customer's confirmed trip."""
    if not current_user.is_manager_or_admin():
        flash('Bạn không có quyền thực hiện thao tác này.', 'danger')
        return redirect(url_for('phoi.index'))

    customer = customers_query(include_history=True).filter_by(id=customer_id).first_or_404()
    if trip_type == 'phoi':
        target = Phoi.query.filter_by(
            id=trip_id, customer_id=customer_id, status='confirmed',
        ).first_or_404()
        phoi = target
    elif trip_type == 'return_trip':
        target = PhoiReturnTrip.query.join(Phoi).filter(
            PhoiReturnTrip.id == trip_id,
            PhoiReturnTrip.customer_id == customer_id,
            Phoi.status == 'confirmed',
        ).first_or_404()
        phoi = target.phoi
    elif trip_type == 'cargo_item':
        target = PhoiCargoItem.query.join(Phoi).filter(
            PhoiCargoItem.id == trip_id, PhoiCargoItem.customer_id == customer_id,
            Phoi.status == 'confirmed',
        ).first_or_404()
        phoi = target.phoi
    else:
        abort(404)

    if not can_access_phoi(current_user, phoi):
        abort(404)

    # Preserve only known filters; never redirect to a client-supplied URL.
    filters = {key: request.args[key] for key in (
        'truck_id', 'start_date', 'end_date', 'payment_status', 'all',
    ) if key in request.args}
    back_url = url_for('debts.customer_detail', customer_id=customer_id, **filters)
    error = None
    status_code = 200
    if request.method == 'POST':
        try:
            adjust_manager_collection(
                target, request.form.get('amount', ''),
                request.form.get('expected_amount', ''), request.form.get('reason', ''),
                current_user, request.remote_addr,
            )
            db.session.commit()
        except ValueError as exc:
            db.session.rollback()
            error = str(exc)
            status_code = 400
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception('Không thể lưu điều chỉnh tiền thu công nợ.')
            error = 'Không thể lưu điều chỉnh. Dữ liệu chưa được thay đổi, vui lòng thử lại.'
            status_code = 500
        else:
            flash('Đã điều chỉnh tiền quản lý đã thu và lưu nhật ký thay đổi.', 'success')
            return redirect(back_url)

    return render_template(
        'debts/adjust_payment.html', customer=customer, target=target, phoi=phoi,
        trip_type=trip_type, back_url=back_url, error=error,
    ), status_code
