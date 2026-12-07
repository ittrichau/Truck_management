from app import db, login_manager
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, date
from decimal import Decimal
import json
import re


def collection_amount(value):
    """Parse a currency form value without rounding or accepting non-finite numbers."""
    text = str(value).strip()
    if len(text) > 32 or not re.fullmatch(
        r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?', text
    ):
        raise ValueError('Số tiền không hợp lệ.')
    amount = Decimal(text.replace(',', ''))
    if amount > Decimal('9999999999.99'):
        raise ValueError('Số tiền vượt quá giới hạn cho phép.')
    return amount


def adjust_manager_collection(target, amount, expected_amount, reason, actor, ip_address=None):
    """Adjust one confirmed debt row and its audit log in the caller's transaction."""
    if not actor.is_manager_or_admin():
        raise ValueError('Bạn không có quyền thực hiện thao tác này.')
    reason = reason.strip()
    if not reason or len(reason) > 500:
        raise ValueError('Vui lòng nhập lý do điều chỉnh, tối đa 500 ký tự.')
    new_amount = collection_amount(amount)
    expected = collection_amount(expected_amount)
    old_amount = target.manager_revenue_collected or Decimal('0')
    phoi = target if isinstance(target, Phoi) else target.phoi
    from app.access import can_access_phoi
    if not can_access_phoi(actor, phoi):
        raise ValueError('Chuyến không thuộc phạm vi được giao.')
    if phoi.status != 'confirmed':
        raise ValueError('Chỉ được điều chỉnh tiền thu của chuyến đã xác nhận.')
    if expected != old_amount:
        raise ValueError('Tiền đã thu vừa thay đổi. Vui lòng kiểm tra lại trước khi lưu.')
    if new_amount + (target.revenue_collected or Decimal('0')) > (target.revenue_full or Decimal('0')):
        raise ValueError('Tổng tiền tài xế và quản lý đã thu không thể vượt quá tiền phải thu.')
    if new_amount == old_amount:
        raise ValueError('Số tiền mới chưa thay đổi so với số tiền đã lưu.')

    # Compare-and-set: a stale correction must not overwrite a new collection.
    model = type(target)
    query = model.query.filter(
        model.id == target.id,
        model.manager_revenue_collected == expected,
        model.customer_id == target.customer_id,
        model.revenue_full == target.revenue_full,
        model.revenue_collected == target.revenue_collected,
    )
    if isinstance(target, Phoi):
        query = query.filter(Phoi.status == 'confirmed')
    else:
        query = query.filter(
            model.phoi_id == target.phoi_id,
            Phoi.query.filter(Phoi.id == model.phoi_id, Phoi.status == 'confirmed').exists(),
        )
    if not actor.is_admin():
        # Recheck ownership in the write predicate, not just before reading.
        from app.access import phois_query
        allowed_phois = phois_query(actor).with_entities(Phoi.id)
        if isinstance(target, Phoi):
            query = query.filter(Phoi.id.in_(allowed_phois))
        else:
            query = query.filter(model.phoi_id.in_(allowed_phois))
    if query.update({model.manager_revenue_collected: new_amount}, synchronize_session=False) != 1:
        raise ValueError('Dữ liệu chuyến vừa thay đổi. Vui lòng tải lại và kiểm tra trước khi lưu.')
    db.session.add(ActivityLog(
        user_id=actor.id,
        username=actor.username,
        action='UPDATE',
        resource_type='debt_collection',
        scope_truck_id=phoi.truck_id,
        resource_id=str(target.id),
        details=json.dumps({
            'customer_id': target.customer_id,
            'customer_name': target.customer.name if target.customer else '',
            'phoi_id': phoi.id,
            'phoi_number': phoi.phoi_number,
            'return_trip_id': target.id if isinstance(target, PhoiReturnTrip) else getattr(target, 'return_trip_id', None),
            'trip_order': target.trip_order if isinstance(target, PhoiReturnTrip) else (
                target.return_trip.trip_order if isinstance(target, PhoiCargoItem) and target.return_trip else None),
            'cargo_item_id': target.id if isinstance(target, PhoiCargoItem) else None,
            'old_amount': str(old_amount),
            'new_amount': str(new_amount),
            'reason': reason,
        }, ensure_ascii=False),
        ip_address=ip_address,
        method='POST',
        endpoint='debts.adjust_payment',
        status_code=302,
    ))
    db.session.expire(target, ['manager_revenue_collected'])

def generate_phoi_number():
    """Generate phoi number: P-YYYYMMDD-NNN"""
    today = date.today().strftime('%Y%m%d')
    last = Phoi.query.filter(Phoi.phoi_number.like(f'P-{today}-%')).order_by(Phoi.id.desc()).first()
    if last:
        num = int(last.phoi_number.split('-')[-1]) + 1
    else:
        num = 1
    return f'P-{today}-{num:03d}'

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

