"""Sends email (password-reset links) through an SMTP server you configure.

Settings (environment variables):
  SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, SMTP_FROM (defaults to SMTP_USER),
  SMTP_SECURITY: starttls (default, port 587) / ssl (port 465) / none
  PUBLIC_URL: the address people use to reach the site, e.g. http://192.168.4.10:9090 — used to build links.
"""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

log = logging.getLogger(__name__)

HOST = os.environ.get("SMTP_HOST", "")
PORT = int(os.environ.get("SMTP_PORT", "0") or 0)
USER = os.environ.get("SMTP_USER", "")
PASSWORD = os.environ.get("SMTP_PASSWORD", "")
FROM = os.environ.get("SMTP_FROM") or USER
SECURITY = os.environ.get("SMTP_SECURITY", "starttls").lower()
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")


def enabled() -> bool:
    # Links must use a fixed address: building them from the request would let someone
    # trick the site into emailing a link to their own server.
    return bool(HOST and FROM and PUBLIC_URL)


def send(to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = FROM, to, subject
    msg.set_content(body)
    port = PORT or (465 if SECURITY == "ssl" else 587 if SECURITY == "starttls" else 25)
    ctx = ssl.create_default_context()
    if SECURITY == "ssl":
        server = smtplib.SMTP_SSL(HOST, port, context=ctx, timeout=20)
    else:
        server = smtplib.SMTP(HOST, port, timeout=20)
    with server:
        if SECURITY == "starttls":
            server.starttls(context=ctx)
        if USER:
            server.login(USER, PASSWORD)
        server.send_message(msg)
