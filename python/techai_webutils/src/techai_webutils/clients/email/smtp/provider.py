"""SMTP email backend: sends through aiosmtplib (the dev Mailpit path).

It is carved out of unit coverage.
"""

from __future__ import annotations

from email.message import EmailMessage
from typing import final

import aiosmtplib

HTML_ONLY_FALLBACK = "This notification requires an HTML-capable email client."
"""The plain-text part sent when the caller gives no text body."""


@final
class SmtpEmailSender:
    """An EmailSender over SMTP (Mailpit in dev); implements the EmailSender port."""

    def __init__(self, *, host: str, port: int, from_address: str) -> None:
        """Wire the SMTP host/port and the From address.

        Args:
            host: The SMTP server.
            port: Its port.
            from_address: The sender address.

        """
        self._host = host
        self._port = port
        self._from = from_address

    async def send(
        self, *, to: str, subject: str, html_body: str, text_body: str = ""
    ) -> None:
        """Send a multipart/alternative email (plain text + HTML) via SMTP.

        The plain-text part is ``text_body``, or ``HTML_ONLY_FALLBACK`` when it is empty.

        Args:
            to: The recipient's address.
            subject: The subject line.
            html_body: The message body, as HTML.
            text_body: The same message as plain text; empty when there is none.

        """
        message = EmailMessage()
        message["From"] = self._from
        message["To"] = to
        message["Subject"] = subject
        message.set_content(text_body or HTML_ONLY_FALLBACK)
        message.add_alternative(html_body, subtype="html")
        _ = await aiosmtplib.send(message, hostname=self._host, port=self._port)
