
"""
Django settings for GASLINK KISII.

Development configuration with Safaricom Daraja M-Pesa integration.
"""

import os
import logging
from pathlib import Path

from dotenv import load_dotenv
from django.core.exceptions import ImproperlyConfigured

import dj_database_url
# =========================================================
# BASE DIRECTORY AND ENVIRONMENT
# =========================================================

BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables from the project root .env file.
load_dotenv(BASE_DIR / '.env', override=True)


def env_bool(name, default=False):
    """Read a boolean environment variable."""
    return os.getenv(
        name,
        str(default)
    ).strip().lower() in ('true', '1', 'yes', 'on')


def env_list(name, default=''):
    """Read comma-separated environment values."""
    return [
        value.strip()
        for value in os.getenv(name, default).split(',')
        if value.strip()
    ]


# =========================================================
# SECURITY
# =========================================================

SECRET_KEY = os.getenv(
    'DJANGO_SECRET_KEY',
    'development-only-change-this-secret-key'
)

DEBUG = env_bool('DJANGO_DEBUG', True)

if not DEBUG and SECRET_KEY == 'development-only-change-this-secret-key':
    raise ImproperlyConfigured(
        'Set DJANGO_SECRET_KEY before running in production.'
    )


# Allowed hostnames (without https:// or paths).
ALLOWED_HOSTS = env_list(
    'DJANGO_ALLOWED_HOSTS',
    'localhost,127.0.0.1'
)


# =========================================================
# NGROK CONFIGURATION
# =========================================================

NGROK_DOMAIN = os.getenv(
    'NGROK_DOMAIN',
    ''
).strip()

if NGROK_DOMAIN:
    NGROK_DOMAIN = NGROK_DOMAIN.replace(
        'https://', ''
    ).rstrip('/')

    if '/' in NGROK_DOMAIN:
        raise ImproperlyConfigured(
            'NGROK_DOMAIN must contain only a hostname.'
        )

    if NGROK_DOMAIN not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(NGROK_DOMAIN)


# =========================================================
# CSRF TRUSTED ORIGINS
# =========================================================

CSRF_TRUSTED_ORIGINS = env_list(
    'CSRF_TRUSTED_ORIGINS'
)

if NGROK_DOMAIN:
    ngrok_origin = f'https://{NGROK_DOMAIN}'

    if ngrok_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(ngrok_origin)


# HTTPS reverse proxy support.
SECURE_PROXY_SSL_HEADER = (
    'HTTP_X_FORWARDED_PROTO',
    'https'
)


# =========================================================
# APPLICATIONS
# =========================================================

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    # GASLINK KISII applications
    'accounts',
    'deliveries',
    'orders',
    'payments',
    'products',
    'vendors',
    'ai_assistant',
]


# =========================================================
# MIDDLEWARE
# =========================================================

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]


# =========================================================
# URL CONFIGURATION
# =========================================================

ROOT_URLCONF = 'config.urls'


# =========================================================
# TEMPLATES
# =========================================================

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',

        'DIRS': [
            BASE_DIR / 'templates',
        ],

        'APP_DIRS': True,

        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]


WSGI_APPLICATION = 'config.wsgi.application'


# =========================================================
# DATABASE
# =========================================================

DATABASES = {
    'default': dj_database_url.config(
        default=os.getenv("DATABASE_URL"),
        conn_max_age=600
    )
}


# =========================================================
# PASSWORD VALIDATION
# =========================================================

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# =========================================================
# INTERNATIONALIZATION
# =========================================================

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'Africa/Nairobi'

USE_I18N = True

USE_TZ = True


# =========================================================
# STATIC AND MEDIA FILES
# =========================================================

# ==========================================
# STATIC FILES
# ==========================================

STATIC_URL = '/static/'

STATICFILES_DIRS = [
    BASE_DIR / 'static',
]

STATIC_ROOT = BASE_DIR / 'staticfiles'


# ==========================================
# MEDIA FILES
# ==========================================

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'


# =========================================================
# CUSTOM USER MODEL
# =========================================================

AUTH_USER_MODEL = 'accounts.User'

LOGIN_URL = 'accounts:login'

LOGIN_REDIRECT_URL = 'accounts:dashboard'

LOGOUT_REDIRECT_URL = 'accounts:login'


# =========================================================
# EMAIL CONFIGURATION
# =========================================================

EMAIL_BACKEND = (
    'django.core.mail.backends.console.EmailBackend'
)


# =========================================================
# DEFAULT PRIMARY KEY
# =========================================================

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# =========================================================
# GASLINK KISII - SAFARICOM DARAJA M-PESA
# =========================================================

# Supported environments:
# sandbox     -> Safaricom testing environment
# production  -> Live Safaricom payment environment

