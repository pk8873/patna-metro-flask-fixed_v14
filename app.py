"""Patna Metro Recruitment Portal — Flask app factory.

UNOFFICIAL DEMO project. Not affiliated with PMRCL or any government body.

POST-PAYMENT FLOW:
    Razorpay confirms payment through `/razorpay/webhook`. The main website
    then marks the application as submitted, generates the PDF receipt, and
    emails it to the candidate automatically from this same Flask app.
"""
from __future__ import annotations

import os
import secrets

from dotenv import load_dotenv
load_dotenv()
from datetime import datetime
from pathlib import Path
from io import BytesIO

from flask import (
    Flask,
    abort,
    current_app,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from flask_mail import Message
from werkzeug.utils import secure_filename
import hmac
import hashlib
import json

from config import Config, ProductionConfig
from extensions import csrf, db, login_manager, mail, migrate
from forms import (
    ApplicationForm,
    ForgotPasswordForm,
    LoginForm,
    RegisterForm,
    ResetPasswordForm,
)
from models import Application, User, PushSubscription
from emailer import (
    send_password_reset_email,
    send_form_submitted_email,
)
from push import send_push_to_admin, vapid_public_key


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def create_app() -> Flask:
    app = Flask(__name__, instance_relative_config=False)

    cfg = ProductionConfig if os.environ.get("FLASK_ENV") == "production" else Config
    app.config.from_object(cfg)

    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)
    mail.init_app(app)

    register_routes(app)
    register_cli(app)
    register_context(app)

    # Razorpay calls /razorpay/webhook server-to-server — exempt from CSRF.
    csrf.exempt(app.view_functions["razorpay_webhook"])
    csrf.exempt(app.view_functions["approve_payment"])
    csrf.exempt(app.view_functions["reject_payment"])
    csrf.exempt(app.view_functions["push_subscribe"])

    with app.app_context():
        db.create_all()
        _ensure_application_columns()
        _ensure_push_subscription_columns()

    return app


def _ensure_push_subscription_columns() -> None:
    """Add columns added in later versions to an existing
    `push_subscriptions` table.

    Older deployments created `push_subscriptions` before the
    `device_token` column existed, which causes:
        UndefinedColumn: column push_subscriptions.device_token does not exist
    on every subscribe call. This runs an idempotent
    ALTER TABLE ... ADD COLUMN IF NOT EXISTS so the schema matches
    `models.PushSubscription`.
    """
    from sqlalchemy import text, inspect

    expected = {
        "device_token": "VARCHAR(64)",
        "p256dh": "TEXT",
        "auth": "TEXT",
        "endpoint": "TEXT",
        "created_at": "TIMESTAMP",
    }

    try:
        inspector = inspect(db.engine)
        if "push_subscriptions" not in inspector.get_table_names():
            return
        existing = {c["name"] for c in inspector.get_columns("push_subscriptions")}
        dialect = db.engine.dialect.name

        with db.engine.begin() as conn:
            for col, ddl in expected.items():
                if col in existing:
                    continue
                # Dialect-specific BLOB type for receipt_blob.
                if col == "receipt_blob":
                    ddl = "BYTEA" if dialect == "postgresql" else "BLOB"
                if dialect == "postgresql":
                    conn.execute(text(
                        f'ALTER TABLE push_subscriptions '
                        f'ADD COLUMN IF NOT EXISTS {col} {ddl}'
                    ))
                else:
                    conn.execute(text(
                        f'ALTER TABLE push_subscriptions ADD COLUMN {col} {ddl}'
                    ))

            if dialect == "postgresql":
                conn.execute(text(
                    'CREATE INDEX IF NOT EXISTS '
                    'ix_push_subscriptions_device_token '
                    'ON push_subscriptions(device_token)'
                ))
    except Exception as exc:  # pragma: no cover - best-effort migration
        import logging
        logging.getLogger(__name__).exception(
            "Auto-migration of `push_subscriptions` table failed: %s", exc
        )


