import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    """Base configuration."""
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    ITEMS_PER_PAGE = 20
    ANDROID_APK_PATH = os.environ.get(
        'ANDROID_APK_PATH',
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app', 'downloads',
                     'ql-xe-tai-android-test.apk')
    )
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16MB max request body
    PHOI_ATTACHMENT_UPLOAD_FOLDER = os.environ.get(
        'PHOI_ATTACHMENT_UPLOAD_FOLDER',
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance', 'uploads')
    )
    PHOI_ATTACHMENT_MAX_DIMENSION = int(os.environ.get('PHOI_ATTACHMENT_MAX_DIMENSION', '2000'))
    PHOI_ATTACHMENT_JPEG_QUALITY = int(os.environ.get('PHOI_ATTACHMENT_JPEG_QUALITY', '82'))

    # CSRF Protection
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600  # 1 hour

    # Logging
    LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO')
    LOG_FILE = os.environ.get('LOG_FILE', 'logs/app.log')

    # Database
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'DATABASE_URL',
        'sqlite:///truck_management.db'
    )


class DevelopmentConfig(Config):
    """Development configuration."""
    DEBUG = True
    LOG_LEVEL = 'DEBUG'
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'DATABASE_URL',
        'sqlite:///truck_management.db'
    )
    # Allow seeding on first run in dev
    SEED_ON_STARTUP = True


class ProductionConfig(Config):
    """Production configuration."""
    DEBUG = False
    LOG_LEVEL = os.environ.get('LOG_LEVEL', 'WARNING')
    LOG_FILE = os.environ.get('LOG_FILE', '/tmp/app.log')  # Use /tmp for writable temp logs
    PREFERRED_URL_SCHEME = os.environ.get('PREFERRED_URL_SCHEME', 'https')
    # Keep secure cookies enabled by default. Set COOKIE_SECURE=false only for
    # temporary IP-based HTTP access before a domain and HTTPS are configured.
    SESSION_COOKIE_SECURE = os.environ.get('COOKIE_SECURE', 'true').lower() == 'true'
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE

    # Production database URL is supplied by the server environment.
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL')

    # Database connection pooling
    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_size': int(os.environ.get('DB_POOL_SIZE', '5')),
        'max_overflow': int(os.environ.get('DB_POOL_OVERFLOW', '10')),
        'pool_recycle': int(os.environ.get('DB_POOL_RECYCLE', '3600')),
        'pool_pre_ping': True,
    }

    SEED_ON_STARTUP = False


class TestingConfig(Config):
    """Testing configuration."""
    TESTING = True
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    WTF_CSRF_ENABLED = False


# Map for easy lookup
config_map = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': DevelopmentConfig,
}


def get_config():
    """Return the appropriate config class based on FLASK_ENV."""
    env = os.environ.get('FLASK_ENV', 'development').lower()
    config_class = config_map.get(env, config_map['default'])

    # SECRET_KEY must be set via env var in production
    if env == 'production' and os.environ.get('SECRET_KEY') is None:
        raise RuntimeError(
            'SECRET_KEY environment variable is required in production. '
            'Generate one with: python -c "import secrets; print(secrets.token_hex(32))"'
        )

    return config_class
