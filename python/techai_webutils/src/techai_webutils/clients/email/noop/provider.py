"""Noop email backend: logs the send without dispatching it.

This is the default / dev-stub path.
"""

from __future__ import annotations

from typing import override

from techai_webutils.core.interfaces.email import EmailSender
from techai_webutils.foundation.logger import get_logger

logger = get_logger(__name__)


class NoopEmailSender(EmailSender):
    """An EmailSender that logs instead of sending (implements the EmailSender port)."""

    @override
    async def send(
        self, *, to: str, subject: str, html_body: str, text_body: str = ""
    ) -> None:
        """Log the suppressed send (neither body is logged).

        Args:
            to: The recipient's address.
            subject: The subject line.
            html_body: The message body, as HTML.
            text_body: The same message as plain text; empty when there is none.

        """
        logger.info("email suppressed (noop backend)", to=to, subject=subject)
