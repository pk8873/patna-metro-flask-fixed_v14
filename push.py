"""Free / open-source Web Push notifications for the local admin device.

Replaces the previous email-based admin approval flow. When the candidate
uploads the Razorpay receipt, the site dispatches a Web Push notification
to every browser the local admin has subscribed from. The admin clicks
the notification, lands on the admin dashboard, reviews the uploaded
receipt, and approves / rejects in-app.

This module uses pywebpush (BSD licence) — no paid third-party service.
"""
from __future__ import annotations

import json
from typing import Any

from flask import current_app

from extensions import db
from models import PushSubscription


def _vapid_keys() -> tuple[str, str, str] | None:
    priv = current_app.config.get("VAPID_PRIVATE_KEY")
    pub = current_app.config.get("VAPID_PUBLIC_KEY")
    sub = current_app.config.get("VAPID_CLAIM_SUB") or "mailto:admin@pmrcl.local"
    if not priv or not pub:
        return None
    return priv, pub, sub


def vapid_public_key() -> str | None:
    return current_app.config.get("VAPID_PUBLIC_KEY")


def send_push_to_admin(title: str, body: str, url: str = "/admin") -> tuple[int, int]:
    """Send a push notification to every registered admin subscription.

    Returns (sent, failed). Silently skips when VAPID keys are not set or
    pywebpush isn't installed — the rest of the flow still works because
    the admin dashboard always shows pending approvals as a fallback.
    """
    keys = _vapid_keys()
    if not keys:
        current_app.logger.info("Web Push skipped: VAPID keys not configured.")
        return 0, 0

    try:
        from pywebpush import WebPushException, webpush  # type: ignore
    except Exception:
        current_app.logger.warning("pywebpush not installed; skipping push notification.")
        return 0, 0

    priv, _pub, sub_claim = keys
    payload: dict[str, Any] = {"title": title, "body": body, "url": url}
    raw = json.dumps(payload)

    sent = 0
    failed = 0
    subs = PushSubscription.query.all()
    for s in subs:
        try:
            webpush(
                subscription_info={
                    "endpoint": s.endpoint,
                    "keys": {"p256dh": s.p256dh, "auth": s.auth},
                },
                data=raw,
                vapid_private_key=priv,
                vapid_claims={"sub": sub_claim},
            )
            sent += 1
        except WebPushException as exc:  # type: ignore
            failed += 1
            # 404 / 410 → subscription is dead; clean it up.
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                db.session.delete(s)
            current_app.logger.warning("Push send failed (%s): %s", status, exc)
        except Exception as exc:
            failed += 1
            current_app.logger.exception("Push send crashed: %s", exc)
    db.session.commit()
    return sent, failed
