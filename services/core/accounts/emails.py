"""Emails sent by core (decision 0029). Sent after the database transaction is committed, so
a rolled-back request never sends an email; a mail server problem is logged, never shown to
the caller (the forgot-password answer must not depend on whether the email exists)."""

import logging

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction

logger = logging.getLogger(__name__)


def send_password_reset(email: str, name: str, link: str) -> None:
    minutes = settings.PASSWORD_RESET_TIMEOUT // 60
    body = (
        f"Hello {name},\n\n"
        "Someone asked to reset the password of your Nexora.AI account. If this was you, "
        f"open this link within {minutes} minutes to choose a new password:\n\n"
        f"{link}\n\n"
        "The link works once. If you did not ask for this, ignore this email: your password "
        "stays the same.\n"
    )

    def send():
        try:
            send_mail(
                "Reset your Nexora.AI password",
                body,
                settings.DEFAULT_FROM_EMAIL,
                [email],
                fail_silently=False,
            )
        except Exception:  # noqa: BLE001 - the mail server must never break the request
            logger.exception("Password reset email could not be sent.")

    transaction.on_commit(send, robust=True)
