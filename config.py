"""Application configuration."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _normalize_db_url(url: str) -> str:
    if url and url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    if url and url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def _bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "h52PnLIoNSEYxukyVxJ2-ydDPWuOlgaSrYV_xCxTwep_rKBKaWvbrC3yAHk0jPi1AQh6ARXLmGRQrehIKH1enw")

    SQLALCHEMY_DATABASE_URI = _normalize_db_url(
        os.environ.get("DATABASE_URL")
        or f"sqlite:///{BASE_DIR / 'instance' / 'patna_metro.db'}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # Uploads (still used for candidate photo / signature / document)
    UPLOAD_FOLDER = str(BASE_DIR / "static" / "uploads")
    MAX_CONTENT_LENGTH = 12 * 1024 * 1024  # 12 MB total request size
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "pdf"}

    # Sessions / security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_HTTPONLY = True
    WTF_CSRF_TIME_LIMIT = 60 * 60 * 4  # 4 hours

    # Razorpay Payment Link (public link from rzp.io)
    RAZORPAY_PAYMENT_LINK = os.environ.get(
        "RAZORPAY_PAYMENT_LINK",
        "https://rzp.io/rzp/PatnaMetro",
    )

    # Fee in INR (rupees).
    APPLICATION_FEE = int(os.environ.get("APPLICATION_FEE", 250))

    # Default admin (used by CLI)
    ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "chaudharystar051@gmail.com")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "Pk8873@99b301")

    # ---------- Razorpay Webhook ----------
    # Set this to the same "Secret" you configure in your Razorpay
    # Dashboard → Settings → Webhooks. The webhook MUST be subscribed to
    # the events `payment_link.paid` and `payment.captured`.
    # The webhook URL to register in Razorpay is:
    #   https://YOUR-DOMAIN/razorpay/webhook
    RAZORPAY_WEBHOOK_SECRET = os.environ.get(
        "RAZORPAY_WEBHOOK_SECRET",
        "change-this-razorpay-webhook-secret",
    )

    # ---------- Email (Flask-Mail) ----------
    # Used for password-reset links and automatic application receipt emails.
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "smtp.gmail.com")
    MAIL_PORT = int(os.environ.get("MAIL_PORT", 587))
    MAIL_USE_TLS = _bool("MAIL_USE_TLS", True)
    MAIL_USE_SSL = _bool("MAIL_USE_SSL", False)
    MAIL_USERNAME = os.environ.get(
        "MAIL_USERNAME", "www.patnametro.com@gmail.com"
    )
    MAIL_PASSWORD = os.environ.get(
        "MAIL_PASSWORD", "qghe tihx cygr gybq"
    )
    MAIL_DEFAULT_SENDER = os.environ.get(
        "MAIL_DEFAULT_SENDER",
        "Patna Metro Recruitment <www.patnametro.com@gmail.com>",
    )
    MAIL_SUPPRESS_SEND = _bool("MAIL_SUPPRESS_SEND", False)

    # ---------- Manual approval gating ----------
    # The candidate's submission must be approved by the LOCAL admin device.
    # Approval is no longer sent by email — instead, the admin device
    # receives a free Web Push browser notification (pywebpush + VAPID)
    # and approves inside the admin dashboard, where the uploaded
    # Razorpay receipt is shown inline. Only the device that holds this
    # token cookie can approve.
    ADMIN_DEVICE_TOKEN = os.environ.get(
        "ADMIN_DEVICE_TOKEN",
        "oXmVdT17-C7OKOqYe8NjGqZcLwOUoKxcV1k5YAGS2TA",
    )

    # VAPID keys for Web Push (generate with `flask gen-vapid` once).
    VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "BP9q1bKm0RWgnC89Js6BcP1fpAE1ioEl3kSRrD90wcKKhK0WGIyOfWRPI86u6cn7SFRGoR-xhJsprjIId6xG9t8")
    VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "b1r5tWeyuUBEI_jK3ZI8yet_rGFy_yfvL7Bxpq1UQIY")
    VAPID_CLAIM_SUB = os.environ.get("VAPID_CLAIM_SUB", "mailto: <chaudharystar051@gmail.com>")


class ProductionConfig(Config):
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", True)
    REMEMBER_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", True)
