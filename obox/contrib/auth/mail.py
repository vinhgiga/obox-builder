"""Small SMTP sender used by password reset emails."""

from __future__ import annotations

import smtplib
import ssl
from collections.abc import Sequence
from email.message import EmailMessage


def send_mail(
    subject: str,
    message: str,
    from_email: str,
    recipient_list: Sequence[str],
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    use_tls: bool,
    use_ssl: bool,
) -> int:
    email = EmailMessage()
    email["Subject"] = "".join(subject.splitlines())
    email["From"] = from_email
    email["To"] = ", ".join(recipient_list)
    email.set_content(message)
    context = ssl.create_default_context()
    connection = (
        smtplib.SMTP_SSL(host, port, timeout=10, context=context)
        if use_ssl
        else smtplib.SMTP(host, port, timeout=10)
    )
    with connection:
        if use_tls:
            connection.starttls(context=context)
        if username:
            connection.login(username, password)
        refused = connection.send_message(email)
    return len(recipient_list) - len(refused)
