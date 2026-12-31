import os
import logging
from logging.handlers import RotatingFileHandler

from flask import Flask, jsonify
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_wtf.csrf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix
from config import get_config

db = SQLAlchemy()
login_manager = LoginManager()
migrate = Migrate()
csrf = CSRFProtect()
limiter = Limiter(key_func=get_remote_address)


def create_app(config_name=None):
    """Flask app factory."""
    if config_name is None:
        config_name = os.environ.get('FLASK_ENV', 'development')

    app = Flask(__name__)
    app.config.from_object(get_config())
    app.config['ENV'] = config_name

    # --------------------------------------------------------------
    # Trust reverse-proxy headers (for example, Nginx on the VPS).
    # This makes request.is_secure True when the request arrives
    # via HTTPS behind the proxy, allowing Secure cookies to be sent.
    # --------------------------------------------------------------
    app.wsgi_app = ProxyFix(
        app.wsgi_app,
        x_for=1,      # trust first proxy for remote addr
        x_proto=1,    # trust X-Forwarded-Proto (HTTPS detection)
        x_host=1,     # trust X-Forwarded-Host
        x_prefix=1    # trust X-Forwarded-Prefix if any
    )

    db.init_app(app)
    login_manager.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    limiter.init_app(app)

    # Ensure CSRF cookie is sent only over HTTPS
    app.config.setdefault('WTF_CSRF_SSL_STRICT', True)
    # Also make the "remember me" cookie secure
    app.config.setdefault('REMEMBER_COOKIE_SECURE', True)

    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Vui lòng đăng nhập để tiếp tục.'
    login_manager.login_message_category = 'warning'

    # Configure logging
    _configure_logging(app)

    @app.before_request
    def reject_inactive_session():
        from flask import abort
        from flask_login import current_user, logout_user
        if current_user.get_id() is not None and not current_user.is_active:
            logout_user()
            abort(403)
        if current_user.is_authenticated and current_user.is_accountant():
            from app.access import manager_id
            if manager_id(current_user) is None:
                logout_user()
                abort(403, description='Tài khoản kế toán chưa có quản lý đang hoạt động.')

    # Register blueprints
    from app.routes.management import bp as management_bp
    from app.routes.backups import bp as backups_bp
    from app.routes.auth import bp as auth_bp
    from app.routes.trucks import bp as trucks_bp
    from app.routes.customers import bp as customers_bp
    from app.routes.phoi import bp as phoi_bp
    from app.routes.fuel import bp as fuel_bp
    from app.routes.drivers import bp as drivers_bp
    from app.routes.debts import bp as debts_bp
    from app.routes.activity_logs import bp as activity_logs_bp
    from app.routes.reports import bp as reports_bp
    from app.routes.planning import bp as planning_bp

    app.register_blueprint(management_bp)
    app.register_blueprint(backups_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(trucks_bp)
    app.register_blueprint(customers_bp)
    app.register_blueprint(phoi_bp)
    app.register_blueprint(fuel_bp)
    app.register_blueprint(drivers_bp)
    app.register_blueprint(debts_bp)
    app.register_blueprint(activity_logs_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(planning_bp)

    # Register CLI commands
    from app.cli import register_cli_commands
    register_cli_commands(app)

    # Health check endpoint (unauthenticated, for container orchestration)
    @app.route('/health')
    def health_check():
        try:
            db.session.execute(text('SELECT 1'))
            return jsonify({'status': 'ok', 'db': 'ok'}), 200
        except Exception:
            return jsonify({'status': 'error', 'db': 'unreachable'}), 503

    # Context processors
    @app.context_processor
    def inject_globals():
        from flask_login import current_user
        return dict(current_user=current_user)

    # Apply any pending migrations (tables created via Alembic, not db.create_all)
    with app.app_context():
        from app import models  # noqa: F401


    return app


def _configure_logging(app):
    """Setup rotating file handler + console handler."""
    log_level = getattr(logging, app.config.get('LOG_LEVEL', 'INFO').upper(), logging.INFO)

    # Ensure log directory exists
    log_file = app.config.get('LOG_FILE', 'logs/app.log')
    log_dir = os.path.dirname(log_file)
    if log_dir and not os.path.exists(log_dir):
        try:
            os.makedirs(log_dir, exist_ok=True)
        except OSError:
            # Cannot create log dir — fall back to console only
            log_file = None

    # Console handler always present
    console_handler = logging.StreamHandler()
    console_handler.setLevel(log_level)
    console_handler.setFormatter(logging.Formatter(
        '[%(asctime)s] %(levelname)s in %(module)s: %(message)s'
    ))
    app.logger.addHandler(console_handler)

    # File handler (if log dir writable)
    if log_file:
        try:
            file_handler = RotatingFileHandler(
                log_file, maxBytes=10 * 1024 * 1024, backupCount=5
            )
            file_handler.setLevel(log_level)
            file_handler.setFormatter(logging.Formatter(
                '%(asctime)s %(levelname)s [%(module)s]: %(message)s'
            ))
            app.logger.addHandler(file_handler)
        except OSError:
            pass  # File logging unavailable — continue with console only

    app.logger.setLevel(log_level)
    app.logger.info(f'App started (env={app.config.get("ENV", "unknown")})')

    # -------------------------------------------------------------
    # Activity logging hook — ghi log mọi POST/PUT/DELETE request
    # -------------------------------------------------------------
    @app.after_request
    def log_activity(response):
        from flask import request
        from flask_login import current_user
        from app.models import ActivityLog
        import json as json_module

        # Chỉ log request có phương thức thay đổi dữ liệu từ user đã xác thực
        if request.method not in ('POST', 'PUT', 'DELETE', 'PATCH'):
            return response
        if not current_user.is_authenticated:
            return response

        if response.status_code >= 400:
            db.session.rollback()

        try:
            # Suy ra action từ endpoint name
            endpoint = request.endpoint or ''
            action = 'UPDATE'
            if 'delete' in endpoint:
                action = 'DELETE'
            elif 'create' in endpoint or 'add' in endpoint:
                action = 'CREATE'
            elif 'login' in endpoint:
                action = 'LOGIN'
            elif 'logout' in endpoint:
                action = 'LOGOUT'

            # Xác định resource_type từ blueprint name
            resource_type = endpoint.split('.')[0] if '.' in endpoint else endpoint

            # Lấy form data, loại bỏ password fields
            form_data = {}
            for key in request.form:
                if 'password' not in key.lower():
                    form_data[key] = request.form[key]

            details = json_module.dumps(form_data, ensure_ascii=False) if form_data else None

            # Xác định resource_id ưu tiên: form trước, args sau
            resource_id = None
            if hasattr(request, 'view_args') and request.view_args:
                for val in request.view_args.values():
                    resource_id = str(val)
                    break

            # Attach a trustworthy scope, never derive ownership from posted IDs.
            from app.models import Phoi, FuelLog, Truck
            from app.access import manager_id
            scope_truck_id = None
            scope_manager_id = None
            identity = (request.view_args or {}).get('id')
            if response.status_code < 400:
                if resource_type == 'phoi' and identity:
                    record = db.session.get(Phoi, identity)
                    scope_truck_id = record.truck_id if record else None
                elif resource_type == 'fuel' and identity:
                    record = db.session.get(FuelLog, identity)
                    scope_truck_id = record.truck_id if record else None
                elif resource_type == 'trucks' and identity:
                    scope_truck_id = identity
                elif resource_type == 'debts':
                    # Collection may span vehicles; do not publish its submitted total.
                    scope_manager_id = manager_id() if current_user.is_manager_or_admin() else None
                elif resource_type in ('customers', 'drivers', 'auth'):
                    scope_manager_id = manager_id() if current_user.is_manager_or_admin() else None

            log_entry = ActivityLog(
                scope_truck_id=scope_truck_id,
                scope_manager_id=scope_manager_id,
                user_id=current_user.id,
                username=current_user.username,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                details=details,
                ip_address=request.remote_addr,
                user_agent=request.headers.get('User-Agent', '')[:200],
                method=request.method,
                endpoint=endpoint,
                status_code=response.status_code
            )
            db.session.add(log_entry)
            db.session.commit()
        except Exception:
            # Không để lỗi log ảnh hưởng đến response chính
            db.session.rollback()

        return response
