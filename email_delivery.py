"""Optional SMTP mail delivery. No email is claimed as sent unless SMTP succeeds."""
import os
import smtplib
import ssl
try:
    import certifi
except ImportError:
    certifi = None
from email.message import EmailMessage
from urllib.parse import quote, urlparse

def is_configured():
    public_url=os.getenv("PUBLIC_APP_URL", "")
    parsed=urlparse(public_url)
    https=parsed.scheme=="https" and bool(parsed.netloc)
    local_development=(os.getenv("APP_ENV", "development").lower()!="production" and parsed.scheme=="http" and parsed.hostname in {"localhost","127.0.0.1","::1"})
    return bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM") and (https or local_development) and
                os.getenv("SMTP_STARTTLS", "true").lower() in {"1", "true", "yes"})

def _smtp_ssl_context():
    """Use the maintained CA bundle when available; never disable TLS verification."""
    if certifi is not None:
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()

def send_action_email(recipient, purpose, token):
    if not is_configured():
        raise RuntimeError("Email delivery is not configured.")
    base = os.environ["PUBLIC_APP_URL"].rstrip("/")
    if purpose == "verify_email":
        link = base + "/api/auth/verify?token=" + quote(token, safe="")
        subject = "Verify your Lumoney email"
        action = "Verify your email address"
    elif purpose == "password_reset":
        link = base + "/?reset_token=" + quote(token, safe="")
        subject = "Reset your Lumoney password"
        action = "Reset your password"
    else:
        raise ValueError("Unsupported email action.")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = recipient
    message.set_content("Hello,\n\nUse the secure link below to " + action.lower() + ".\n\n" +
                        link + "\n\nIf you did not request this, you can ignore this email.\n")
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
