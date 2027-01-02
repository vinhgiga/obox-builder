from __future__ import annotations

import asyncio
import logging
import smtplib
from collections.abc import Sequence
from dataclasses import dataclass, field
from email.message import EmailMessage as StdEmailMessage
from typing import Any

from .runtime import build_backend, current
from .settings import Settings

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
        msg["Subject"], msg["From"], msg["To"] = (
            self.subject,
            self.from_email or default_from,
            ", ".join(self.to),
        )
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
    def __init__(self, settings: Settings | None = None, **options: Any) -> None:
        self.settings, self.options = settings, options

    async def send(self, messages: Sequence[EmailMessage]) -> int:
        raise NotImplementedError


class MemoryEmailBackend(EmailBackend):
    def __init__(self, settings: Settings | None = None, **options: Any) -> None:
        super().__init__(settings, **options)
        self.outbox: list[EmailMessage] = []

    async def send(self, messages: Sequence[EmailMessage]) -> int:
        self.outbox.extend(messages)
        return len(messages)


class ConsoleEmailBackend(MemoryEmailBackend):
    async def send(self, messages: Sequence[EmailMessage]) -> int:
        default_from = self.settings.DEFAULT_FROM_EMAIL if self.settings else "noreply@localhost"
        for msg in messages:
            logger.info(
                "EMAIL from=%s to=%s subject=%s\n%s",
                msg.from_email or default_from,
                msg.to,
                msg.subject,
                msg.body,
            )
        return await super().send(messages)


class SMTPEmailBackend(EmailBackend):
    def _send_sync(self, messages: Sequence[EmailMessage]) -> int:
        s, o = self.settings, self.options
        host = str(o.get("host", s.EMAIL_HOST if s else "localhost"))
        port = int(o.get("port", s.EMAIL_PORT if s else 587))
        username = str(o.get("username", s.EMAIL_HOST_USER if s else ""))
        password = str(o.get("password", s.EMAIL_HOST_PASSWORD if s else ""))
        use_tls = bool(o.get("use_tls", s.EMAIL_USE_TLS if s else True))
        use_ssl = bool(o.get("use_ssl", s.EMAIL_USE_SSL if s else False))
        timeout = float(o.get("timeout", s.EMAIL_TIMEOUT if s else 10.0))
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
                smtp.send_message(
                    mime, from_addr=mime["From"], to_addrs=[*msg.to, *msg.cc, *msg.bcc]
                )
                sent += 1
        return sent

    async def send(self, messages: Sequence[EmailMessage]) -> int:
        return await asyncio.to_thread(self._send_sync, list(messages)) if messages else 0


def build_email_backend(
    settings: Settings, *, extra_backends: dict[str, str] | None = None
) -> EmailBackend:
    spec = settings.effective_email_backend()
    builtins: dict[str, type[EmailBackend]] = {
        "console": ConsoleEmailBackend,
        "memory": MemoryEmailBackend,
        "smtp": SMTPEmailBackend,
    }
    aliases = extra_backends or {}
    if isinstance(spec, str):
        if cls := builtins.get(spec):
            return cls(settings)
        backend = build_backend(
            {"NAME": aliases.get(spec, spec), "OPTIONS": {"settings": settings}}
        )
    else:
        raw_name = spec.get("NAME") or spec.get("BACKEND")
        target = aliases.get(str(raw_name), raw_name) if raw_name else raw_name
        backend = build_backend(
            {"NAME": target, "OPTIONS": {"settings": settings, **spec.get("OPTIONS", {})}}
        )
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
    recipients = [to] if isinstance(to, str) else list(to)
    active, default_from = backend, from_email
    if active is None:
        ctx = current.get(None)
        if ctx is None:
            raise RuntimeError("No active Obox context for send_mail()")
        active = ctx.reg.email_backend
        default_from = from_email or ctx.settings.DEFAULT_FROM_EMAIL
    return await active.send(
        [
            EmailMessage(
                subject=subject,
                body=body,
                to=recipients,
                from_email=default_from,
                html_body=html_body,
            )
        ]
    )
