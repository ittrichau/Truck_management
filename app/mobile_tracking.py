"""Opt-in Android tracking, isolated from trip and financial models."""
import hashlib
import math
import secrets
from datetime import datetime, timedelta, timezone

from app import db


class MobileTrackingState(db.Model):
    __tablename__ = 'mobile_tracking_states'

    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), primary_key=True)
    truck_id = db.Column(db.Integer, db.ForeignKey('trucks.id'), nullable=True)
    token_digest = db.Column(db.String(64), unique=True, nullable=True)
    credential_digest = db.Column(db.String(64), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    started_at = db.Column(db.DateTime, nullable=False)
    tracking_active = db.Column(db.Boolean, nullable=False, default=False)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    accuracy = db.Column(db.Float, nullable=True)
    captured_at = db.Column(db.DateTime, nullable=True)
    received_at = db.Column(db.DateTime, nullable=True)
    user = db.relationship('User')
    truck = db.relationship('Truck')

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode('utf-8')).hexdigest()

    @classmethod
    def issue(cls, user):
        if not user.is_active or user.role not in ('driver', 'admin'):
            raise ValueError('Chỉ tài xế hoặc admin được bật định vị thử nghiệm.')
        if user.is_driver():
            truck = user.current_truck
            manager = user.manager
            if (not truck or not truck.is_active or not manager or not manager.is_active
                    or manager.role != 'manager' or truck.manager_id != manager.id):
                raise ValueError('Tài xế cần được phân công xe và quản lý đang hoạt động.')
        now = datetime.utcnow()
        token = secrets.token_urlsafe(32)
        state = db.session.get(cls, user.id)
        if state is None:
            state = cls(user_id=user.id)
            db.session.add(state)
        state.truck_id = user.current_truck_id
        state.token_digest = cls.digest(token)
        state.credential_digest = cls.digest(user.password_hash)
        state.started_at = now
        state.expires_at = now + timedelta(hours=24)
        state.tracking_active = True
        state.latitude = state.longitude = state.accuracy = None
        state.captured_at = state.received_at = None
        return state, token

    @classmethod
    def authenticate(cls, token):
        if not token or len(token) > 128:
            return None
        state = cls.query.filter_by(token_digest=cls.digest(token), tracking_active=True).first()
        if not state or not state.is_eligible():
            return None
        return state

    def is_eligible(self):
        if not self.tracking_active or self.expires_at <= datetime.utcnow():
            return False
        user = self.user
        if (not user.is_active or user.role not in ('driver', 'admin')
                or self.credential_digest != self.digest(user.password_hash)
                or self.truck_id != user.current_truck_id):
            return False
        if user.is_driver() and (not self.truck or not self.truck.is_active
                or not user.manager or not user.manager.is_active
                or user.manager.role != 'manager' or self.truck.manager_id != user.manager_id):
            return False
        return True

    @staticmethod
    def parse_point(payload):
        if not isinstance(payload, dict):
            raise ValueError('Dữ liệu GPS không hợp lệ.')
        values = []
        for key, lower, upper in (('latitude', -90, 90), ('longitude', -180, 180),
                                   ('accuracy', 0, 100000)):
            value = payload.get(key)
            try:
                number = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else float('nan')
            except (OverflowError, ValueError):
                number = float('nan')
            if not math.isfinite(number) or not lower <= number <= upper:
                raise ValueError('Tọa độ hoặc độ chính xác GPS không hợp lệ.')
            values.append(number)
        try:
            timestamp = payload['captured_at']
            if not isinstance(timestamp, str) or len(timestamp) > 40:
                raise ValueError()
            captured = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
            if captured.tzinfo is None:
                raise ValueError()
            captured = captured.astimezone(timezone.utc).replace(tzinfo=None)
        except (ValueError, TypeError, KeyError, OverflowError):
            raise ValueError('Thời gian GPS phải có múi giờ hợp lệ.') from None
        now = datetime.utcnow()
        if not now - timedelta(minutes=30) <= captured <= now + timedelta(minutes=2):
            raise ValueError('Điểm GPS quá cũ hoặc thời gian thiết bị chưa đúng.')
        return dict(zip(('latitude', 'longitude', 'accuracy'), values), captured_at=captured)

    def accept_point(self, payload):
        point = self.parse_point(payload)
        if point['captured_at'] < self.started_at - timedelta(seconds=5):
            raise ValueError('Điểm GPS không thuộc phiên chia sẻ hiện tại.')
        # Compare-and-set prevents a delayed request overwriting a newer point/session.
        query = type(self).query.filter_by(user_id=self.user_id, token_digest=self.token_digest,
                                           tracking_active=True).filter(
            db.or_(type(self).captured_at.is_(None),
                   type(self).captured_at < point['captured_at']))
        return query.update(dict(point, received_at=datetime.utcnow()), synchronize_session=False) == 1

    def revoke(self):
        type(self).query.filter_by(user_id=self.user_id, token_digest=self.token_digest).update(
            dict(token_digest=None, tracking_active=False), synchronize_session=False)
