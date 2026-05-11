"""Database models."""
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import UserMixin

from extensions import db, login_manager


class User(db.Model, UserMixin):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    applications = db.relationship(
        "Application", backref="user", lazy=True, cascade="all, delete-orphan"
    )

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


@login_manager.user_loader
def load_user(user_id: str):
    return db.session.get(User, int(user_id))


class Application(db.Model):
    __tablename__ = "applications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)

    # Personal
    full_name = db.Column(db.String(120), nullable=False)
    father_name = db.Column(db.String(120), nullable=False)
    dob = db.Column(db.Date, nullable=False)
    gender = db.Column(db.String(20), nullable=False)
    category = db.Column(db.String(20), nullable=False)
    mobile = db.Column(db.String(15), nullable=False)
    email = db.Column(db.String(255), nullable=False)
    address = db.Column(db.Text, nullable=False)

    # Education / Post
    qualification = db.Column(db.String(120), nullable=False)
    post_applied = db.Column(db.String(120), nullable=False)

    # Files (relative paths inside static/uploads)
    photo_path = db.Column(db.String(255))
    signature_path = db.Column(db.String(255))
    document_path = db.Column(db.String(255))

    # Payment / status
    application_no = db.Column(db.String(40), unique=True, index=True)
    status = db.Column(db.String(20), default="Pending", nullable=False)
    razorpay_order_id = db.Column(db.String(80))
    razorpay_payment_id = db.Column(db.String(80))
    razorpay_signature = db.Column(db.String(255))
    fee_amount = db.Column(db.Integer, default=0)
    pay_reference = db.Column(db.String(40), index=True)  # generated per-order ref candidate must enter

    # Payment receipt verification
    receipt_path = db.Column(db.String(255))           # uploaded receipt file
    receipt_amount_detected = db.Column(db.Integer)    # amount OCR found on receipt
    # Long-term persistent storage of the uploaded receipt as a database BLOB.
    # The filesystem copy in static/uploads/ can be wiped on ephemeral hosts
    # (Render free tier, Heroku, container redeploys), so we additionally
    # persist the bytes here so admins can always retrieve the original file.
    receipt_blob = db.Column(db.LargeBinary)           # raw file bytes
    receipt_mime = db.Column(db.String(120))           # e.g. image/png, application/pdf
    receipt_filename = db.Column(db.String(255))       # original (sanitized) filename
    receipt_size = db.Column(db.Integer)               # bytes
    payment_verified = db.Column(db.Boolean, default=False, nullable=False)
    email_sent = db.Column(db.Boolean, default=False, nullable=False)

    # ---------- Manual admin approval (post payment-page visit) ----------
    # When the candidate clicks "Pay via Razorpay" and returns to the
    # checkout page, an approval-request email is sent to the site owner
    # (chaudharystar051@gmail.com). The owner clicks Approve/Reject in
    # that email, which flips `admin_approved`. Until it's True, the
    # "Submit Application" button stays locked on the checkout page.
    approval_requested = db.Column(db.Boolean, default=False, nullable=False)
    approval_requested_at = db.Column(db.DateTime)
    admin_approved = db.Column(db.Boolean, default=False, nullable=False)
    admin_approved_at = db.Column(db.DateTime)
    admin_rejected = db.Column(db.Boolean, default=False, nullable=False)
    approval_token = db.Column(db.String(64), unique=True, index=True)

    # Receipt-upload gating (5-minute window after clicking Razorpay link).
    # When the candidate clicks "Pay via Razorpay" we record `pay_clicked_at`.
    # They then MUST upload the Razorpay payment receipt within 5 minutes,
    # which sets `receipt_uploaded_at` and triggers the approval email
    # (with the receipt attached) to the site owner. If the timer expires
    # without an upload, the application is auto-rejected.
    pay_clicked_at = db.Column(db.DateTime)
    receipt_uploaded_at = db.Column(db.DateTime)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    paid_at = db.Column(db.DateTime)


class PushSubscription(db.Model):
    """Web Push subscription registered by the local admin device.

    Replaces the old email-based admin notification. Only the admin device
    that holds the matching ADMIN_DEVICE_TOKEN cookie is allowed to
    register a subscription / approve applications.
    """
    __tablename__ = "push_subscriptions"

    id = db.Column(db.Integer, primary_key=True)
    endpoint = db.Column(db.Text, nullable=False, unique=True)
    p256dh = db.Column(db.Text, nullable=False)
    auth = db.Column(db.Text, nullable=False)
    device_token = db.Column(db.String(64), index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