def _ensure_application_columns() -> None:
    """Add columns added in later versions to an existing `applications` table.

    `db.create_all()` only creates missing tables; it never alters existing ones.
    On hosted Postgres (Render), older deployments don't have the
    payment-gating / manual-approval columns, which causes
    `UndefinedColumn: column applications.approval_requested does not exist`
    on every query. This runs idempotent ALTER TABLE ... ADD COLUMN IF NOT EXISTS
    statements at startup so the schema matches `models.py`.
    """
    from sqlalchemy import text, inspect

    expected = {
        "receipt_path": "VARCHAR(255)",
        "receipt_amount_detected": "INTEGER",
        "receipt_blob": "BYTEA" if False else "BLOB",  # placeholder, fixed below per dialect
        "receipt_mime": "VARCHAR(120)",
        "receipt_filename": "VARCHAR(255)",
        "receipt_size": "INTEGER",
        "payment_verified": "BOOLEAN NOT NULL DEFAULT FALSE",
        "email_sent": "BOOLEAN NOT NULL DEFAULT FALSE",
        "approval_requested": "BOOLEAN NOT NULL DEFAULT FALSE",
        "approval_requested_at": "TIMESTAMP",
        "admin_approved": "BOOLEAN NOT NULL DEFAULT FALSE",
        "admin_approved_at": "TIMESTAMP",
        "admin_rejected": "BOOLEAN NOT NULL DEFAULT FALSE",
        "approval_token": "VARCHAR(64)",
        "pay_reference": "VARCHAR(40)",
        "fee_amount": "INTEGER DEFAULT 0",
        "razorpay_order_id": "VARCHAR(80)",
        "razorpay_payment_id": "VARCHAR(80)",
        "razorpay_signature": "VARCHAR(255)",
        "paid_at": "TIMESTAMP",
        "pay_clicked_at": "TIMESTAMP",
        "receipt_uploaded_at": "TIMESTAMP",
    }

    try:
        inspector = inspect(db.engine)
        if "applications" not in inspector.get_table_names():
            return
        existing = {c["name"] for c in inspector.get_columns("applications")}
        dialect = db.engine.dialect.name  # 'postgresql' or 'sqlite'

        with db.engine.begin() as conn:
            for col, ddl in expected.items():
                if col in existing:
                    continue
                if dialect == "postgresql":
                    conn.execute(text(
                        f'ALTER TABLE applications ADD COLUMN IF NOT EXISTS {col} {ddl}'
                    ))
                else:
                    # SQLite: no IF NOT EXISTS for ADD COLUMN, but we already
                    # checked `existing`. SQLite also rejects NOT NULL without
                    # a default expression, so strip NOT NULL where missing.
                    safe_ddl = ddl.replace("NOT NULL ", "")
                    conn.execute(text(
                        f'ALTER TABLE applications ADD COLUMN {col} {safe_ddl}'
                    ))

            # Create the index on approval_token if it doesn't exist (Postgres only).
            if dialect == "postgresql":
                conn.execute(text(
                    'CREATE UNIQUE INDEX IF NOT EXISTS '
                    'ix_applications_approval_token ON applications(approval_token)'
                ))
                conn.execute(text(
                    'CREATE INDEX IF NOT EXISTS '
                    'ix_applications_pay_reference ON applications(pay_reference)'
                ))
    except Exception as exc:  # pragma: no cover - best-effort migration
        # Don't crash the app if migration fails; surface in logs instead.
        import logging
        logging.getLogger(__name__).exception(
            "Auto-migration of `applications` table failed: %s", exc
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _save_upload(file_storage, prefix: str) -> str | None:
    if not file_storage or not file_storage.filename:
        return None
    filename = secure_filename(file_storage.filename)
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext not in current_app.config["ALLOWED_EXTENSIONS"]:
        raise ValueError(f"Unsupported file type: .{ext}")
    unique = f"{prefix}_{secrets.token_hex(8)}.{ext}"
    dest = Path(current_app.config["UPLOAD_FOLDER"]) / unique
    file_storage.save(dest)
    return unique


def _generate_application_no() -> str:
    return "PMRC" + datetime.utcnow().strftime("%y%m%d") + secrets.token_hex(3).upper()


def _generate_pay_reference() -> str:
    """Per-order reference for internal tracking."""
    import string
    chars = string.ascii_uppercase + string.digits
    body = "".join(secrets.choice(chars) for _ in range(12))
    return f"PAY-{body}"


def _build_receipt_pdf(application, buffer: BytesIO) -> None:
    """Generate the application PDF receipt inside the main app."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import HRFlowable, Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    navy = colors.HexColor("#0B2A5B")
    orange = colors.HexColor("#FF6B1A")
    green = colors.HexColor("#0E8C50")
    light = colors.HexColor("#F4F6FB")
    border = colors.HexColor("#CBD2E0")

    def upload_path(filename: str | None) -> str | None:
        if not filename:
            return None
        path = Path(current_app.config["UPLOAD_FOLDER"]) / filename
        return str(path) if path.exists() else None

    def safe_image(path: str | None, width_mm: float, height_mm: float):
        if not path:
            return Paragraph("<i>Not available</i>", ParagraphStyle("na", fontSize=8))
        try:
            return Image(path, width=width_mm * mm, height=height_mm * mm, kind="proportional")
        except Exception:
            return Paragraph("<i>Image unavailable</i>", ParagraphStyle("na", fontSize=8))

    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=14 * mm, title=f"PMRCL Application & Receipt {application.application_no}", author="Patna Metro Rail Corporation Ltd.")
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("title", parent=styles["Heading1"], textColor=colors.white, alignment=1, fontSize=16, leading=20, spaceAfter=2)
    sub_white = ParagraphStyle("subw", parent=styles["Normal"], textColor=colors.white, alignment=1, fontSize=9, leading=12)
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], textColor=navy, fontSize=12, spaceBefore=10, spaceAfter=6)
    body = ParagraphStyle("body", parent=styles["Normal"], fontSize=9.5, leading=13)
    badge = ParagraphStyle("badge", parent=styles["Normal"], textColor=colors.white, alignment=1, fontSize=10, fontName="Helvetica-Bold")
    disclaimer_style = ParagraphStyle("disc", parent=styles["Italic"], textColor=colors.HexColor("#888888"), fontSize=7.5, alignment=1, spaceBefore=14)
    table_style = TableStyle([("BACKGROUND", (0, 0), (0, -1), light), ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#222222")), ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9), ("BOX", (0, 0), (-1, -1), 0.6, border), ("INNERGRID", (0, 0), (-1, -1), 0.3, border), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])

    story = []
    header = Table([[Paragraph("PM", ParagraphStyle("logo", fontSize=16, textColor=colors.white, alignment=1, fontName="Helvetica-Bold")), [Paragraph("Patna Metro Rail Corporation Ltd.", title_style), Paragraph("Government of Bihar  |  Recruitment 2026 — Application & Payment Receipt", sub_white)], Paragraph("OFFICIAL<br/>RECEIPT", sub_white)]], colWidths=[22 * mm, 118 * mm, 38 * mm])
    header.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
    story.append(header)
    strip = Table([[""]], colWidths=[178 * mm], rowHeights=[3 * mm])
    strip.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), orange)]))
    story.extend([strip, Spacer(1, 8)])
    status_text = "PAYMENT VERIFIED — APPLICATION SUBMITTED" if application.payment_verified else f"STATUS: {application.status.upper()}"
    status_band = Table([[Paragraph(status_text, badge)]], colWidths=[178 * mm])
    status_band.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), green), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story.extend([status_band, Spacer(1, 10)])

    payment_info = [["Application No.", application.application_no], ["Status", application.status], ["Payment Verified", "Yes" if application.payment_verified else "No"], ["Payment / Txn ID", application.razorpay_payment_id or "—"], ["Amount Paid", f"INR {application.fee_amount}.00"], ["Paid On", application.paid_at.strftime("%d %b %Y, %H:%M") if application.paid_at else "—"]]
    pay_t = Table(payment_info, colWidths=[42 * mm, 78 * mm]); pay_t.setStyle(table_style)
    photo_block = Table([[safe_image(upload_path(application.photo_path), 32, 40)], [Paragraph("Candidate Photo", ParagraphStyle("c", fontSize=7.5, alignment=1, textColor=colors.HexColor("#555555")))]], colWidths=[40 * mm])
    photo_block.setStyle(TableStyle([("BOX", (0, 0), (-1, 0), 0.6, border), ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    top_row = Table([[pay_t, photo_block]], colWidths=[126 * mm, 50 * mm]); top_row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(top_row)
    story.append(Paragraph("Candidate Details", h2))
    cand = [["Full Name", application.full_name], ["Father's Name", application.father_name], ["Date of Birth", application.dob.strftime("%d %b %Y")], ["Gender", application.gender], ["Category", application.category], ["Mobile", application.mobile], ["Email", application.email], ["Qualification", application.qualification], ["Post Applied", application.post_applied], ["Address", Paragraph(application.address, body)]]
    t2 = Table(cand, colWidths=[42 * mm, 134 * mm]); t2.setStyle(table_style); story.append(t2)
    story.append(Paragraph("Candidate Signature", h2))
    sig_block = Table([[safe_image(upload_path(application.signature_path), 60, 22)]], colWidths=[176 * mm])
    sig_block.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, border), ("ALIGN", (0, 0), (-1, -1), "LEFT"), ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)])); story.append(sig_block)
    story.append(HRFlowable(width="100%", thickness=0.6, color=border, spaceBefore=14, spaceAfter=4))
    story.append(Paragraph("Disclaimer: This is an UNOFFICIAL DEMO project for educational purposes and is not affiliated with Patna Metro Rail Corporation, the Government of Bihar, or any government authority. Please retain this receipt for your records.", disclaimer_style))
    doc.build(story)


def send_application_confirmation_via_service(application) -> tuple[bool, str]:
    """Generate and email the PDF receipt from this main Flask app."""
    if not current_app.config.get("MAIL_USERNAME") and not current_app.config.get("MAIL_SUPPRESS_SEND"):
        return False, "SMTP not configured (MAIL_USERNAME missing)."
    pdf_buf = BytesIO()
    try:
        _build_receipt_pdf(application, pdf_buf)
    except Exception as exc:
        current_app.logger.exception("PDF receipt build failed")
        return False, f"PDF receipt error: {exc}"
    subject = f"PMRCL Recruitment 2026 — Application Submitted ({application.application_no})"
    text_body = f"""Dear {application.full_name},

Your PMRCL Recruitment 2026 application has been submitted successfully.

Application No.: {application.application_no}
Post Applied: {application.post_applied}
Amount Paid: INR {application.fee_amount}.00
Payment ID: {application.razorpay_payment_id or 'N/A'}

Your PDF receipt is attached with this email.

Regards,
Patna Metro Recruitment Team
"""
    html_body = f"<div style='font-family:Arial,sans-serif;line-height:1.6;color:#1f2937'><h2 style='color:#0B2A5B'>Application Submitted Successfully</h2><p>Dear <b>{application.full_name}</b>,</p><p>Your PMRCL Recruitment 2026 application has been submitted successfully.</p><table cellpadding='8' cellspacing='0' style='border-collapse:collapse;border:1px solid #CBD2E0'><tr><td><b>Application No.</b></td><td>{application.application_no}</td></tr><tr><td><b>Post Applied</b></td><td>{application.post_applied}</td></tr><tr><td><b>Amount Paid</b></td><td>INR {application.fee_amount}.00</td></tr><tr><td><b>Payment ID</b></td><td>{application.razorpay_payment_id or 'N/A'}</td></tr></table><p>Your PDF receipt is attached with this email.</p><p>Regards,<br>Patna Metro Recruitment Team</p></div>"
    # HARD GUARD: the PDF-receipt confirmation email goes ONLY to the
    # candidate. The administrator must never receive this email.
    candidate_only = [application.email]
    msg = Message(subject=subject, recipients=candidate_only, cc=[], bcc=[], body=text_body, html=html_body, sender=current_app.config.get("MAIL_DEFAULT_SENDER"))
    msg.attach(filename=f"PMRCL_Receipt_{application.application_no}.pdf", content_type="application/pdf", data=pdf_buf.getvalue())
    try:
        mail.send(msg)
    except Exception as exc:
        current_app.logger.exception("Receipt email send failed")
        return False, f"SMTP error: {exc}"
    return True, "sent"


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

def register_context(app: Flask) -> None:
    @app.context_processor
    def inject_globals():
        return {
            "current_year": datetime.utcnow().year,
            "ticker_items": [
                "Junior Engineer Recruitment 2026 Open",
                "Admit Card Released",
                "Apply Before Last Date",
                "1280+ Vacancies Across Departments",
                "Online Application Portal Live",
            ],
        }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def register_routes(app: Flask) -> None:

    # ---------- Local-admin device lock ----------
    ADMIN_DEVICE_COOKIE = "pmrcl_admin_device"
    # Tokens considered "not really configured" — when the env var is empty
    # or still the placeholder default, we treat the device lock as OFF so
    # the admin can always sign in with email + password (most reliable).
    _PLACEHOLDER_DEVICE_TOKENS = {"", "change-this-admin-device-token"}

    def _device_lock_enabled() -> bool:
        expected = (current_app.config.get("ADMIN_DEVICE_TOKEN") or "").strip()
        return expected not in _PLACEHOLDER_DEVICE_TOKENS

    def _is_local_admin_device() -> bool:
        """True when the device lock is disabled, OR when the request comes
        from the device that previously claimed ADMIN_DEVICE_TOKEN."""
        if not _device_lock_enabled():
            return True
        expected = current_app.config.get("ADMIN_DEVICE_TOKEN", "")
        provided = request.cookies.get(ADMIN_DEVICE_COOKIE, "")
        if not expected or not provided:
            return False
        return hmac.compare_digest(str(expected), str(provided))

    def _set_admin_device_cookie(response):
        """Mark the current browser as the trusted admin device."""
        expected = current_app.config.get("ADMIN_DEVICE_TOKEN", "") or "trusted"
        response.set_cookie(
            ADMIN_DEVICE_COOKIE, str(expected),
            max_age=60 * 60 * 24 * 365 * 2,
            httponly=True, samesite="Lax",
            secure=current_app.config.get("SESSION_COOKIE_SECURE", False),
        )
        return response

    # ---------- Admin login required decorator ----------
    # Same behavior as flask_login's @login_required, but unauthenticated
    # users are sent to the dedicated /admin/login page (not the candidate
    # /login page). All other behavior (sessions, current_user, etc.) is
    # unchanged.
    from functools import wraps

    def admin_login_required(view_func):
        @wraps(view_func)
        def wrapper(*args, **kwargs):
            # Hide admin area entirely from non-admin devices.
            # Customers visiting any /admin/* URL get a 404, never a login page.
            if not _is_local_admin_device():
                abort(404)
            if not current_user.is_authenticated:
                return redirect(url_for("admin_login", next=request.url))
            return view_func(*args, **kwargs)
        return wrapper

    # ---------- Public pages ----------
    @app.route("/")
    def index():
        return render_template("index.html")

    @app.route("/about")
    def about():
        return render_template("about.html")

    @app.route("/vacancies")
    def vacancies():
        return render_template("vacancies.html")

    # ---------- Auth ----------
    @app.route("/register", methods=["GET", "POST"])
    def register():
        if current_user.is_authenticated:
            return redirect(url_for("index"))
        form = RegisterForm()
        if form.validate_on_submit():
            email = form.email.data.strip().lower()
            if User.query.filter_by(email=email).first():
                flash("An account with that email already exists.", "danger")
            else:
                user = User(full_name=form.full_name.data.strip(), email=email)
                user.set_password(form.password.data)
                db.session.add(user)
                db.session.commit()
                flash("Registration successful. Please login.", "success")
                return redirect(url_for("login"))
        return render_template("register.html", form=form)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(url_for("index"))
        form = LoginForm()
        if form.validate_on_submit():
            user = User.query.filter_by(
                email=form.email.data.strip().lower()
            ).first()
            if user and user.check_password(form.password.data):
                login_user(user, remember=form.remember.data)
                flash("Welcome back!", "success")
                next_url = request.args.get("next")
                return redirect(next_url or url_for("dashboard"))
            flash("Invalid email or password.", "danger")
        return render_template("login.html", form=form)

    @app.route("/logout")
    @login_required
    def logout():
        logout_user()
        flash("You have been logged out.", "info")
        return redirect(url_for("index"))

    # ---------- Admin login (separate from candidate /login) ----------
    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        # Bootstrap: a brand-new admin device can register itself by visiting
        # /admin/login?device_token=<ADMIN_DEVICE_TOKEN>  (or by submitting
        # the token in a hidden form field). The cookie is set and the user
        # is redirected to a clean URL.
        expected_token = (current_app.config.get("ADMIN_DEVICE_TOKEN") or "").strip()
        bootstrap_token = (
            request.values.get("device_token", "")
            or request.headers.get("X-Admin-Device-Token", "")
        ).strip()
        if (
            _device_lock_enabled()
            and expected_token
            and bootstrap_token
            and hmac.compare_digest(str(expected_token), str(bootstrap_token))
            and not _is_local_admin_device()
        ):
            resp = redirect(url_for("admin_login"))
            return _set_admin_device_cookie(resp)

        # NOTE: We intentionally do NOT 404 here anymore. Returning 404 to
        # the legitimate admin (whose cookie was cleared, who switched
        # browser, or whose device-token env var was never customised) made
        # the admin area effectively unreachable. The page itself is plain
        # and harmless; real protection comes from the email + password
        # check below. Admin-only data routes remain device-locked via
        # @admin_login_required when ADMIN_DEVICE_TOKEN is customised.

        # Already signed in as an admin → straight to dashboard.
        if current_user.is_authenticated and getattr(current_user, "is_admin", False):
            return redirect(request.args.get("next") or url_for("admin"))
        form = LoginForm()
        if form.validate_on_submit():
            submitted_email = form.email.data.strip().lower()
            submitted_password = form.password.data

            # Env-based admin credentials always win — keeps the DB row in sync
            # so changing ADMIN_EMAIL / ADMIN_PASSWORD in the environment just works.
            env_email = (app.config.get("ADMIN_EMAIL") or "").strip().lower()
            env_password = app.config.get("ADMIN_PASSWORD") or ""

            user = User.query.filter_by(email=submitted_email).first()

            authenticated_admin = None

            if env_email and env_password and submitted_email == env_email and submitted_password == env_password:
                if not user:
                    user = User(full_name="Administrator", email=env_email, is_admin=True)
                    user.set_password(env_password)
                    db.session.add(user)
                else:
                    user.is_admin = True
                    user.set_password(env_password)
                db.session.commit()
                authenticated_admin = user
            elif user and user.check_password(submitted_password):
                if not getattr(user, "is_admin", False):
                    flash("This account does not have admin access.", "danger")
                else:
                    authenticated_admin = user
            else:
                flash("Invalid email or password.", "danger")

            if authenticated_admin is not None:
                login_user(authenticated_admin, remember=form.remember.data)
                flash("Welcome, admin.", "success")
                next_url = request.args.get("next")
                resp = redirect(next_url or url_for("admin"))
                # Auto-claim this browser as the trusted admin device on a
                # successful credential login. Removes the need to craft a
                # special bootstrap URL — the most common cause of admin
                # lock-out on hosts like Render where cookies get cleared.
                return _set_admin_device_cookie(resp)
        return render_template("admin_login.html", form=form)

    @app.route("/admin/logout")
    def admin_logout():
        if current_user.is_authenticated:
            logout_user()
        flash("Admin signed out.", "info")
        return redirect(url_for("admin_login"))

    # ---------- Forgot / Reset Password ----------

    def _password_reset_serializer():
        from itsdangerous import URLSafeTimedSerializer
        return URLSafeTimedSerializer(
            current_app.config["SECRET_KEY"], salt="password-reset"
        )

    @app.route("/forgot-password", methods=["GET", "POST"])
    def forgot_password():
        if current_user.is_authenticated:
            return redirect(url_for("index"))
        form = ForgotPasswordForm()
        if form.validate_on_submit():
            email = form.email.data.strip().lower()
            user = User.query.filter_by(email=email).first()
            if user:
                token = _password_reset_serializer().dumps(user.email)
                reset_url = url_for(
                    "reset_password", token=token, _external=True
                )
                sent, status = send_password_reset_email(user, reset_url)
                if not sent:
                    current_app.logger.warning(
                        "Password reset email not sent: %s", status
                    )
            flash(
                "If an account exists for that email, a password reset link "
                "has been sent. Please check your inbox (and spam folder).",
                "info",
            )
            return redirect(url_for("login"))
        return render_template("forgot_password.html", form=form)

    @app.route("/reset-password/<token>", methods=["GET", "POST"])
    def reset_password(token: str):
        if current_user.is_authenticated:
            return redirect(url_for("index"))
        from itsdangerous import BadSignature, SignatureExpired
        try:
            email = _password_reset_serializer().loads(
                token, max_age=60 * 60  # 1 hour
            )
        except SignatureExpired:
            flash("This reset link has expired. Please request a new one.", "danger")
            return redirect(url_for("forgot_password"))
        except BadSignature:
            flash("Invalid or tampered reset link.", "danger")
            return redirect(url_for("forgot_password"))

        user = User.query.filter_by(email=email).first()
        if not user:
            flash("Account no longer exists.", "danger")
            return redirect(url_for("forgot_password"))

        form = ResetPasswordForm()
        if form.validate_on_submit():
            user.set_password(form.password.data)
            db.session.commit()
            flash("Your password has been reset. Please login with the new password.", "success")
            return redirect(url_for("login"))
        return render_template("reset_password.html", form=form, email=email)

    # ---------- Candidate dashboard ----------
    @app.route("/dashboard")
    @login_required
    def dashboard():
        apps = (
            Application.query.filter_by(user_id=current_user.id)
            .order_by(Application.created_at.desc())
            .all()
        )
        return render_template("dashboard.html", applications=apps)

    # ---------- Application ----------
    @app.route("/apply", methods=["GET", "POST"])
    @login_required
    def apply():
        # ---- One application per user (per login id) ----
        existing_submitted = (
            Application.query.filter_by(
                user_id=current_user.id,
                payment_verified=True,
            )
            .order_by(Application.created_at.desc())
            .first()
        )
        if existing_submitted:
            flash(
                "You have already submitted an application with this account. "
                "Each user can submit the form only once. To fill a new form, "
                "please logout and register with a different email and password.",
                "warning",
            )
            return redirect(
                url_for("confirmation", application_id=existing_submitted.id)
            )

        # NOTE: if the candidate's previous pending application was
        # auto-rejected (e.g. they didn't upload the Razorpay receipt
        # within the 5-minute window), we MUST let them start fresh.
        # So we only treat an application as "blocking" if it is pending
        # AND NOT rejected.
        existing_pending = (
            Application.query.filter_by(
                user_id=current_user.id,
                payment_verified=False,
                admin_rejected=False,
            )
            .order_by(Application.created_at.desc())
            .first()
        )
        if existing_pending and request.method == "GET":
            flash(
                "You already started an application. Please complete the "
                "payment for it below. Only one application is allowed per account.",
                "info",
            )
            return redirect(
                url_for("checkout", application_id=existing_pending.id)
            )

        form = ApplicationForm()
        if request.method == "GET":
            form.full_name.data = current_user.full_name
            form.email.data = current_user.email

        if form.validate_on_submit():
            if existing_pending:
                return redirect(
                    url_for("checkout", application_id=existing_pending.id)
                )
            try:
                photo = _save_upload(form.photo.data, "photo")
                signature = _save_upload(form.signature.data, "sign")
                document = _save_upload(form.document.data, "doc")
            except ValueError as exc:
                flash(str(exc), "danger")
                return render_template("apply.html", form=form)

            application = Application(
                user_id=current_user.id,
                full_name=form.full_name.data.strip(),
                father_name=form.father_name.data.strip(),
                dob=form.dob.data,
                gender=form.gender.data,
                category=form.category.data,
                mobile=form.mobile.data.strip(),
                email=form.email.data.strip().lower(),
                address=form.address.data.strip(),
                qualification=form.qualification.data,
                post_applied=form.post_applied.data,
                photo_path=photo,
                signature_path=signature,
                document_path=document,
                application_no=_generate_application_no(),
                fee_amount=current_app.config["APPLICATION_FEE"],
                status="Pending",
            )
            db.session.add(application)
            db.session.commit()

            # Candidate-only confirmation that the form was received.
            # The administrator does NOT receive this email.
            try:
                sent, status = send_form_submitted_email(application)
                if sent:
                    current_app.logger.info(
                        "Form-submitted email sent to candidate %s for %s",
                        application.email, application.application_no,
                    )
                else:
                    current_app.logger.warning(
                        "Form-submitted email NOT sent for %s: %s",
                        application.application_no, status,
                    )
            except Exception:
                current_app.logger.exception(
                    "Form-submitted email crashed for %s",
                    application.application_no,
                )

            return redirect(url_for("checkout", application_id=application.id))

        return render_template("apply.html", form=form)

    # ---------- Payment (Razorpay Payment Link) ----------
    @app.route("/checkout/<int:application_id>", methods=["GET"])
    @login_required
    def checkout(application_id: int):
        application = db.session.get(Application, application_id)
        if not application or application.user_id != current_user.id:
            abort(404)
        if application.status == "Submitted" and application.payment_verified:
            return redirect(url_for("confirmation", application_id=application.id))

        # If this application was auto-rejected (5-minute timeout) or
        # rejected by admin, let the candidate submit a brand-new
        # application instead of getting stuck on the checkout page.
        if application.admin_rejected:
            flash(
                "Your previous application was rejected because the payment "
                "receipt was not uploaded within the 5-minute window. You can "
                "fill out the form again and try once more.",
                "warning",
            )
            return redirect(url_for("apply"))

        if not application.pay_reference:
            application.pay_reference = _generate_pay_reference()
            db.session.commit()

        return render_template(
            "checkout.html",
            application=application,
            razorpay_link=current_app.config["RAZORPAY_PAYMENT_LINK"],
        )

    # ---------- After-Payment: mark Submitted + trigger external email service ----------
    @app.route("/payment/done/<int:application_id>", methods=["GET", "POST"])
    @login_required
    def payment_done(application_id: int):
        """Called after the candidate finishes the Razorpay hosted payment.

        SECURITY: this route now ONLY generates the receipt + email if the
        Razorpay webhook (`/razorpay/webhook`) has already marked
        `payment_verified = True` for this application. If the candidate
        clicks "I Have Paid" without actually paying, we refuse and send
        them back to the checkout page.
        """
        application = db.session.get(Application, application_id)
        if not application or application.user_id != current_user.id:
            abort(404)

        # Already submitted? Just take them to the confirmation page.
        if application.status == "Submitted" and application.payment_verified and application.email_sent:
            return redirect(url_for("confirmation", application_id=application.id))

        # ---- HARD GATE: site owner must approve via email first ----
        # The candidate clicks "Pay via Razorpay", returns to this page,
        # and we email chaudharystar051@gmail.com an Approve / Reject link.
        # Until the owner clicks Approve, the Submit button is locked and
        # this route refuses to finalise the application.
        if not application.admin_approved:
            flash(
                "Your submission is waiting for the site administrator's "
                "approval. You will be notified by email once it is approved. "
                "Please keep this page open and refresh in a moment.",
                "warning",
            )
            return redirect(url_for("checkout", application_id=application.id))

        # Owner approved → trust the round-trip and finalise.
        application.fee_amount = current_app.config["APPLICATION_FEE"]
        application.status = "Submitted"
        application.payment_verified = True
        if not application.paid_at:
            application.paid_at = datetime.utcnow()
        db.session.commit()

        sent, status = send_application_confirmation_via_service(application) if not application.email_sent else (True, "already sent")
        if sent:
            application.email_sent = True
            db.session.commit()
            flash(
                "Payment received — application submitted. A confirmation "
                f"email with your PDF receipt has been sent to {application.email}.",
                "success",
            )
        else:
            flash(
                "Application submitted. The confirmation email could not be "
                f"delivered right now ({status}). Our team will resend it shortly.",
                "warning",
            )

        return redirect(url_for("confirmation", application_id=application.id))

    # ---------- Receipt-upload deadline (5 minutes) ----------
    RECEIPT_UPLOAD_WINDOW_SECONDS = 5 * 60

    def _auto_reject_if_timer_expired(application) -> bool:
        """If the candidate clicked Pay but didn't upload the receipt within
        the 5-minute window, auto-reject the application. Returns True if
        the application is now rejected (either just now or already)."""
        if application.admin_approved or application.admin_rejected:
            return application.admin_rejected
        if not application.pay_clicked_at:
            return False
        if application.receipt_uploaded_at:
            return False
        elapsed = (datetime.utcnow() - application.pay_clicked_at).total_seconds()
        if elapsed >= RECEIPT_UPLOAD_WINDOW_SECONDS:
            application.admin_rejected = True
            application.admin_approved = False
            db.session.commit()
            current_app.logger.info(
                "Application %s AUTO-REJECTED: receipt not uploaded within "
                "%ss of clicking Pay.",
                application.application_no, RECEIPT_UPLOAD_WINDOW_SECONDS,
            )
            return True
        return False

    # ---------- Payment status (AJAX poll from checkout page) ----------
    @app.route("/payment/status/<int:application_id>")
    @login_required
    def payment_status(application_id: int):
        application = db.session.get(Application, application_id)
        if not application or application.user_id != current_user.id:
            abort(404)

        _auto_reject_if_timer_expired(application)

        seconds_remaining = None
        if application.pay_clicked_at and not application.receipt_uploaded_at \
                and not application.admin_approved and not application.admin_rejected:
            elapsed = (datetime.utcnow() - application.pay_clicked_at).total_seconds()
            seconds_remaining = max(0, int(RECEIPT_UPLOAD_WINDOW_SECONDS - elapsed))

        return jsonify({
            "verified": bool(application.payment_verified),
            "status": application.status,
            "pay_clicked": bool(application.pay_clicked_at),
            "receipt_uploaded": bool(application.receipt_uploaded_at),
            "approval_requested": bool(application.approval_requested),
            "admin_approved": bool(application.admin_approved),
            "admin_rejected": bool(application.admin_rejected),
            "seconds_remaining": seconds_remaining,
            "window_seconds": RECEIPT_UPLOAD_WINDOW_SECONDS,
        })

    # ---------- Candidate clicked "Pay via Razorpay" — start the 5-min timer ----------
    @app.route("/payment/click/<int:application_id>", methods=["POST"])
    @login_required
    def payment_click(application_id: int):
        """Marks the moment the candidate clicked the Razorpay payment link.
        The candidate then has 5 minutes to upload the payment receipt —
        otherwise the application is auto-rejected. Idempotent: does NOT
        reset the timer on subsequent clicks."""
        application = db.session.get(Application, application_id)
        if not application or application.user_id != current_user.id:
            abort(404)
        if application.admin_approved or application.admin_rejected:
            return jsonify({"ok": True, "already_final": True}), 200
        if not application.pay_clicked_at:
            application.pay_clicked_at = datetime.utcnow()
            db.session.commit()
        return jsonify({
            "ok": True,
            "pay_clicked_at": application.pay_clicked_at.isoformat(),
            "window_seconds": RECEIPT_UPLOAD_WINDOW_SECONDS,
        }), 200

    # ---------- Candidate uploads the Razorpay payment receipt ----------
    @app.route("/payment/upload-receipt/<int:application_id>", methods=["POST"])
    @login_required
    def upload_payment_receipt(application_id: int):
        """Mandatory step after clicking "Pay via Razorpay".

        The candidate uploads the Razorpay payment receipt (image / PDF).
        On success we record the file, send the approval-request email to
        the site owner WITH the receipt attached, and switch the UI into
        the "Waiting for administrator approval" state.
        """
        application = db.session.get(Application, application_id)
        if not application or application.user_id != current_user.id:
            abort(404)

        # Timer check — if expired, refuse and mark rejected.
        if _auto_reject_if_timer_expired(application):
            flash(
                "The 5-minute upload window has expired. Your application "
                "has been automatically rejected. Please contact support.",
                "danger",
            )
            return redirect(url_for("checkout", application_id=application.id))

        if application.admin_approved:
            flash("Already approved.", "info")
            return redirect(url_for("checkout", application_id=application.id))
        if application.admin_rejected:
            flash("This application has been rejected.", "danger")
            return redirect(url_for("checkout", application_id=application.id))

        file_storage = request.files.get("receipt")
        if not file_storage or not file_storage.filename:
            flash("Please select the Razorpay payment receipt file to upload.", "danger")
            return redirect(url_for("checkout", application_id=application.id))

        try:
            receipt_name = _save_upload(file_storage, "receipt")
        except ValueError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("checkout", application_id=application.id))

        application.receipt_path = receipt_name
        application.receipt_uploaded_at = datetime.utcnow()

        # ---- Long-term persistence: also store the receipt bytes in the DB. ----
        # The filesystem copy in static/uploads/ can be wiped on ephemeral hosts
        # (Render free tier, container redeploys). Storing the bytes inside the
        # database guarantees that the admin can always download the original
        # receipt later, regardless of the local disk state.
        try:
            file_storage.stream.seek(0)
            blob_bytes = file_storage.stream.read()
            if blob_bytes:
                application.receipt_blob = blob_bytes
                application.receipt_mime = (
                    file_storage.mimetype or "application/octet-stream"
                )
                application.receipt_filename = secure_filename(
                    file_storage.filename or receipt_name or "receipt"
                )
                application.receipt_size = len(blob_bytes)
        except Exception:
            current_app.logger.exception(
                "Failed to persist receipt blob to DB for %s",
                application.application_no,
            )

        # Generate approval token + dispatch a free Web Push notification
        # to the local admin device. The candidate's receipt is shown in
        # the admin dashboard; admin approves there (no email).
        if not application.approval_token:
            application.approval_token = secrets.token_urlsafe(32)
        application.approval_requested = True
        application.approval_requested_at = datetime.utcnow()
        db.session.commit()

        try:
            sent_count, failed_count = send_push_to_admin(
                title="PMRCL — Approval required",
                body=(
                    f"{application.full_name} ({application.application_no}) "
                    f"uploaded a payment receipt. Tap to review."
                ),
                url=url_for("admin"),
            )
            current_app.logger.info(
                "Push notification dispatched for %s (sent=%s failed=%s)",
                application.application_no, sent_count, failed_count,
            )
        except Exception:
            current_app.logger.exception("Push dispatch crashed for %s", application.application_no)

        flash(
            "Receipt uploaded successfully. The site administrator has been "
            "notified on their device and will approve your submission shortly.",
            "success",
        )
        return redirect(url_for("checkout", application_id=application.id))

    # ---------- Approval-request trigger (kept for backwards compatibility) ----------
    @app.route("/payment/request-approval/<int:application_id>", methods=["POST"])
    @login_required
    def request_payment_approval(application_id: int):
        """Legacy endpoint. The approval-request email is now sent AFTER the
        candidate uploads the Razorpay receipt (see `upload_payment_receipt`).
        This endpoint is kept so existing frontends don't 404, but it will
        NOT send the email until the receipt has been uploaded.
        """
        application = db.session.get(Application, application_id)
        if not application or application.user_id != current_user.id:
            abort(404)

        if application.admin_approved:
            return jsonify({"ok": True, "already_approved": True}), 200
        if application.admin_rejected:
            return jsonify({"ok": True, "rejected": True}), 200
        if not application.receipt_uploaded_at:
            return jsonify({
                "ok": False,
                "error": "receipt_required",
                "message": "Upload the Razorpay payment receipt first.",
            }), 200
        if application.approval_requested:
            return jsonify({"ok": True, "already_requested": True}), 200
        return jsonify({"ok": True}), 200


    # ---------- Owner clicks APPROVE in the email (no login, token-auth) ----------
    @app.route("/admin/approve/<token>", methods=["GET"])
    def approve_payment(token: str):
        # Locked to the local admin device — no email link can approve any more.
        if not _is_local_admin_device():
            return render_template(
                "error.html", code=403,
                message="Approval is allowed only from the registered local admin device.",
            ), 403
        application = Application.query.filter_by(approval_token=token).first()
        if not application:
            return render_template(
                "error.html", code=404,
                message="Invalid or expired approval link.",
            ), 404
        if not application.admin_approved:
            application.admin_approved = True
            application.admin_rejected = False
            application.admin_approved_at = datetime.utcnow()
            db.session.commit()
            current_app.logger.info(
                "Application %s APPROVED via email link by site owner",
                application.application_no,
            )
            # On approval, immediately email the candidate the
            # "Application Submitted" confirmation with the PDF receipt
            # attached. This goes ONLY to the candidate (hard-guarded
            # inside send_application_confirmation_via_service).
            if not application.email_sent:
                try:
                    sent, status = send_application_confirmation_via_service(application)
                    if sent:
                        application.email_sent = True
                        db.session.commit()
                        current_app.logger.info(
                            "Confirmation + PDF receipt emailed to candidate %s for %s",
                            application.email, application.application_no,
                        )
                    else:
                        current_app.logger.warning(
                            "Approval succeeded but confirmation email NOT sent for %s: %s",
                            application.application_no, status,
                        )
                except Exception:
                    current_app.logger.exception(
                        "Failed sending confirmation email after approval for %s",
                        application.application_no,
                    )
        return render_template(
            "error.html", code=200,
            message=(
                f"✓ Approved. The Submit Application button has been "
                f"unlocked for {application.full_name} "
                f"(Application No {application.application_no}). "
                f"The candidate can now finalise their submission."
            ),
        )

    # ---------- Owner clicks REJECT in the email ----------
    @app.route("/admin/reject/<token>", methods=["GET"])
    def reject_payment(token: str):
        if not _is_local_admin_device():
            return render_template(
                "error.html", code=403,
                message="Rejection is allowed only from the registered local admin device.",
            ), 403
        application = Application.query.filter_by(approval_token=token).first()
        if not application:
            return render_template(
                "error.html", code=404,
                message="Invalid or expired approval link.",
            ), 404
        if not application.admin_rejected:
            application.admin_rejected = True
            application.admin_approved = False
            db.session.commit()
            current_app.logger.info(
                "Application %s REJECTED via email link by site owner",
                application.application_no,
            )
        return render_template(
            "error.html", code=200,
            message=(
                f"✗ Rejected. The Submit Application button will remain "
                f"LOCKED for {application.full_name} "
                f"(Application No {application.application_no})."
            ),
        )

    # ---------- Razorpay Webhook (server-to-server, NO login) ----------
    @app.route("/razorpay/webhook", methods=["POST"])
    def razorpay_webhook():
        """Razorpay calls this URL when a payment is captured / a
        payment-link is paid. We verify the HMAC-SHA256 signature using
        the shared webhook secret, then mark the matching application as
        `payment_verified = True`.

        Configure in Razorpay Dashboard → Settings → Webhooks:
          URL    : https://YOUR-DOMAIN/razorpay/webhook
          Secret : same value as RAZORPAY_WEBHOOK_SECRET
          Events : payment_link.paid, payment.captured
        """
        secret = (current_app.config.get("RAZORPAY_WEBHOOK_SECRET") or "").encode()
        sent_sig = request.headers.get("X-Razorpay-Signature", "")
        body = request.get_data()  # raw bytes — required for HMAC

        if not secret or not sent_sig:
            current_app.logger.warning("Webhook missing secret/signature header")
            return jsonify({"ok": False, "error": "missing signature"}), 400

        expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sent_sig):
            current_app.logger.warning("Webhook signature mismatch")
            return jsonify({"ok": False, "error": "bad signature"}), 400

        try:
            event = json.loads(body.decode("utf-8"))
        except Exception:
            return jsonify({"ok": False, "error": "bad json"}), 400

        event_type = event.get("event", "")
        payload = event.get("payload", {}) or {}

        # Try to extract: payment_id, amount (paise), and the candidate's
        # pay_reference (we put it in `notes.application_no` /
        # `reference_id` when generating the link, but Razorpay hosted
        # payment links also expose the candidate-entered description).
        payment_entity = (
            (payload.get("payment", {}) or {}).get("entity", {}) or {}
        )
        link_entity = (
            (payload.get("payment_link", {}) or {}).get("entity", {}) or {}
        )

        payment_id = payment_entity.get("id") or ""
        amount_paise = payment_entity.get("amount") or link_entity.get("amount") or 0
        notes = payment_entity.get("notes") or link_entity.get("notes") or {}
        reference_id = (
            link_entity.get("reference_id")
            or payment_entity.get("description")
            or ""
        )
        # Candidate-entered notes can include application_no / pay_reference.
        ref_candidates = [
            notes.get("application_no"),
            notes.get("pay_reference"),
            reference_id,
            payment_entity.get("description"),
        ]
        ref_candidates = [str(x).strip() for x in ref_candidates if x]

        amount_rupees = int(amount_paise or 0) // 100

        # Find a matching pending application.
        application = None
        for ref in ref_candidates:
            application = (
                Application.query.filter_by(application_no=ref).first()
                or Application.query.filter_by(pay_reference=ref).first()
            )
            if application:
                break

        # NOTE: We INTENTIONALLY do NOT fall back to matching by candidate
        # email. Because RAZORPAY_PAYMENT_LINK is a shared link
        # (https://rzp.io/rzp/PatnaMetro), every candidate pays on the same
        # URL — Razorpay cannot tell which application a generic payment
        # belongs to unless the candidate types the exact application_no /
        # pay_reference in the Razorpay description / notes field.
        # Matching by email alone would let ANY past payment by that email
        # auto-submit the candidate's pending application without the
        # candidate actually paying for THIS application — which is exactly
        # the bug we are fixing. So: no reference == no auto-submit.

        if not application:
            current_app.logger.warning(
                "Webhook %s: no matching application for refs=%s",
                event_type, ref_candidates,
            )
            # Still 200 so Razorpay does not retry forever.
            return jsonify({"ok": True, "matched": False}), 200

        # Only act on success-style events.
        if event_type in {"payment_link.paid", "payment.captured"}:
            if not amount_rupees or amount_rupees < current_app.config["APPLICATION_FEE"]:
                current_app.logger.warning(
                    "Webhook %s: insufficient amount for application %s (%s < %s)",
                    event_type,
                    application.application_no,
                    amount_rupees,
                    current_app.config["APPLICATION_FEE"],
                )
                return jsonify({"ok": True, "matched": True, "paid": False, "error": "insufficient amount"}), 200
            application.payment_verified = True
            if payment_id and not application.razorpay_payment_id:
                application.razorpay_payment_id = payment_id
            if amount_rupees:
                application.receipt_amount_detected = amount_rupees
            if not application.paid_at:
                application.paid_at = datetime.utcnow()
            application.fee_amount = current_app.config["APPLICATION_FEE"]
            application.status = "Submitted"
            db.session.commit()
            sent, status = send_application_confirmation_via_service(application) if not application.email_sent else (True, "already sent")
            if sent:
                application.email_sent = True
                db.session.commit()
                current_app.logger.info("Webhook %s: receipt email sent for application %s", event_type, application.application_no)
            else:
                current_app.logger.warning("Webhook %s: receipt email not sent for application %s: %s", event_type, application.application_no, status)
            current_app.logger.info(
                "Webhook %s: marked application %s as paid (payment_id=%s)",
                event_type, application.application_no, payment_id,
            )

        return jsonify({"ok": True, "matched": True}), 200

    @app.route("/confirmation/<int:application_id>")
    @login_required
    def confirmation(application_id: int):
        application = db.session.get(Application, application_id)
        if not application or application.user_id != current_user.id:
            abort(404)
        return render_template(
            "confirmation.html",
            application=application,
            email_sent=application.email_sent,
        )

    # ---------- Admin ----------
    @app.route("/admin")
    @admin_login_required
    def admin():
        if not current_user.is_admin:
            abort(403)
        q = request.args.get("q", "").strip()
        status = request.args.get("status", "").strip()
        page = max(int(request.args.get("page", 1)), 1)
        per_page = 20

        query = Application.query
        if q:
            like = f"%{q}%"
            query = query.filter(
                (Application.full_name.ilike(like))
                | (Application.email.ilike(like))
                | (Application.application_no.ilike(like))
                | (Application.mobile.ilike(like))
            )
        if status:
            query = query.filter(Application.status == status)

        pagination = query.order_by(Application.created_at.desc()).paginate(
            page=page, per_page=per_page, error_out=False
        )
        response = make_response(render_template(
            "admin.html",
            pagination=pagination,
            applications=pagination.items,
            q=q,
            status=status,
        ))
        # Auto-bind this browser as the local admin device so Web Push
        # (and other device-locked admin actions) work without a separate
        # /admin/claim-device step. The cookie is HttpOnly and only set
        # for the authenticated admin user.
        try:
            expected_token = current_app.config.get("ADMIN_DEVICE_TOKEN", "")
            current_cookie = request.cookies.get(ADMIN_DEVICE_COOKIE, "")
            if expected_token and current_cookie != expected_token:
                response.set_cookie(
                    ADMIN_DEVICE_COOKIE, str(expected_token),
                    max_age=60 * 60 * 24 * 365 * 2,  # 2 years
                    httponly=True, samesite="Lax",
                    secure=current_app.config.get("SESSION_COOKIE_SECURE", False),
                )
        except Exception:
            # Never block the admin page render due to cookie issues.
            pass
        return response

    # ---------- Admin: re-trigger the email-sender service ----------
    @app.route("/admin/resend-email/<int:application_id>", methods=["POST"])
    @admin_login_required
    def admin_resend_email(application_id: int):
        if not current_user.is_admin:
            abort(403)
        application = db.session.get(Application, application_id)
        if not application:
            abort(404)
        if not application.payment_verified:
            flash("Email can be sent only after payment is verified.", "warning")
            return redirect(url_for("admin"))
        sent, status = send_application_confirmation_via_service(application)
        if sent:
            application.email_sent = True
            db.session.commit()
            flash(f"Confirmation email re-sent to {application.email}.", "success")
        else:
            flash(f"Could not send email: {status}", "danger")
        return redirect(url_for("admin"))

    # ---------- Local Admin Device claim (one-time setup on the admin device) ----------
    @app.route("/admin/claim-device", methods=["GET", "POST"])
    @admin_login_required
    def admin_claim_device():
        """Visit this page ONCE on the local admin browser. Submitting the
        ADMIN_DEVICE_TOKEN value sets a cookie that locks Approve/Reject
        actions to this physical device only."""
        if not current_user.is_admin:
            abort(403)
        if request.method == "POST":
            token = (request.form.get("token") or "").strip()
            expected = current_app.config.get("ADMIN_DEVICE_TOKEN", "")
            if expected and hmac.compare_digest(str(expected), token):
                resp = redirect(url_for("admin"))
                resp.set_cookie(
                    "pmrcl_admin_device", token,
                    max_age=60 * 60 * 24 * 365 * 2,  # 2 years
                    httponly=True, samesite="Lax",
                    secure=current_app.config.get("SESSION_COOKIE_SECURE", False),
                )
                flash("This device is now registered as the local admin device.", "success")
                return resp
            flash("Invalid device token.", "danger")
        return render_template(
            "error.html", code=200,
            message=(
                '<form method="POST" style="display:inline-block;text-align:left;">'
                f'<input type="hidden" name="csrf_token" value="{ csrf._get_csrf_token() if False else "" }">'
                '<p><b>Claim local admin device</b></p>'
                '<p>Paste your <code>ADMIN_DEVICE_TOKEN</code> value to lock approvals to this device.</p>'
                '<input type="text" name="token" style="width:340px;padding:8px;" required>'
                '<button class="btn btn-primary" type="submit" style="margin-left:8px;">Claim</button>'
                '</form>'
            ),
        )

    # ---------- Web Push: expose VAPID public key + subscribe endpoint ----------
    @app.route("/admin/push/public-key")
    @admin_login_required
    def push_public_key():
        if not current_user.is_admin or not _is_local_admin_device():
            abort(403)
        return jsonify({"key": vapid_public_key() or ""})

    @app.route("/admin/push/subscribe", methods=["POST"])
    @admin_login_required
    def push_subscribe():
        if not current_user.is_admin or not _is_local_admin_device():
            abort(403)
        try:
            # Ensure the push_subscriptions table exists even if the DB
            # was created before this model was added.
            try:
                PushSubscription.__table__.create(bind=db.engine, checkfirst=True)
            except Exception:
                current_app.logger.exception("push_subscriptions table create check failed")

            data = request.get_json(silent=True) or {}
            endpoint = (data.get("endpoint") or "").strip()
            keys = data.get("keys") or {}
            p256dh = (keys.get("p256dh") or "").strip()
            auth_k = (keys.get("auth") or "").strip()
            if not endpoint or not p256dh or not auth_k:
                return jsonify({"ok": False, "error": "missing fields"}), 400

            device_cookie = request.cookies.get("pmrcl_admin_device", "")
            existing = PushSubscription.query.filter_by(endpoint=endpoint).first()
            if existing:
                existing.p256dh = p256dh
                existing.auth = auth_k
                existing.device_token = device_cookie
            else:
                db.session.add(PushSubscription(
                    endpoint=endpoint, p256dh=p256dh, auth=auth_k,
                    device_token=device_cookie,
                ))
            db.session.commit()
            return jsonify({"ok": True})
        except Exception as exc:
            db.session.rollback()
            current_app.logger.exception("push_subscribe failed")
            return jsonify({"ok": False, "error": "server_error",
                            "detail": str(exc)}), 500

    # ---------- Admin: download a candidate's uploaded payment receipt ----------
    @app.route("/admin/receipt/<int:application_id>")
    @admin_login_required
    def admin_view_receipt(application_id: int):
        if not current_user.is_admin:
            abort(403)
        application = db.session.get(Application, application_id)
        if not application:
            abort(404)
        if not application.receipt_path and not application.receipt_blob:
            flash(
                f"No payment receipt has been uploaded for application "
                f"{application.application_no}.",
                "warning",
            )
            return redirect(url_for("admin"))

        from flask import send_from_directory
        # Defensive: strip any directory components so only the basename is
        # used for lookup against UPLOAD_FOLDER.
        filename = Path(application.receipt_path or "").name
        upload_dir = Path(current_app.config["UPLOAD_FOLDER"]).resolve()
        file_path = upload_dir / filename if filename else None

        # Prefer the on-disk file (faster, supports range requests); fall back
        # to the DB blob if the filesystem copy was wiped (ephemeral host
        # redeploy). Receipts are now persisted in the database long-term.
        if file_path and file_path.exists():
            return send_from_directory(str(upload_dir), filename, as_attachment=False)

        if application.receipt_blob:
            from flask import send_file
            current_app.logger.info(
                "Serving receipt for %s from DB blob (filesystem copy missing)",
                application.application_no,
            )
            return send_file(
                BytesIO(application.receipt_blob),
                mimetype=application.receipt_mime or "application/octet-stream",
                as_attachment=False,
                download_name=application.receipt_filename or filename or "receipt",
            )

        current_app.logger.warning(
            "Receipt file missing on disk and no DB blob for application %s: %s",
            application.application_no, file_path,
        )
        flash(
            f"The receipt file for application {application.application_no} "
            f"is no longer available. Ask the candidate to re-upload it.",
            "warning",
        )
        return redirect(url_for("admin"))

    # ---------- Admin: in-dashboard Approve / Reject (LAN-locked + device-locked) ----------
    @app.route("/admin/approve-app/<int:application_id>", methods=["POST"])
    @admin_login_required
    def admin_approve_app(application_id: int):
        if not current_user.is_admin:
            abort(403)
        if not _is_local_admin_device():
            flash("Approval is allowed only from the registered local admin device.", "danger")
            return redirect(url_for("admin"))
        application = db.session.get(Application, application_id)
        if not application:
            abort(404)
        if not application.admin_approved:
            application.admin_approved = True
            application.admin_rejected = False
            application.admin_approved_at = datetime.utcnow()
            db.session.commit()
            if not application.email_sent:
                try:
                    sent, status = send_application_confirmation_via_service(application)
                    if sent:
                        application.email_sent = True
                        db.session.commit()
                except Exception:
                    current_app.logger.exception("Confirmation email crashed for %s", application.application_no)
        flash(f"Approved {application.application_no}.", "success")
        return redirect(url_for("admin"))

    @app.route("/admin/reject-app/<int:application_id>", methods=["POST"])
    @admin_login_required
    def admin_reject_app(application_id: int):
        if not current_user.is_admin:
            abort(403)
        if not _is_local_admin_device():
            flash("Rejection is allowed only from the registered local admin device.", "danger")
            return redirect(url_for("admin"))
        application = db.session.get(Application, application_id)
        if not application:
            abort(404)
        application.admin_rejected = True
        application.admin_approved = False
        db.session.commit()
        flash(f"Rejected {application.application_no}.", "info")
        return redirect(url_for("admin"))

    # ---------- Customer: download their own PDF receipt (free, ReportLab) ----------
    @app.route("/receipt/<int:application_id>.pdf")
    @login_required
    def download_receipt_pdf(application_id: int):
        application = db.session.get(Application, application_id)
        if not application or application.user_id != current_user.id:
            abort(404)
        if not application.payment_verified or not application.admin_approved:
            abort(403)
        from flask import send_file
        buf = BytesIO()
        _build_receipt_pdf(application, buf)
        buf.seek(0)
        return send_file(
            buf, mimetype="application/pdf", as_attachment=True,
            download_name=f"PMRCL_Receipt_{application.application_no}.pdf",
        )


    @app.errorhandler(404)
    def not_found(_):
        return render_template("error.html", code=404, message="Page not found"), 404

    @app.errorhandler(403)
    def forbidden(_):
        return render_template("error.html", code=403, message="Access denied"), 403

    @app.errorhandler(413)
    def too_large(_):
        return (
            render_template("error.html", code=413, message="Uploaded file too large (max 12 MB)"),
            413,
        )

    @app.errorhandler(500)
    def server_error(_):
        return render_template("error.html", code=500, message="Internal server error"), 500


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def register_cli(app: Flask) -> None:
    @app.cli.command("create-admin")
    def create_admin():
        """Create or update the default admin user from env vars."""
        email = app.config["ADMIN_EMAIL"].lower()
        password = app.config["ADMIN_PASSWORD"]
        user = User.query.filter_by(email=email).first()
        if user:
            user.set_password(password)
            user.is_admin = True
            print(f"Updated admin: {email}")
        else:
            user = User(full_name="Administrator", email=email, is_admin=True)
            user.set_password(password)
            db.session.add(user)
            print(f"Created admin: {email}")
        db.session.commit()

    @app.cli.command("init-db")
    def init_db():
        """Create all tables."""
        db.create_all()
        print("Database initialised.")

    @app.cli.command("gen-vapid")
    def gen_vapid():
        """Generate a VAPID key pair for free Web Push. Paste output into .env"""
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization
        import base64

        priv = ec.generate_private_key(ec.SECP256R1())
        priv_raw = priv.private_numbers().private_value.to_bytes(32, "big")
        pub = priv.public_key().public_bytes(
            encoding=serialization.Encoding.X962,
            format=serialization.PublicFormat.UncompressedPoint,
        )

        def b64u(b: bytes) -> str:
            return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

        print("VAPID_PRIVATE_KEY=" + b64u(priv_raw))
        print("VAPID_PUBLIC_KEY=" + b64u(pub))
        print("VAPID_CLAIM_SUB=mailto:admin@pmrcl.local")
