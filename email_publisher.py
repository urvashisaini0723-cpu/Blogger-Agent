"""Publish a blog post through Gmail SMTP and Blogger's Mail-to-Blogger.

How it works:
  * Gmail sends an HTML email to the private Blogger Mail-to-Blogger address.
  * The email subject becomes the Blogger post title.
  * The HTML email body becomes the Blogger post content, including <img> tags.

No Blogger API, OAuth client, token file, refresh token, or browser login is
used anywhere in this project.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import parseaddr

from config import Settings, get_settings

logger = logging.getLogger(__name__)

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465  # SMTP_SSL port
SMTP_TIMEOUT_SECONDS = 30
MAX_ATTEMPTS = 3


class EmailPublishError(RuntimeError):
    """Raised when a post cannot be delivered to Blogger by email."""


def _header_text(value: str, field: str) -> str:
    """Make a safe single-line email header value."""
    text = " ".join(str(value or "").split())
    if not text:
        raise EmailPublishError(f"{field} is empty.")
    # Headers must never contain CR/LF (header injection protection).
    if "\r" in str(value) or "\n" in str(value):
        text = text.replace("\r", " ").replace("\n", " ")
    return text[:900].strip()


def _email_address(value: str, field: str) -> str:
    """Validate and return a plain email address."""
    raw = str(value or "").strip()
    if not raw or "\r" in raw or "\n" in raw:
        raise EmailPublishError(f"{field} is missing or invalid.")
    _, address = parseaddr(raw)
    if not address or "@" not in address or address.startswith("@") or address.endswith("@"):
        raise EmailPublishError(
            f"{field} does not look like a valid email address. "
            "Check the value in .env or GitHub Secrets."
        )
    return address


def _blogger_address(value: str) -> str:
    """Validate and return the private Blogger Mail-to-Blogger address.

    A Mail-to-Blogger address is NOT a normal Gmail address and NOT just the
    Blogger username. Blogger generates it in Settings -> Email -> Post using
    email and it looks like `username.secretword@blogger.com`. Gmail will still
    accept mail sent to a wrong `@blogger.com` address (and bounce it later),
    so reject obviously wrong shapes before sending.
    """
    address = _email_address(value, "BLOGGER_EMAIL")
    local, _, domain = address.rpartition("@")
    if domain.lower() != "blogger.com":
        raise EmailPublishError(
            "BLOGGER_EMAIL must be your Blogger Mail-to-Blogger address ending "
            "in @blogger.com (not your normal Gmail address). Open Blogger -> "
            "Settings -> Email -> Post using email and copy the full address."
        )
    if "." not in local:
        raise EmailPublishError(
            "BLOGGER_EMAIL looks incomplete. A Mail-to-Blogger address has a dot "
            "before its secret part, e.g. username.secretword@blogger.com. Open "
            "Blogger -> Settings -> Email -> Post using email and copy the full "
            "generated address instead of typing your Blogger username."
        )
    return address


def _gmail_password(settings: Settings) -> str:
    """Return the Gmail App Password without the spaces Google displays."""
    password = (settings.gmail_app_password or "").replace(" ", "").strip()
    if not password:
        raise EmailPublishError(
            "GMAIL_APP_PASSWORD is missing. Create a Gmail App Password "
            "(Google Account -> Security -> 2-Step Verification -> App passwords) "
            "and add it to .env or GitHub Secrets."
        )
    return password


def _build_message(
    title: str,
    html_content: str,
    settings: Settings,
) -> tuple[EmailMessage, str, str]:
    """Build the HTML email that Blogger will turn into a post."""
    sender = _email_address(settings.gmail_address, "GMAIL_ADDRESS")
    recipient = _blogger_address(settings.blogger_email)
    subject = _header_text(title, "Blog title")
    content = (html_content or "").strip()
    if not content:
        raise EmailPublishError("Blog HTML content is empty; nothing was sent.")
    if "<img" not in content.lower():
        logger.warning(
            "No <img> tag found in the post. The email will still be sent."
        )

    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    # Send a real HTML part so Blogger receives headings, lists, links, and images.
    message.set_content(content, subtype="html", charset="utf-8")
    return message, sender, recipient


def _send_once(
    message: EmailMessage,
    sender: str,
    password: str,
    recipient: str,
) -> None:
    """Open one SMTP_SSL connection, log in, and send the message."""
    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(
        SMTP_HOST,
        SMTP_PORT,
        timeout=SMTP_TIMEOUT_SECONDS,
        context=context,
    ) as smtp:
        smtp.login(sender, password)
        refused = smtp.send_message(message)
        if refused:
            # Do not print the refused address; BLOGGER_EMAIL is private.
            raise EmailPublishError(
                "Gmail refused the Blogger recipient address. "
                "Check BLOGGER_EMAIL."
            )


def send_post(
    title: str,
    content: str,
    labels: list[str] | None = None,
    settings: Settings | None = None,
) -> dict[str, str]:
    """Send one HTML blog post to Blogger using Gmail SMTP.

    Returns a small result dictionary on success. Raises EmailPublishError with
    an actionable message on failure.
    """
    settings = settings or get_settings()
    message, sender, recipient = _build_message(title, content, settings)
    password = _gmail_password(settings)

    if labels:
        # Blogger's Mail-to-Blogger format has no reliable label field. Labels
        # are still generated and kept in local metadata; do not inject them
        # into the body because they would appear as visible post text.
        logger.info(
            "Labels generated but not sent (Mail-to-Blogger has no label field): %s",
            ", ".join(labels),
        )

    # Keep email addresses out of logs; BLOGGER_EMAIL is a private posting address.
    logger.info(
        "Sending post by Gmail SMTP to the configured Mail-to-Blogger address "
        "(subject=%r)",
        message["Subject"],
    )

    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            _send_once(message, sender, password, recipient)
            logger.info(
                "Email accepted by Gmail. Blogger should publish it shortly."
            )
            return {
                "status": "sent",
                "to": recipient,
                "subject": str(message["Subject"]),
            }
        except smtplib.SMTPAuthenticationError as exc:
            raise EmailPublishError(
                "Gmail authentication failed. Check GMAIL_ADDRESS and "
                "GMAIL_APP_PASSWORD. Use a 16-character Gmail App Password, not "
                "your normal Gmail password. 2-Step Verification must be enabled. "
                f"Gmail said: {exc.smtp_code} {exc.smtp_error!r}"
            ) from exc
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused):
            raise EmailPublishError(
                "Gmail refused the sender or recipient address. "
                "Check GMAIL_ADDRESS and BLOGGER_EMAIL."
            )
        except (smtplib.SMTPException, OSError) as exc:
            last_error = exc
            if attempt == MAX_ATTEMPTS:
                break
            wait_seconds = 2 * attempt
            logger.warning(
                "Email send failed (attempt %s/%s): %s; retrying in %ss",
                attempt,
                MAX_ATTEMPTS,
                exc,
                wait_seconds,
            )
            time.sleep(wait_seconds)

    raise EmailPublishError(
        f"Could not send email after {MAX_ATTEMPTS} attempts: {last_error}. "
        f"Check internet access and that {SMTP_HOST}:{SMTP_PORT} is reachable."
    )


def check_email_login(settings: Settings | None = None) -> None:
    """Log in to Gmail SMTP without sending an email (safe credential test)."""
    settings = settings or get_settings()
    sender = _email_address(settings.gmail_address, "GMAIL_ADDRESS")
    recipient = _blogger_address(settings.blogger_email)
    password = _gmail_password(settings)

    logger.info("Checking Gmail SMTP login (no email will be sent).")
    context = ssl.create_default_context()
    try:
        with smtplib.SMTP_SSL(
            SMTP_HOST,
            SMTP_PORT,
            timeout=SMTP_TIMEOUT_SECONDS,
            context=context,
        ) as smtp:
            smtp.login(sender, password)
            smtp.noop()
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailPublishError(
            "Gmail authentication failed. Check GMAIL_ADDRESS and "
            "GMAIL_APP_PASSWORD. Use a 16-character Gmail App Password, not your "
            "normal Gmail password. 2-Step Verification must be enabled. "
            f"Gmail said: {exc.smtp_code} {exc.smtp_error!r}"
        ) from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise EmailPublishError(
            f"Could not connect/login to {SMTP_HOST}:{SMTP_PORT}: {exc}"
        ) from exc

    logger.info(
        "Gmail SMTP login successful; destination Blogger address is configured."
    )
