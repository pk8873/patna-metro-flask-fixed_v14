"""Email helpers for the MAIN site.

NOTE:
    The candidate's *application confirmation* email + PDF receipt is NOT
    sent from the main site any more — that work has been moved to the
    separate **email-sender website**. See `email_service_client.py`.

    This module now only handles the password-reset email, which the
    main site still sends directly via Flask-Mail.
"""
from __future__ import annotations

from flask import current_app
from flask_mail import Message

from extensions import mail


def send_password_reset_email(user, reset_url: str) -> tuple[bool, str]:
    """Send a password-reset link to the user.

    Returns (sent, status). When SMTP isn't configured the route degrades
    gracefully without leaking that information to the candidate.
    """
    if not current_app.config.get("MAIL_USERNAME") and not current_app.config.get("MAIL_SUPPRESS_SEND"):
        return False, "SMTP not configured (MAIL_USERNAME missing)."

    subject = "PMRCL Recruitment — Password Reset Request"

    text_body = (
        f"Hello {user.full_name},\n\n"
        f"We received a request to reset the password for your PMRCL Recruitment "
        f"account ({user.email}).\n\n"
        f"Click the link below to set a new password. This link is valid for 1 hour:\n\n"
        f"{reset_url}\n\n"
        f"If you did not request a password reset, please ignore this email — "
        f"your password will remain unchanged.\n\n"
        f"— PMRCL Recruitment Team"
    )

    html_body = f"""\
<div style="font-family:Arial,sans-serif;max-width:560px;margin:auto;color:#222;">
  <h2 style="color:#0b5394;">Password Reset Request</h2>
  <p>Hello <b>{user.full_name}</b>,</p>
  <p>We received a request to reset the password for your PMRCL Recruitment
     account (<b>{user.email}</b>).</p>
  <p style="margin:24px 0;">
    <a href="{reset_url}"
       style="background:#0b5394;color:#fff;padding:12px 22px;
              text-decoration:none;border-radius:6px;font-weight:bold;">
      Reset My Password
    </a>
  </p>
  <p>Or copy and paste this URL into your browser:</p>
  <p style="word-break:break-all;color:#555;">{reset_url}</p>
  <p style="color:#888;font-size:13px;">
    This link is valid for <b>1 hour</b>. If you did not request a password
    reset, please ignore this email — your password will remain unchanged.
  </p>
  <hr>
  <p style="color:#888;font-size:12px;">— PMRCL Recruitment Team</p>
</div>
"""

    msg = Message(
        subject=subject,
        recipients=[user.email],
        body=text_body,
        html=html_body,
        sender=current_app.config.get("MAIL_DEFAULT_SENDER"),
    )

    try:
        mail.send(msg)
    except Exception as exc:
        current_app.logger.exception("Failed to send password reset email")
        return False, f"SMTP error: {exc}"

    return True, "sent"


def send_approval_request_email(application, approve_url: str = "", reject_url: str = "",
                                receipt_file_path: str | None = None) -> tuple[bool, str]:
    """DEPRECATED — kept only so legacy imports do not break.

    Admin approval is no longer notified by email. Instead, the local admin
    device receives a free Web Push notification (see `push.py`) and
    approves inside the admin dashboard, where the candidate's uploaded
    payment receipt is displayed inline. This function is now a no-op.
    """
    return False, "deprecated: admin approval moved to Web Push + admin dashboard"


def send_form_submitted_email(application) -> tuple[bool, str]:
    """Confirm to the candidate that their application form was submitted.

    This goes ONLY to the candidate. The administrator must never receive
    this email. It is sent right after the candidate submits the apply
    form, BEFORE payment / approval.
    """
    if not current_app.config.get("MAIL_USERNAME") and not current_app.config.get("MAIL_SUPPRESS_SEND"):
        return False, "SMTP not configured (MAIL_USERNAME missing)."

    subject = f"PMRCL Recruitment 2026 — Form Received ({application.application_no})"

    text_body = (
        f"Dear {application.full_name},\n\n"
        f"We have received your PMRCL Recruitment 2026 application form.\n\n"
        f"Application No.: {application.application_no}\n"
        f"Post Applied   : {application.post_applied}\n\n"
        f"Your form has been submitted successfully. Please complete the "
        f"payment on the checkout page to finalise your application. Once "
        f"the payment is approved by the administrator, you will receive a "
        f"separate confirmation email with your PDF receipt.\n\n"
        f"Regards,\n"
        f"Patna Metro Recruitment Team"
    )

    html_body = f"""\
<div style="font-family:Arial,sans-serif;line-height:1.6;color:#1f2937;max-width:600px;margin:auto;">
  <h2 style="color:#0B2A5B;margin-bottom:6px;">Application Form Received</h2>
  <p>Dear <b>{application.full_name}</b>,</p>
  <p>We have received your <b>PMRCL Recruitment 2026</b> application form.</p>
  <table cellpadding="8" cellspacing="0"
         style="border-collapse:collapse;border:1px solid #CBD2E0;font-size:14px;">
    <tr><td style="background:#f4f6fb;"><b>Application No.</b></td>
        <td>{application.application_no}</td></tr>
    <tr><td style="background:#f4f6fb;"><b>Post Applied</b></td>
        <td>{application.post_applied}</td></tr>
  </table>
  <p style="margin-top:18px;">
    Your form has been submitted successfully. Please complete the payment on
    the checkout page to finalise your application. Once the payment is
    approved by the administrator, you will receive a separate confirmation
    email with your PDF receipt.
  </p>
  <hr>
  <p style="color:#888;font-size:12px;">Regards,<br>Patna Metro Recruitment Team</p>
</div>
"""

    # HARD GUARD: this email goes ONLY to the candidate.
    candidate_only = [application.email]

    msg = Message(
        subject=subject,
        recipients=candidate_only,  # candidate ONLY — never the administrator
        cc=[],
        bcc=[],
        body=text_body,
        html=html_body,
        sender=current_app.config.get("MAIL_DEFAULT_SENDER"),
    )

    try:
        mail.send(msg)
    except Exception as exc:
        current_app.logger.exception("Failed to send form-submitted email")
        return False, f"SMTP error: {exc}"

    return True, "sent"
