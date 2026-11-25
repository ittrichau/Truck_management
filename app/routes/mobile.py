"""Admin APK distribution and narrowly scoped, bearer-only GPS ingestion."""
from datetime import datetime, timedelta
from pathlib import Path

from flask import Blueprint, abort, current_app, jsonify, render_template, request, send_file
from flask_login import current_user, login_required
from flask_limiter.util import get_remote_address

from app import csrf, db, limiter
from app.mobile_tracking import MobileTrackingState

bp = Blueprint('mobile', __name__)


@bp.after_request
def private_response(response):
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


def require_admin():
    if not current_user.is_admin():
        abort(403)


def apk_path():
    return Path(current_app.config['ANDROID_APK_PATH'])


@bp.get('/admin/android')
@login_required
def android():
    require_admin()
    return render_template('mobile/android.html', apk_available=apk_path().is_file())


@bp.get('/admin/android/download')
@login_required
def download():
    require_admin()
    if not apk_path().is_file():
        abort(404, description='Chưa có bản APK. Vui lòng build ứng dụng trước.')
    return send_file(apk_path(), mimetype='application/vnd.android.package-archive',
                     as_attachment=True, download_name='ql-xe-tai-android-test.apk', max_age=0)


@bp.get('/admin/gps')
@login_required
def locations():
    require_admin()
    states = MobileTrackingState.query.order_by(MobileTrackingState.received_at.desc()).all()
    now = datetime.utcnow()
    rows = []
    for state in states:
        # No token/credential values ever leave this route.
        active = state.is_eligible()
        fresh = bool(active and state.captured_at and state.received_at
                     and min(state.captured_at, state.received_at) > now - timedelta(minutes=3))
        rows.append(dict(state=state, active=active, fresh=fresh))
    return render_template('mobile/locations.html', rows=rows)


@bp.post('/api/mobile/session')
@limiter.limit('10 per minute')
def session():
    # Uses the existing web login and its CSRF protection, never accepts a posted user ID.
    if not current_user.is_authenticated:
        return jsonify(error='Vui lòng đăng nhập trong ứng dụng trước.'), 401
    try:
        state, token = MobileTrackingState.issue(current_user)
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        return jsonify(error=str(exc)), 403
    return jsonify(token=token, user_id=state.user_id, full_name=current_user.full_name,
                   expires_at=state.expires_at.isoformat() + 'Z')


def bearer_state():
    authorization = request.headers.get('Authorization', '')
    if not authorization.startswith('Bearer '):
        return None
    return MobileTrackingState.authenticate(authorization[7:])


def gps_rate_key():
    # Trucks sharing a mobile hotspot must not consume one another's quota.
    state = bearer_state()
    return 'gps-user:' + str(state.user_id) if state else 'gps-ip:' + get_remote_address()


@bp.post('/api/mobile/location')
@csrf.exempt
@limiter.limit('30 per minute', key_func=gps_rate_key)
def location():
    state = bearer_state()
    if state is None:
        return jsonify(error='Phiên định vị hết hạn hoặc đã bị thu hồi.'), 401
    if len(request.get_data()) > 4096:
        return jsonify(error='Dữ liệu GPS quá lớn.'), 413
    try:
        accepted = state.accept_point(request.get_json(silent=True))
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        return jsonify(error=str(exc)), 400
    return jsonify(ok=True, accepted=accepted)


@bp.post('/api/mobile/stop')
@csrf.exempt
def stop():
    state = bearer_state()
    if state is None:
        return jsonify(error='Phiên định vị đã kết thúc.'), 401
    state.revoke()
    db.session.commit()
    return jsonify(ok=True)
