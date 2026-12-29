"""Transactional email delivery through Brevo's HTTPS API (SMTP fallback for local use)."""
import html
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

try:
    import certifi
except ImportError:
    certifi = None


def is_configured():
    public_url = os.getenv("PUBLIC_APP_URL", "")
    parsed = urlparse(public_url)
    https = parsed.scheme == "https" and bool(parsed.netloc)
    local_development = (
        os.getenv("APP_ENV", "development").lower() != "production"
        and parsed.scheme == "http"
        and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    )
    sender = os.getenv("EMAIL_FROM") or os.getenv("SMTP_FROM")
    provider = bool(os.getenv("BREVO_API_KEY")) or bool(os.getenv("SMTP_HOST"))
    return bool(provider and sender and (https or local_development))


def _smtp_ssl_context():
    """Use the maintained CA bundle when available; never disable TLS verification."""
    if certifi is not None:
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()


def _message_content(recipient, purpose, token):
    base = os.environ["PUBLIC_APP_URL"].rstrip("/")
    if purpose == "verify_email":
        link = base + "/api/auth/verify?token=" + quote(token, safe="")
        subject = "Verify your Lumoney email"
        action = "verify your email address"
    elif purpose == "password_reset":
        link = base + "/?reset_token=" + quote(token, safe="")
        subject = "Reset your Lumoney password"
        action = "reset your password"
    else:
        raise ValueError("Unsupported email action.")
    text = (
        "Hello,\n\nUse the secure link below to " + action + ".\n\n"
        + link + "\n\nIf you did not request this, you can ignore this email.\n"
    )
    safe_link = html.escape(link, quote=True)
    safe_action = html.escape(action)
    html_body = (
        "<!doctype html><html><body><p>Hello,</p><p>Use the secure link below to "
        + safe_action + ".</p><p><a href=\"" + safe_link + "\">"
        + html.escape("Continue to Lumoney") + "</a></p><p>If you did not request this, "
        "you can ignore this email.</p></body></html>"
    )
    return subject, text, html_body


def _send_brevo(recipient, subject, text, html_body, sender):
    api_key = os.environ["BREVO_API_KEY"]
    payload = {
        "sender": {"name": os.getenv("EMAIL_FROM_NAME", "Lumoney"), "email": sender},
        "to": [{"email": recipient}],
        "subject": subject,
        "textContent": text,
        "htmlContent": html_body,
    }
    request = Request(
        "https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode("utf-8"),
        headers={"accept": "application/json", "api-key": api_key,
                  "content-type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=20) as response:
            if response.status not in (200, 201, 202):
                raise RuntimeError("Brevo email API returned HTTP " + str(response.status))
            response.read()
    except HTTPError as exc:
        detail = exc.read(1000).decode("utf-8", "replace")
        raise RuntimeError("Brevo email API returned HTTP " + str(exc.code) + ": " + detail) from None
    except (URLError, TimeoutError) as exc:
        raise RuntimeError("Unable to connect to Brevo email API: " + str(exc)) from None


def send_action_email(recipient, purpose, token):
    if not is_configured():
        raise RuntimeError("Email delivery is not configured.")
    subject, text, html_body = _message_content(recipient, purpose, token)
    sender = os.getenv("EMAIL_FROM") or os.environ.get("SMTP_FROM", "")

    # Render Free blocks SMTP ports. Prefer Brevo's HTTPS API whenever an API key is set.
    if os.getenv("BREVO_API_KEY"):
        return _send_brevo(recipient, subject, text, html_body, sender)

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(text)
    message.add_alternative(html_body, subtype="html")
    host = os.environ["SMTP_HOST"]
    port = int(os.getenv("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=20) as smtp:
        smtp.ehlo()
        smtp.starttls(context=_smtp_ssl_context())
        smtp.ehlo()
        username = os.getenv("SMTP_USERNAME", "")
        password = os.getenv("SMTP_PASSWORD", "")
        if username:
            smtp.login(username, password)
        smtp.send_message(message)
