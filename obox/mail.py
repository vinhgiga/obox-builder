from __future__ import annotations

import asyncio
import logging
import smtplib
from collections.abc import Sequence
from dataclasses import dataclass, field
from email.message import EmailMessage as StdEmailMessage
from typing import TYPE_CHECKING, Any

from .settings import Settings, build_backend

if TYPE_CHECKING:
    pass

__all__ = [
    "ConsoleEmailBackend",
    "EmailBackend",
    "EmailMessage",
    "MemoryEmailBackend",
    "SMTPEmailBackend",
    "build_email_backend",
    "send_mail",
]

logger = logging.getLogger("obox.email")


@dataclass
class EmailMessage:
    subject: str
    body: str
    to: list[str]
    from_email: str | None = None
    cc: list[str] = field(default_factory=list[str])
    bcc: list[str] = field(default_factory=list[str])
    reply_to: list[str] = field(default_factory=list[str])
    html_body: str | None = None
    headers: dict[str, str] = field(default_factory=dict[str, str])

    def to_mime(self, default_from: str) -> StdEmailMessage:
        msg = StdEmailMessage()
        msg["Subject"] = self.subject
        msg["From"] = self.from_email or default_from
        msg["To"] = ", ".join(self.to)
        if self.cc:
            msg["Cc"] = ", ".join(self.cc)
        if self.reply_to:
            msg["Reply-To"] = ", ".join(self.reply_to)
        for key, val in self.headers.items():
            msg[key] = val
        msg.set_content(self.body)
        if self.html_body:
            msg.add_alternative(self.html_body, subtype="html")
        return msg


class EmailBackend:
    """Base interface for pluggable async email backends (§2.6)."""

    def __init__(self, settings: Settings | None = None, **options: Any) -> None:
        self.settings = settings
        self.options = options

    async def send(self, messages: Sequence[EmailMessage]) -> int:
        raise NotImplementedError


class ConsoleEmailBackend(EmailBackend):
    """Development email backend that logs emails and records them in memory."""

    def __init__(self, settings: Settings | None = None, **options: Any) -> None:
        super().__init__(settings, **options)
        self.outbox: list[EmailMessage] = []

    async def send(self, messages: Sequence[EmailMessage]) -> int:
        default_from = self.settings.DEFAULT_FROM_EMAIL if self.settings else "noreply@localhost"
        for msg in messages:
            self.outbox.append(msg)
            logger.info(
                "EMAIL from=%s to=%s subject=%s\n%s",
                msg.from_email or default_from,
                msg.to,
                msg.subject,
                msg.body,
            )
        return len(messages)


class MemoryEmailBackend(EmailBackend):
    """In-memory email backend useful for tests."""

    def __init__(self, settings: Settings | None = None, **options: Any) -> None:
        super().__init__(settings, **options)
        self.outbox: list[EmailMessage] = []

    async def send(self, messages: Sequence[EmailMessage]) -> int:
        self.outbox.extend(messages)
        return len(messages)


class SMTPEmailBackend(EmailBackend):
    """Production SMTP backend that runs blocking smtplib calls in a worker thread."""

    def _send_sync(self, messages: Sequence[EmailMessage]) -> int:
        s = self.settings
        host = str(self.options.get("host", s.EMAIL_HOST if s else "localhost"))
        port = int(self.options.get("port", s.EMAIL_PORT if s else 587))
        username = str(self.options.get("username", s.EMAIL_HOST_USER if s else ""))
        password = str(self.options.get("password", s.EMAIL_HOST_PASSWORD if s else ""))
        use_tls = bool(self.options.get("use_tls", s.EMAIL_USE_TLS if s else True))
        use_ssl = bool(self.options.get("use_ssl", s.EMAIL_USE_SSL if s else False))
        timeout = float(self.options.get("timeout", s.EMAIL_TIMEOUT if s else 10.0))
        default_from = s.DEFAULT_FROM_EMAIL if s else "noreply@localhost"

        client_cls = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
        sent = 0
        with client_cls(host, port, timeout=timeout) as smtp:
            if use_tls and not use_ssl:
                smtp.starttls()
            if username:
                smtp.login(username, password)
            for msg in messages:
                mime = msg.to_mime(default_from)
                recipients = [*msg.to, *msg.cc, *msg.bcc]
                smtp.send_message(mime, from_addr=mime["From"], to_addrs=recipients)
                sent += 1
        return sent

    async def send(self, messages: Sequence[EmailMessage]) -> int:
        if not messages:
            return 0
        return await asyncio.to_thread(self._send_sync, list(messages))


def build_email_backend(settings: Settings) -> EmailBackend:
    spec = settings.effective_email_backend()
    if isinstance(spec, str):
        if spec == "console":
            return ConsoleEmailBackend(settings)
        if spec == "memory":
            return MemoryEmailBackend(settings)
        if spec == "smtp":
            return SMTPEmailBackend(settings)
        backend = build_backend({"NAME": spec, "OPTIONS": {"settings": settings}})
    else:
        opts = {"settings": settings, **spec.get("OPTIONS", {})}
        backend = build_backend({"NAME": spec.get("NAME") or spec.get("BACKEND"), "OPTIONS": opts})
    if not isinstance(backend, EmailBackend):
        raise TypeError("EMAIL_BACKEND must extend obox.email.EmailBackend")
    return backend


async def send_mail(
    subject: str,
    body: str,
    to: str | Sequence[str],
    *,
    from_email: str | None = None,
    html_body: str | None = None,
    backend: EmailBackend | None = None,
) -> int:
    """Send an email using the active context's email backend (or an explicit one)."""
    from .core import current

    recipients = [to] if isinstance(to, str) else list(to)
    active = backend
    default_from = from_email
    if active is None:
        ctx = current.get(None)
        if ctx is None:
            raise RuntimeError("No active Obox context for send_mail()")
        active = ctx.reg.email_backend
        default_from = from_email or ctx.settings.DEFAULT_FROM_EMAIL
    msg = EmailMessage(
        subject=subject,
        body=body,
        to=recipients,
        from_email=default_from,
        html_body=html_body,
    )
    return await active.send([msg])
