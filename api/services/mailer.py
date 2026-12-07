"""
Wysyłka e-maili (SMTP, biblioteka standardowa — bez nowych zależności). Używana przez powiadomienia o budżecie
agentów. Konfiguracja: SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD (Key Vault), SMTP_FROM, SMTP_SECURITY.
Bez SMTP_HOST `configured()` = False — wywołujący zapisuje powiadomienie tylko w panelu.
"""
from __future__ import annotations

import asyncio
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import make_msgid

from config import settings

logger = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


def configured() -> bool:
    return bool(settings.smtp_host and settings.smtp_from)


def valid_email(value: str) -> bool:
    return bool(value) and len(value) <= 254 and bool(EMAIL_RE.match(value))


def _send_sync(to: str, subject: str, text: str, html: str) -> None:
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=settings.smtp_from.rsplit("@", 1)[-1].strip(">") or None)
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    security = (settings.smtp_security or "starttls").lower()
    context = ssl.create_default_context()
    if security == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20, context=context)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
    try:
        if security == "starttls":
            server.starttls(context=context)
        if settings.smtp_username:
            server.login(settings.smtp_username, settings.smtp_password)
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            pass


async def send(to: str, subject: str, text: str, html: str) -> None:
    """Wysyła jedną wiadomość (osobno do każdego odbiorcy — adresy nie wyciekają między odbiorcami).
    Rzuca wyjątek przy błędzie SMTP."""
    if not configured():
        raise RuntimeError("SMTP not configured")
    await asyncio.to_thread(_send_sync, to, subject, text, html)
