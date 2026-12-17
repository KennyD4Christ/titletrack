from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY")
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=[])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_filters",
    "tracker",
    "api",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# DATABASE_URL e.g. postgres://user:password@localhost:5432/titletrack
# Falls back to SQLite if DATABASE_URL is not set.
DATABASES = {"default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}

AUTH_USER_MODEL = "tracker.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Lagos"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    # Fail closed: a view must declare `required_action` (see api/permissions.py) or it is denied.
    "DEFAULT_PERMISSION_CLASSES": ["api.permissions.ActionPermission"],
    "DEFAULT_PAGINATION_CLASS": "api.pagination.StandardPagination",
    # Rate limits apply only to views that declare a throttle_scope. NUM_PROXIES=0 ignores X-Forwarded-For
    # (the connecting address is used). Behind a trusted reverse proxy set NUM_PROXIES to the number of
    # proxies in front of Django. Never leave it unset: DRF would then trust any client-supplied header.
    "NUM_PROXIES": env.int("NUM_PROXIES", default=0),
    "DEFAULT_THROTTLE_RATES": {
        "account_link": env("THROTTLE_ACCOUNT_LINK", default="20/hour"),        # per IP address
        "password_change": env("THROTTLE_PASSWORD_CHANGE", default="10/hour"),  # per signed-in user
        "site_plan_upload": env("THROTTLE_SITE_PLAN_UPLOAD", default="20/hour"),  # per signed-in user
    },
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.OrderingFilter",
    ],
}

# --- Account links and email (optional: the app works with no email provider) ---
# When False, a new setup/reset link is shown ONCE to the administrator who requested it.
EMAIL_DELIVERY_ENABLED = env.bool("EMAIL_DELIVERY_ENABLED", default=False)
# Public address of the React app. Links are built as SITE_URL + /set-password#token=... (never a hard-coded domain).
SITE_URL = env("SITE_URL", default="http://localhost:5173")
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=25)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=10)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="TitleTrack <no-reply@localhost>")

# --- Estate and plot inventory ---
# The most plots that can be REGISTERED in one estate (single or bulk). Sales and spreadsheet imports that create
# plots are not limited by it. It keeps the plot board's payload bounded.
INVENTORY_MAX_PLOTS_PER_ESTATE = env.int("INVENTORY_MAX_PLOTS_PER_ESTATE", default=3000)
INVENTORY_MAX_UNITS_PER_ESTATE = env.int("INVENTORY_MAX_UNITS_PER_ESTATE", default=3000)   # apartments, houses, shops, offices

# Gate for the multi-property (PropertyUnit) feature. Off by default. It can only be switched on when the database is
# PostgreSQL, because the integrity mechanisms (the identifier-registry triggers, and later the package-sale
# constraints) exist only there; tracker/checks.py makes Django refuse to start otherwise.
PROPERTY_UNITS_ENABLED = env.bool("PROPERTY_UNITS_ENABLED", default=False)


# --- Estate site plans ---
# Limits on the image uploaded as an estate's site plan. They are deliberately conservative while the free-tier
# Render (512 MB, one worker, 0.1 CPU) and Neon (storage) limits are measured; raise them through the environment.
# The images are kept in the database, so SITE_PLAN_MAX_TOTAL_BYTES is a HARD ceiling on all stored images together
# (enforced under a lock: see tracker/site_plan_services.py).
SITE_PLAN_MAX_UPLOAD_BYTES = env.int("SITE_PLAN_MAX_UPLOAD_BYTES", default=5 * 1024 * 1024)
SITE_PLAN_MAX_PIXELS = env.int("SITE_PLAN_MAX_PIXELS", default=12_000_000)
SITE_PLAN_MAX_DIMENSION = env.int("SITE_PLAN_MAX_DIMENSION", default=6000)
SITE_PLAN_MIN_DIMENSION = env.int("SITE_PLAN_MIN_DIMENSION", default=300)
# Versions (drafts and replaced plans included) one estate can hold. Nothing is ever deleted automatically.
SITE_PLAN_MAX_VERSIONS_PER_ESTATE = env.int("SITE_PLAN_MAX_VERSIONS_PER_ESTATE", default=10)
SITE_PLAN_MAX_TOTAL_BYTES = env.int("SITE_PLAN_MAX_TOTAL_BYTES", default=250 * 1024 * 1024)
# The outline of a plot on the plan: at most this many points, enclosing at least this share of the whole plan
# (0.000001 is one millionth: about 12 pixels on a 12-megapixel image, so a small plot of a large estate still fits).
SITE_PLAN_MAX_VERTICES = env.int("SITE_PLAN_MAX_VERTICES", default=64)
SITE_PLAN_MIN_REGION_AREA = env.float("SITE_PLAN_MIN_REGION_AREA", default=0.000001)