MPESA_ENVIRONMENT = os.getenv(
    'MPESA_ENVIRONMENT',
    'sandbox'
).strip().lower()

if MPESA_ENVIRONMENT not in ('sandbox', 'production'):
    raise ImproperlyConfigured(
        'MPESA_ENVIRONMENT must be either sandbox or production.'
    )


# ---------------------------------------------------------
# SAFARICOM API CREDENTIALS
# ---------------------------------------------------------

MPESA_CONSUMER_KEY = os.getenv(
    'MPESA_CONSUMER_KEY',
    ''
).strip()

MPESA_CONSUMER_SECRET = os.getenv(
    'MPESA_CONSUMER_SECRET',
    ''
).strip()


# ---------------------------------------------------------
# BUSINESS SHORTCODE AND PASSKEY
# ---------------------------------------------------------

MPESA_SHORTCODE = os.getenv(
    'MPESA_SHORTCODE',
    ''
).strip()

MPESA_PASSKEY = os.getenv(
    'MPESA_PASSKEY',
    ''
).strip()


# ---------------------------------------------------------
# STK PUSH TRANSACTION CONFIGURATION
# ---------------------------------------------------------

MPESA_TRANSACTION_TYPE = os.getenv(
    'MPESA_TRANSACTION_TYPE',
    'CustomerPayBillOnline'
).strip()

if MPESA_TRANSACTION_TYPE not in (
    'CustomerPayBillOnline',
    'CustomerBuyGoodsOnline'
):
    raise ImproperlyConfigured(
        'Invalid MPESA_TRANSACTION_TYPE.'
    )


# ---------------------------------------------------------
# CALLBACK CONFIGURATION
# ---------------------------------------------------------

MPESA_CALLBACK_URL = os.getenv(
    'MPESA_CALLBACK_URL',
    ''
).strip()

if not MPESA_CALLBACK_URL:
    raise ImproperlyConfigured(
        'MPESA_CALLBACK_URL is missing from your .env file.'
    )

if not MPESA_CALLBACK_URL.startswith('https://'):
    raise ImproperlyConfigured(
        'MPESA_CALLBACK_URL must use HTTPS.'
    )


# ---------------------------------------------------------
# PHONE NUMBER CONFIGURATION
# ---------------------------------------------------------

MPESA_COUNTRY_CODE = os.getenv(
    'MPESA_COUNTRY_CODE',
    '254'
).strip()

MPESA_PHONE_FORMAT = os.getenv(
    'MPESA_PHONE_FORMAT',
    'E164'
).strip().upper()

if MPESA_PHONE_FORMAT != 'E164':
    raise ImproperlyConfigured(
        'MPESA_PHONE_FORMAT must be E164.'
    )


# ---------------------------------------------------------
# HTTP REQUEST TIMEOUTS
# ---------------------------------------------------------

MPESA_CONNECT_TIMEOUT = int(
    os.getenv('MPESA_CONNECT_TIMEOUT', '10')
)

MPESA_READ_TIMEOUT = int(
    os.getenv('MPESA_READ_TIMEOUT', '30')
)

# Compatibility with existing payment views.
MPESA_REQUEST_TIMEOUT = MPESA_READ_TIMEOUT

if MPESA_CONNECT_TIMEOUT <= 0 or MPESA_READ_TIMEOUT <= 0:
    raise ImproperlyConfigured(
        'M-Pesa timeout values must be positive integers.'
    )


# ---------------------------------------------------------
# M-PESA DEBUGGING
# ---------------------------------------------------------

MPESA_DEBUG = env_bool(
    'MPESA_DEBUG',
    False
)


# ---------------------------------------------------------
# BASIC CREDENTIAL VALIDATION
# ---------------------------------------------------------

if not all([
    MPESA_CONSUMER_KEY,
    MPESA_CONSUMER_SECRET,
    MPESA_SHORTCODE,
    MPESA_PASSKEY,
]):
    raise ImproperlyConfigured(
        'M-Pesa credentials are incomplete. '
        'Check your project .env file.'
    )


# =========================================================
# LOGGING
# =========================================================

logging.getLogger(__name__).info(
    'GASLINK KISII M-Pesa environment: %s',
    MPESA_ENVIRONMENT
)


AI_ASSISTANT_ENABLED = env_bool('AI_ASSISTANT_ENABLED', True)

GEMINI_API_KEY = os.getenv('GEMINI_API_KEY', '').strip()

GEMINI_MODEL = os.getenv(
    'GEMINI_MODEL',
    'gemini-3.8-flash'
).strip()

GEMINI_TIMEOUT_SECONDS = int(
    os.getenv('GEMINI_TIMEOUT_SECONDS', '30')
)