class User(UserMixin, db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    full_name = db.Column(db.String(100), nullable=False)
    phone = db.Column(db.String(15))
    role = db.Column(db.String(20), nullable=False, default='driver')  # driver, accountant, manager, admin
    is_active = db.Column(db.Boolean, default=True)
    current_truck_id = db.Column(db.Integer, db.ForeignKey('trucks.id'), nullable=True)
    manager_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    manager = db.relationship('User', remote_side=[id], foreign_keys=[manager_id])
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Ràng buộc cứng: mỗi current_truck_id chỉ xuất hiện tối đa 1 lần
    __table_args__ = (
        db.UniqueConstraint('current_truck_id', name='uq_driver_truck'),
    )
    
    # Relations
    current_truck = db.relationship('Truck', foreign_keys=[current_truck_id], post_update=True)
    created_phois = db.relationship('Phoi', foreign_keys='Phoi.driver_id', backref='driver', lazy='dynamic')
    confirmed_phois = db.relationship('Phoi', foreign_keys='Phoi.confirmed_by_id', backref='confirmer', lazy='dynamic')
    
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
    
    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
    
    def is_driver(self):
        return self.role == 'driver'
    
    def is_manager_or_admin(self):
        """Operational staff, including accountants; confirmation is checked separately."""
        return self.role in ['accountant', 'manager', 'admin']

    def is_accountant(self):
        return self.role == 'accountant'

    def can_confirm_phoi(self):
        return self.role in ['manager', 'admin']

    def can_view_customer_phone(self):
        return not self.is_accountant()
    
    def is_admin(self):
        return self.role == 'admin'
    
    def __repr__(self):
        return f'<User {self.full_name} ({self.role})>'

class Truck(db.Model):
    __tablename__ = 'trucks'
    id = db.Column(db.Integer, primary_key=True)
    license_plate = db.Column(db.String(20), unique=True, nullable=False)
    manager_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    manager = db.relationship('User', foreign_keys=[manager_id])
    brand = db.Column(db.String(50))
    capacity_ton = db.Column(db.Float)
    year = db.Column(db.Integer)
    fuel_rate = db.Column(db.Float, comment='Liters per 100km')
    current_km = db.Column(db.Integer, default=0)
    
    # Legacy issue dates/terms retained for migration and guarded rollback.
    inspection_date = db.Column(db.Date, nullable=True, comment='Ngày đăng kiểm gần nhất')
    inspection_expiry_months = db.Column(db.Integer, nullable=True, default=6, comment='Hạn đăng kiểm (tháng)')
    # Ngày cấp phù hiệu & hạn (tháng)
    permit_date = db.Column(db.Date, nullable=True, comment='Ngày cấp phù hiệu gần nhất')
    permit_expiry_months = db.Column(db.Integer, nullable=True, default=12, comment='Hạn phù hiệu (tháng)')
    inspection_expires_on = db.Column(db.Date, nullable=True, comment='Ngày hết hạn đăng kiểm nhập trực tiếp')
    permit_expires_on = db.Column(db.Date, nullable=True, comment='Ngày hết hạn phù hiệu nhập trực tiếp')
    # Existing insurance dates belong to personnel insurance; keep the stored column.
    insurance_expiry_date = db.Column(db.Date, nullable=True, comment='Ngày hết hạn bảo hiểm')
    body_insurance_expiry_date = db.Column(db.Date, nullable=True, comment='Ngày hết hạn bảo hiểm thân xe')
    
    # Notification tracking (cách 2 ngày nhắc lại)
    last_inspection_notified_at = db.Column(db.DateTime, nullable=True, comment='Lần cuối thông báo đăng kiểm sắp hết hạn')
    last_permit_notified_at = db.Column(db.DateTime, nullable=True, comment='Lần cuối thông báo phù hiệu sắp hết hạn')
    
    status = db.Column(db.String(20), default='available')  # available, in_trip, maintenance
    is_active = db.Column(db.Boolean, default=True)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relations
    phois = db.relationship('Phoi', backref='truck', lazy='dynamic')
    fuel_logs = db.relationship('FuelLog', backref='truck', lazy='dynamic')
    
    def trip_count(self):
        return self.phois.filter(Phoi.status == 'confirmed').count()
    
    def inspection_expiry_date(self):
        """The entered expiry date; legacy values are backfilled by migration."""
        return self.inspection_expires_on

    def inspection_days_until_expiry(self):
        """Days until inspection expires. Returns None if no data."""
        expiry = self.inspection_expiry_date()
        if not expiry:
            return None
        return (expiry - date.today()).days

    def permit_expiry_date(self):
        """The entered expiry date; never add a default term to this date."""
        return self.permit_expires_on

    def permit_days_until_expiry(self):
        """Days until permit expires. Returns None if no data."""
        expiry = self.permit_expiry_date()
        if not expiry:
            return None
        return (expiry - date.today()).days

    def insurance_days_until_expiry(self):
        """Days until personnel insurance expires; None when unknown."""
        if not self.insurance_expiry_date:
            return None
        return (self.insurance_expiry_date - date.today()).days

    def body_insurance_days_until_expiry(self):
        """Days until body insurance expires; None when unknown."""
        if not self.body_insurance_expiry_date:
            return None
        return (self.body_insurance_expiry_date - date.today()).days

    def has_expired_documents(self, today=None):
        """Include today's expiries, matching the red badges in the truck list."""
        today = today or date.today()
        return any(expiry is not None and expiry <= today for expiry in (
            self.inspection_expiry_date(), self.permit_expiry_date(),
            self.body_insurance_expiry_date, self.insurance_expiry_date,
        ))

    def inspection_should_notify(self):
        """Check if should notify about inspection expiry (within 15 days + every 2 days)."""
        days = self.inspection_days_until_expiry()
        if days is None or days > 15:
            return False
        if days < 0:
            return True
        if not self.last_inspection_notified_at:
            return True
        return (datetime.utcnow() - self.last_inspection_notified_at).days >= 2

    def permit_should_notify(self):
        """Check if should notify about permit expiry (within 15 days + every 2 days)."""
        days = self.permit_days_until_expiry()
        if days is None or days > 15:
            return False
        if days < 0:
            return True
        if not self.last_permit_notified_at:
            return True
        return (datetime.utcnow() - self.last_permit_notified_at).days >= 2

    @staticmethod
    def get_expiry_warnings():
        """Return list of (truck, type, days_left) for trucks with expiring docs."""
        from datetime import datetime as dt
        warnings = []
        trucks = Truck.query.filter_by(is_active=True).all()
        for t in trucks:
            insp_days = t.inspection_days_until_expiry()
            if insp_days is not None and insp_days <= 15 and t.inspection_should_notify():
                warnings.append((t, 'inspection', insp_days))
            perm_days = t.permit_days_until_expiry()
            if perm_days is not None and perm_days <= 15 and t.permit_should_notify():
                warnings.append((t, 'permit', perm_days))
        return warnings

    @staticmethod
    def mark_expiry_notified(notified_truck_ids, notified_types):
        """Update last_notified timestamps for sent notifications."""
        from datetime import datetime as dt
        now = dt.utcnow()
        for tid in notified_truck_ids:
            truck = Truck.query.get(tid)
            if not truck:
                continue
            if 'inspection' in notified_types.get(tid, []):
                truck.last_inspection_notified_at = now
            if 'permit' in notified_types.get(tid, []):
                truck.last_permit_notified_at = now

    def needs_refuel_warning(self):
        """Check if truck needs refuel (every 2 trips)"""
        trip_count = self.trip_count()
        if trip_count % 2 == 0 and trip_count > 0:
            last_fuel = FuelLog.query.filter_by(truck_id=self.id).order_by(FuelLog.refuel_date.desc()).first()
            if not last_fuel or (datetime.utcnow().date() - last_fuel.refuel_date).days > 7:
                return True
        return False
    
    def __repr__(self):
        return f'<Truck {self.license_plate}>'

manager_customers = db.Table(
    'manager_customers',
    db.Column('manager_id', db.Integer, db.ForeignKey('users.id'), primary_key=True),
    db.Column('customer_id', db.Integer, db.ForeignKey('customers.id'), primary_key=True),
)


class Customer(db.Model):
    __tablename__ = 'customers'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    cargo_type = db.Column(db.String(100))
    default_origin = db.Column(db.String(200))
    default_destination = db.Column(db.String(200))
    contact_phone = db.Column(db.String(15))
    notes = db.Column(db.Text)
    is_active = db.Column(db.Boolean, default=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relations
    created_by = db.relationship('User', backref='customers')
    managers = db.relationship('User', secondary='manager_customers', lazy='select')
    phois = db.relationship('Phoi', backref='customer', lazy='dynamic')
    
    def __repr__(self):
        return f'<Customer {self.name} - {self.cargo_type}>'

class CargoTripMixin:
    """The existing trip fields remain customer #1; only customers #2/#3 are children."""

    def additional_cargo(self):
        query = self.cargo_items
        if isinstance(self, Phoi):
            query = query.filter_by(return_trip_id=None)
        return query.all()

    def cargo_rows(self):
        return [self, *self.additional_cargo()]

    def trip_revenue_full(self):
        return sum((row.revenue_full or Decimal('0') for row in self.cargo_rows()), Decimal('0'))

    def cargo_summary(self):
        rows = self.cargo_rows()
        if len(rows) == 1:
            return self.cargo_description or ''
        # Planning may adopt this into its existing String(300); full cargo stays on the phơi.
        limit = (300 - 2 * (len(rows) - 1)) // len(rows)
        parts = []
        for row in rows:
            part = f'{row.customer.name if row.customer else "Chưa chọn khách"}: {row.cargo_description or "Chưa ghi hàng"}'
            parts.append(part if len(part) <= limit else part[:limit - 1] + '…')
        return '; '.join(parts)

    def cargo_form_data(self, include_manager=True):
        rows = [row.form_data() for row in self.additional_cargo()]
        if not include_manager:
            for row in rows:
                row.pop('manager_revenue_collected', None)
        return rows


class Phoi(CargoTripMixin, db.Model):
    __tablename__ = 'phoi'
    id = db.Column(db.Integer, primary_key=True)
    phoi_number = db.Column(db.String(20), unique=True, nullable=False)
    
    # Tài xế
    driver_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    truck_id = db.Column(db.Integer, db.ForeignKey('trucks.id'), nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey('customers.id'))
    is_substitute = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        comment='Chuyến chạy giùm, dùng cặp xe-tài xế khác với gán mặc định'
    )
    
    # Thông tin chuyến
    departure_date = db.Column(db.Date, nullable=False)
    return_date = db.Column(db.Date)
    origin = db.Column(db.String(200), nullable=False)
    destination = db.Column(db.String(200), nullable=False)
    cargo_description = db.Column(db.String(300))
    cargo_weight_tons = db.Column(db.Numeric(10, 3), nullable=True, comment='Khối lượng hàng theo phiếu cân (tấn)')
    weigh_ticket_number = db.Column(db.String(100), nullable=True, comment='Số phiếu cân')
    
    # Số km
    km_start = db.Column(db.Integer, default=0)
    km_end = db.Column(db.Integer, default=0)
    km_total = db.Column(db.Integer, default=0)
    
    # Tiền
    payment_method = db.Column(db.String(20), nullable=False, default='fixed', comment='fixed hoặc per_ton')
    price_per_ton = db.Column(db.Numeric(12, 2), nullable=True, comment='Đơn giá vận chuyển mỗi tấn')
    revenue_full = db.Column(db.Numeric(12, 2), default=0, comment='Tổng doanh thu full chuyến')
    revenue_collected = db.Column(db.Numeric(12, 2), default=0, comment='Tiền mặt tài xế đã thu')
    manager_revenue_collected = db.Column(db.Numeric(12, 2), default=0, nullable=False, comment='Tiền quản lý/chủ xe đã nhận trực tiếp')
    driver_wage = db.Column(db.Numeric(12, 2), default=0, comment='Phí công tài xế (manager nhập)')
    driver_advance = db.Column(
        db.Numeric(12, 2), nullable=False, default=0, server_default='0',
        comment='Tiền quản lý/chủ xe đã ứng trước cho tài xế',
    )
    
    # Trạng thái
    status = db.Column(db.String(20), default='draft')  # draft, submitted, confirmed, cancelled
    notes = db.Column(db.Text)

    # Hủy phơi (chỉ manager/admin thực hiện khi phơi còn draft)
    cancelled_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    cancelled_at = db.Column(db.DateTime)
    cancellation_reason = db.Column(db.Text)
    
    # Người xác nhận
    confirmed_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    confirmed_at = db.Column(db.DateTime)
    
    # Timestamps
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relations
    expenses = db.relationship('PhoiExpense', backref='phoi', lazy='dynamic', cascade='all, delete-orphan')
    return_trips = db.relationship(
        'PhoiReturnTrip',
        backref='phoi',
        lazy='dynamic',
        cascade='all, delete-orphan',
        order_by='PhoiReturnTrip.trip_order'
    )
    attachments = db.relationship(
        'PhoiAttachment',
        backref='phoi',
        lazy='dynamic',
        cascade='all, delete-orphan',
        order_by='PhoiAttachment.created_at'
    )
    cargo_items = db.relationship(
        'PhoiCargoItem', backref='phoi', lazy='dynamic',
        cascade='all, delete-orphan', foreign_keys='PhoiCargoItem.phoi_id',
        order_by='PhoiCargoItem.item_order',
    )
    
    def attachment_count(self, attachment_type):
        return self.attachments.filter_by(attachment_type=attachment_type).count()

    def calculate_km_total(self):
        if self.km_start is not None and self.km_end is not None and self.km_end >= self.km_start:
            self.km_total = self.km_end - self.km_start
        return self.km_total
    
    def fuel_expenses(self):
        """Chi phí xăng của phơi; dữ liệu cũ gắn nhiều phơi được chia đều để không trừ lặp."""
        total = 0
        for fuel_log in self.fuel_logs:
            attached_count = fuel_log.attached_phoi_count()
            if attached_count:
                total += fuel_log.total_cost / attached_count
        return total

    def driver_fuel_expenses(self):
        """Tiền xăng do tài xế tự chi/ứng gắn với phơi này; dữ liệu cũ gắn nhiều phơi được chia đều."""
        total = 0
        for fuel_log in self.fuel_logs:
            if fuel_log.paid_by == 'driver':
                attached_count = fuel_log.attached_phoi_count()
                if attached_count:
                    total += fuel_log.total_cost / attached_count
        return total

    def total_expenses(self):
        """Tổng chi phí chủ xe của toàn bộ phơi, gồm cả xăng đã gắn vào phơi."""
        return (
            sum(exp.amount for exp in self.expenses.all())
            + sum(trip.porter_fee for trip in self.return_trips.all())
            + self.fuel_expenses()
        )

    def driver_out_of_pocket_expenses(self):
        """Các khoản tài xế tự chi/ứng, gồm toàn bộ tiền bốc vác và xăng do tài xế tự trả của phơi."""
        other = sum(exp.amount for exp in self.expenses.filter_by(category='other').all())
        repair_paid = sum(
            exp.amount for exp in self.expenses.filter_by(category='repair', driver_paid=True).all()
        )
        porter_fee = sum(exp.amount for exp in self.expenses.filter_by(category='porter_fee').all())
        return_trip_porter_fee = sum(trip.porter_fee for trip in self.return_trips.all())
        return other + repair_paid + porter_fee + return_trip_porter_fee + self.driver_fuel_expenses()

    def total_km_all_trips(self):
        """Tổng KM của cả chuyến đi-về, đo bằng một lần ghi đồng hồ."""
        return self.km_total

    def total_revenue_full(self):
        """Tổng doanh thu của chuyến đi và tất cả chuyến về."""
        return sum((row.revenue_full or Decimal('0') for row in self.all_cargo_rows()), Decimal('0'))

    def total_revenue_collected(self):
        """Tổng tiền tài xế đã thu của chuyến đi và tất cả chuyến về."""
        return sum((row.revenue_collected or Decimal('0') for row in self.all_cargo_rows()), Decimal('0'))

    def all_cargo_rows(self):
        return [self, *self.return_trips.all(), *self.cargo_items.all()]

    def total_manager_revenue_collected(self):
        return sum((row.manager_revenue_collected or Decimal('0') for row in self.all_cargo_rows()), Decimal('0'))
    
    def balance(self):
        """
        Tính balance toàn phơi:
        - Dương: Chủ xe phải trả thêm cho tài xế
        - Âm: Tài xế phải nộp lại cho chủ xe
        - Tiền bốc vác luôn do tài xế ứng trước; phí đường do chủ xe thanh toán trực tiếp.
        """
        owner_owes = self.driver_out_of_pocket_expenses() + self.driver_wage
        driver_owes = self.total_revenue_collected()
        return owner_owes - driver_owes

    def settlement_balance(self):
        """Tiền còn quyết toán sau khi trừ tiền quản lý đã ứng, không đổi chi phí/lợi nhuận."""
        return self.balance() - (self.driver_advance or Decimal('0'))

    def record_driver_advance(self, raw_amount, received):
        """Record the declared advance; an unchecked declaration explicitly clears it."""
        amount = collection_amount(raw_amount) if received else Decimal('0')
        if received and amount <= 0:
            raise ValueError('Vui lòng nhập tiền ứng lớn hơn 0 khi chọn có nhận tiền ứng.')
        self.driver_advance = amount
    
    def owner_profit(self):
        """Lợi nhuận chủ xe của toàn bộ phơi."""
        return self.total_revenue_full() - self.total_expenses() - self.driver_wage
    
    def __repr__(self):
        return f'<Phoi {self.phoi_number} [{self.status}]>'

class PhoiReturnTrip(CargoTripMixin, db.Model):
    """Một chuyến về thuộc một phơi; mỗi phơi có thể có nhiều chuyến về."""
    __tablename__ = 'phoi_return_trips'
    id = db.Column(db.Integer, primary_key=True)
    phoi_id = db.Column(db.Integer, db.ForeignKey('phoi.id', ondelete='CASCADE'), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customers.id'), nullable=True)
    trip_order = db.Column(db.Integer, nullable=False, default=1)
    return_date = db.Column(db.Date)
    origin = db.Column(db.String(200), nullable=False)
    destination = db.Column(db.String(200), nullable=False)
    cargo_description = db.Column(db.String(300))
    cargo_weight_tons = db.Column(db.Numeric(10, 3), nullable=True, comment='Khối lượng hàng chuyến về (tấn)')
    weigh_ticket_number = db.Column(db.String(100), nullable=True, comment='Số phiếu cân chuyến về')
    payment_method = db.Column(db.String(20), nullable=False, default='fixed', comment='fixed hoặc per_ton')
    price_per_ton = db.Column(db.Numeric(12, 2), nullable=True, comment='Đơn giá vận chuyển mỗi tấn')
    km_start = db.Column(db.Integer)
    km_end = db.Column(db.Integer)
    km_total = db.Column(db.Integer, nullable=False, default=0)
    revenue_full = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    revenue_collected = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    manager_revenue_collected = db.Column(db.Numeric(12, 2), nullable=False, default=0, comment='Tiền quản lý/chủ xe đã nhận trực tiếp')
    porter_fee = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    customer = db.relationship('Customer', backref=db.backref('return_trips', lazy='dynamic'))
    cargo_items = db.relationship(
        'PhoiCargoItem', backref='return_trip', lazy='dynamic',
        cascade='all, delete-orphan', foreign_keys='PhoiCargoItem.return_trip_id',
        order_by='PhoiCargoItem.item_order',
    )
    expenses = db.relationship(
        'PhoiExpense', backref='return_trip', lazy='dynamic',
        cascade='all, delete-orphan', foreign_keys='PhoiExpense.return_trip_id'
    )
    attachments = db.relationship(
        'PhoiAttachment',
        backref='return_trip',
        lazy='dynamic',
        cascade='all, delete-orphan',
        foreign_keys='PhoiAttachment.return_trip_id'
    )

    def attachment_count(self, attachment_type):
        return self.attachments.filter_by(attachment_type=attachment_type).count()

    def calculate_km_total(self):
        if self.km_start is not None and self.km_end is not None and self.km_end >= self.km_start:
            self.km_total = self.km_end - self.km_start
        return self.km_total

    def __repr__(self):
        return f'<PhoiReturnTrip #{self.trip_order} of phoi {self.phoi_id}>'

class PhoiCargoItem(db.Model):
    """An additional customer on an outbound or return trip (the first stays on the trip)."""
    __tablename__ = 'phoi_cargo_items'
    id = db.Column(db.Integer, primary_key=True)
    phoi_id = db.Column(db.Integer, db.ForeignKey('phoi.id', ondelete='CASCADE'), nullable=False, index=True)
    return_trip_id = db.Column(db.Integer, db.ForeignKey('phoi_return_trips.id', ondelete='CASCADE'), index=True)
    item_order = db.Column(db.Integer, nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey('customers.id'), nullable=False, index=True)
    cargo_description = db.Column(db.String(300), nullable=False)
    cargo_weight_tons = db.Column(db.Numeric(10, 3))
    payment_method = db.Column(db.String(20), nullable=False, default='fixed')
    price_per_ton = db.Column(db.Numeric(12, 2))
    revenue_full = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    revenue_collected = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    manager_revenue_collected = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    customer = db.relationship('Customer')
    __table_args__ = (
        db.CheckConstraint('item_order BETWEEN 2 AND 3', name='ck_cargo_item_order'),
        db.CheckConstraint("payment_method IN ('fixed', 'per_ton')", name='ck_cargo_payment_method'),
        db.CheckConstraint('revenue_full >= 0 AND revenue_collected >= 0 AND manager_revenue_collected >= 0', name='ck_cargo_nonnegative'),
    )

    def form_data(self):
        fields = ('id', 'customer_id', 'cargo_description', 'payment_method', 'cargo_weight_tons',
                  'price_per_ton', 'revenue_full', 'revenue_collected', 'manager_revenue_collected')
        return {field: str(getattr(self, field)) if getattr(self, field) is not None else '' for field in fields}


class PhoiAttachment(db.Model):
    """Compressed image evidence attached to a phơi or a specific repair expense."""
    __tablename__ = 'phoi_attachments'
    id = db.Column(db.Integer, primary_key=True)
    phoi_id = db.Column(db.Integer, db.ForeignKey('phoi.id', ondelete='CASCADE'), nullable=False, index=True)
    expense_id = db.Column(db.Integer, db.ForeignKey('phoi_expenses.id', ondelete='CASCADE'), nullable=True, index=True)
    return_trip_id = db.Column(db.Integer, db.ForeignKey('phoi_return_trips.id', ondelete='CASCADE'), nullable=True, index=True)
    attachment_type = db.Column(db.String(30), nullable=False, index=True)
    original_filename = db.Column(db.String(255), nullable=False)
    storage_key = db.Column(db.String(500), nullable=False, unique=True)
    mime_type = db.Column(db.String(100), nullable=False, default='image/jpeg')
    file_size = db.Column(db.Integer, nullable=False)
    width = db.Column(db.Integer, nullable=False)
    height = db.Column(db.Integer, nullable=False)
    notes = db.Column(db.String(500))
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    uploaded_by = db.relationship('User', backref='phoi_attachments')

    TYPES = {
        'km_start': 'Ảnh KM đầu',
        'km_end': 'Ảnh KM cuối',
        'weigh_ticket': 'Phiếu cân',
        'repair_receipt': 'Hóa đơn sửa xe',
        'other': 'Chứng từ khác',
    }

    def type_label(self):
        return self.TYPES.get(self.attachment_type, self.attachment_type)

    def __repr__(self):
        return f'<PhoiAttachment {self.attachment_type} for phoi {self.phoi_id}>'

class PhoiExpense(db.Model):
    __tablename__ = 'phoi_expenses'
    id = db.Column(db.Integer, primary_key=True)
    phoi_id = db.Column(db.Integer, db.ForeignKey('phoi.id'), nullable=False)
    return_trip_id = db.Column(
        db.Integer, db.ForeignKey('phoi_return_trips.id', ondelete='CASCADE'),
        nullable=True, index=True
    )
    category = db.Column(db.String(30), nullable=False)  # porter_fee, toll_fee, repair, other
    description = db.Column(db.String(200))
    amount = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    is_home_repair = db.Column(db.Boolean, nullable=False, default=False)
    repair_location = db.Column(db.String(200))
    driver_paid = db.Column(db.Boolean, nullable=False, default=False, comment='Tài xế tự ứng tiền sửa xe bên ngoài')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    attachments = db.relationship(
        'PhoiAttachment',
        backref='expense',
        lazy='dynamic',
        cascade='all, delete-orphan',
        foreign_keys='PhoiAttachment.expense_id'
    )
    
    CATEGORIES = {
        'porter_fee': 'Bồi dưỡng bốc vác',
        'toll_fee': 'Phí đường',
        'repair': 'Sửa xe',
        'other': 'Chi phí khác'
    }
    
    def category_label(self):
        return self.CATEGORIES.get(self.category, self.category)
    
    def __repr__(self):
        return f'<PhoiExpense {self.category}: {self.amount}>'

# Bảng trung gian: nhiều-nhiều giữa FuelLog và Phoi
fuel_log_phois = db.Table('fuel_log_phois',
    db.Column('fuel_log_id', db.Integer, db.ForeignKey('fuel_logs.id'), primary_key=True),
    db.Column('phoi_id', db.Integer, db.ForeignKey('phoi.id'), primary_key=True)
)

class FuelPrice(db.Model):
    """Bảng giá xăng theo khung thời gian – admin quản lý"""
    __tablename__ = 'fuel_prices'
    id = db.Column(db.Integer, primary_key=True)
    price_per_liter = db.Column(db.Numeric(12, 2), nullable=False)
    effective_from = db.Column(db.DateTime, nullable=False, comment='Thời điểm bắt đầu hiệu lực')
    effective_to = db.Column(db.DateTime, nullable=True, comment='NULL = đang hiệu lực')
    is_active = db.Column(db.Boolean, default=True)
    notes = db.Column(db.Text)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    created_by = db.relationship('User', backref='fuel_prices')
    
    def is_effective(self, check_datetime=None):
        """Kiểm tra giá có hiệu lực tại thời điểm check_datetime không"""
        if check_datetime is None:
            check_datetime = datetime.utcnow()
        if not self.is_active or check_datetime < self.effective_from:
            return False
        if self.effective_to is not None and check_datetime > self.effective_to:
            return False
        return True
    
    @staticmethod
    def get_active_price(at_datetime=None):
        """Lấy giá đang hiệu lực tại thời điểm at_datetime"""
        if at_datetime is None:
            at_datetime = datetime.utcnow()
        from sqlalchemy import or_
        return FuelPrice.query.filter(
            FuelPrice.is_active == True,
            FuelPrice.effective_from <= at_datetime,
            or_(FuelPrice.effective_to >= at_datetime, FuelPrice.effective_to == None)
        ).order_by(FuelPrice.effective_from.desc()).first()
    
    def __repr__(self):
        fmt_from = self.effective_from.strftime('%d/%m/%Y %H:%M')
        if self.effective_to:
            fmt_to = self.effective_to.strftime('%d/%m/%Y %H:%M')
        else:
            fmt_to = 'hiện tại'
        return f'<FuelPrice {self.price_per_liter}đ/L ({fmt_from}→{fmt_to})>'

class FuelLog(db.Model):
    __tablename__ = 'fuel_logs'
    id = db.Column(db.Integer, primary_key=True)
    truck_id = db.Column(db.Integer, db.ForeignKey('trucks.id'), nullable=False)
    liters = db.Column(db.Numeric(13, 3), nullable=False)
    price_per_liter = db.Column(db.Numeric(12, 2), nullable=False)
    total_cost = db.Column(db.Numeric(12, 2), nullable=False)
    paid_by = db.Column(db.String(20), nullable=False, default='owner', comment='owner hoặc driver')
    is_home_station = db.Column(db.Boolean, nullable=False, default=False, comment='Đổ tại cây xăng nhà')
    km_at_refuel = db.Column(db.Integer)
    refuel_date = db.Column(db.Date, nullable=False)
    is_substitute = db.Column(db.Boolean, default=False, comment='Tài xế đổ xăng cho xe không phải xe mặc định của mình (chạy giùm)')
    notes = db.Column(db.Text)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Phân bổ lại khi phơi nguồn bị hủy.
    allocation_status = db.Column(db.String(20), nullable=False, default='allocated')  # allocated, unallocated
    unallocated_from_cancelled_phoi_id = db.Column(db.Integer, db.ForeignKey('phoi.id'), nullable=True)
    
    # Relations
    created_by = db.relationship('User', backref='fuel_logs')
    unallocated_from_cancelled_phoi = db.relationship('Phoi', foreign_keys=[unallocated_from_cancelled_phoi_id])
    phois = db.relationship('Phoi', secondary=fuel_log_phois, backref='fuel_logs', lazy='dynamic')
    receipts = db.relationship('FuelReceipt', backref='fuel_log', lazy='dynamic', cascade='all, delete-orphan')
    
    def attached_phoi_count(self):
        """Số phơi được gắn vào lần đổ xăng này"""
        return self.phois.count()
    
    def __repr__(self):
        return f'<FuelLog {self.liters}L on {self.refuel_date}>'

class FuelReceipt(db.Model):
    """Ảnh hóa đơn hoặc ảnh xác nhận số lít cho lần đổ xăng."""
    __tablename__ = 'fuel_receipts'
    id = db.Column(db.Integer, primary_key=True)
    fuel_log_id = db.Column(db.Integer, db.ForeignKey('fuel_logs.id', ondelete='CASCADE'), nullable=False, index=True)
    original_filename = db.Column(db.String(255), nullable=False)
    storage_key = db.Column(db.String(500), nullable=False, unique=True)
    mime_type = db.Column(db.String(100), nullable=False, default='image/jpeg')
    file_size = db.Column(db.Integer, nullable=False)
    width = db.Column(db.Integer, nullable=False)
    height = db.Column(db.Integer, nullable=False)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    image_type = db.Column(db.String(20), nullable=False, default='receipt', comment='receipt hoặc liters')
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    uploaded_by = db.relationship('User', backref='fuel_receipts')

class ActivityLog(db.Model):
    """Ghi log mọi hành động thay đổi dữ liệu trên hệ thống."""
    __tablename__ = 'activity_logs'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    scope_truck_id = db.Column(db.Integer, db.ForeignKey('trucks.id'), nullable=True, index=True)
    scope_manager_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    username = db.Column(db.String(50), nullable=True)
    action = db.Column(db.String(20), nullable=False)  # CREATE, UPDATE, DELETE, LOGIN, LOGOUT
    resource_type = db.Column(db.String(50), nullable=True)
    resource_id = db.Column(db.String(50), nullable=True)
    details = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(45), nullable=True)
    user_agent = db.Column(db.String(200), nullable=True)
    method = db.Column(db.String(10), nullable=True)
    endpoint = db.Column(db.String(100), nullable=True)
    status_code = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    user = db.relationship('User', foreign_keys=[user_id], backref='activity_logs')

    def visible_details(self, actor):
        """Keep customer phone numbers out of the accountant's audit view."""
        if actor.can_view_customer_phone() or not self.details:
            return self.details
        try:
            details = json.loads(self.details)
        except (TypeError, ValueError):
            details = None
        if isinstance(details, dict):
            details.pop('contact_phone', None)
            return json.dumps(details, ensure_ascii=False)
        if self.resource_type == 'customers':
            return 'Chi tiết khách hàng đã được ẩn.'
        return self.details

    def debt_collection_details(self):
        """Structured correction details for the Vietnamese audit view."""
        if self.resource_type != 'debt_collection':
            return None
        try:
            details = json.loads(self.details or '{}')
        except (TypeError, ValueError):
            return None
        return details if isinstance(details, dict) else None

    def __repr__(self):
        return f'<ActivityLog {self.action} {self.resource_type} by {self.username}>'

import logging

logger = logging.getLogger(__name__)


def seed_default_data():
    """Create default data if database is empty (kept for backward compatibility)."""
    if User.query.first() is not None:
        logger.info("Database already has data. Skipping seed.")
        return

    from flask import current_app
    current_app.logger.info("Seeding default data...")

    # ---- Users ----
    admin = User(
        username='admin',
        full_name='Quản trị viên',
        phone='0999999999',
        role='admin'
    )
    admin.set_password('admin123')
    db.session.add(admin)

    manager = User(
        username='manager',
        full_name='Quản lý',
        phone='0999999998',
        role='manager'
    )
    manager.set_password('manager123')
    db.session.add(manager)

    driver_sample = User(
        username='driver1',
        full_name='Tài xế Nguyễn Văn A',
        phone='0999999997',
        role='driver'
    )
    driver_sample.set_password('driver123')
    db.session.add(driver_sample)

    driver_nghia = User(
        username='trongnghia',
        full_name='Trọng Nghĩa',
        phone='0900000001',
        role='driver'
    )
    driver_nghia.set_password('driver123')
    db.session.add(driver_nghia)

    driver_tinh = User(
        username='tinhnv',
        full_name='Nguyễn Văn Tỉnh',
        phone='0900000002',
        role='driver'
    )
    driver_tinh.set_password('driver123')
    db.session.add(driver_tinh)

    db.session.flush()

    # ---- Trucks ----
    license_plates = [
        "71H02942", "71H00539", "71H02293", "71H02933", "71H00473", "71H00458",
        "71H00927", "71H00996", "71H02288", "71C07511", "71H01602", "71C01099",
        "71C08111", "71C03321", "71C08004", "71C05479", "71C01477", "71C01617",
        "71C02114", "71C03140", "71C02118", "71C00536", "71C08138", "71C03178",
        "71H02313", "71C03735", "71H00972", "71H00737", "71C05562", "71C03931",
        "71C09296", "71H00823", "71C04558", "71C04376", "71C03701", "71C04480",
        "71C03806", "71C04615", "71C07426", "71C08609", "71H01362"
    ]
    # Remove duplicates preserving order
    license_plates = list(dict.fromkeys(license_plates))

    for plate in license_plates:
        t = Truck(
            license_plate=plate,
            brand='Huyndai',
            capacity_ton=15.0,
            year=2020,
            fuel_rate=30.0,
            current_km=10000,
            status='available'
        )
        db.session.add(t)

    db.session.flush()

    # ---- Customers ----
    customers_data = [
        {
            'name': 'Dừa anh Dĩ',
            'cargo_type': 'Dừa',
            'default_origin': 'Bến Tre',
            'default_destination': 'Tây Ninh',
            'notes': 'Lên hàng dừa, full chuyến 3.600.000đ'
        },
        {
            'name': 'Lúa dì Giỏi',
            'cargo_type': 'Lúa',
            'default_origin': 'Tây Ninh',
            'default_destination': 'Bến Tre',
            'notes': 'Về lúa, full chuyến 4.000.000đ'
        },
        {
            'name': 'Lúa chị Thơ',
            'cargo_type': 'Lúa',
            'default_origin': 'Tây Ninh',
            'default_destination': 'Bến Tre',
            'notes': 'Giống lúa dì Giỏi, full chuyến 4.000.000đ'
        },
        {
            'name': 'Củi a Quẹo',
            'cargo_type': 'Củi',
            'default_origin': 'Tây Ninh',
            'default_destination': 'Bến Tre',
            'notes': 'Chở củi từ Tây Ninh về Bến Tre'
        }
    ]

    for cdata in customers_data:
        c = Customer(
            name=cdata['name'],
            cargo_type=cdata['cargo_type'],
            default_origin=cdata['default_origin'],
            default_destination=cdata['default_destination'],
            notes=cdata['notes'],
            created_by_id=admin.id
        )
        db.session.add(c)

    db.session.commit()
    current_app.logger.info(
        f"Seed data created: 5 users, {len(license_plates)} trucks, {len(customers_data)} customers"
    )
