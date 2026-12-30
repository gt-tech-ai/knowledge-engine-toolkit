"""Tests for the plain-text part the SMTP and SES email backends send."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, patch

import pytest

from techai_webutils.clients.email.ses import SesEmailSender
from techai_webutils.clients.email.smtp import SmtpEmailSender
from techai_webutils.clients.email.smtp.provider import HTML_ONLY_FALLBACK

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from email.message import EmailMessage

HTML = "<p>Your budget reached its limit.</p>"
TEXT = "Your budget reached its limit."


async def _smtp_message(text_body: str | None) -> EmailMessage:
    """Send one email through the SMTP backend and return the message it built.

    Args:
        text_body: The text body to pass, or None to leave the argument out.

    Returns:
        The message handed to ``aiosmtplib.send``.

    """
    sender = SmtpEmailSender(host="mailpit", port=1025, from_address="from@example.com")
    send = AsyncMock(return_value=({}, "OK"))
    with patch("aiosmtplib.send", send):
        if text_body is None:
            await sender.send(to="to@example.com", subject="Limit", html_body=HTML)
        else:
            await sender.send(
                to="to@example.com", subject="Limit", html_body=HTML, text_body=text_body
            )
    sent = send.await_args
    assert sent is not None
    return cast("EmailMessage", sent.args[0])


def _parts(message: EmailMessage) -> dict[str, str]:
    """Map each part's content type to its decoded text.

    Args:
        message: A multipart/alternative message.

    Returns:
        The text of each part, keyed by its content type.

    """
    return {
        part.get_content_type(): cast("str", part.get_content()).strip()
        for part in message.iter_parts()
    }


async def _ses_content(text_body: str | None) -> dict[str, object]:
    """Send one email through the SES backend and return its ``Content.Simple.Body``.

    Args:
        text_body: The text body to pass, or None to leave the argument out.

    Returns:
        The ``Body`` member of the SESv2 ``send_email`` request.

    """
    send_email = AsyncMock(return_value={})
    client = SimpleNamespace(send_email=send_email)

    @asynccontextmanager
    async def create_client(
        _service: str, *, region_name: str
    ) -> AsyncGenerator[SimpleNamespace]:
        assert region_name == "us-east-1"
        yield client

    session = SimpleNamespace(create_client=create_client)
    sender = SesEmailSender(region="us-east-1", from_address="from@example.com")
    with patch("aiobotocore.session.get_session", return_value=session):
        if text_body is None:
            await sender.send(to="to@example.com", subject="Limit", html_body=HTML)
        else:
            await sender.send(
                to="to@example.com", subject="Limit", html_body=HTML, text_body=text_body
            )
    sent = send_email.await_args
    assert sent is not None
    content = cast("dict[str, dict[str, dict[str, object]]]", sent.kwargs["Content"])
    return content["Simple"]["Body"]


class TestSmtpTextPart:
    """Tests for the SMTP backend's plain-text part."""

    @staticmethod
    @pytest.mark.asyncio
    async def test_text_body_is_the_plain_part() -> None:
        """Test that a given text body is sent as the text/plain alternative.

        **Why this test is important:**
          - A mail client that shows the plain part (or a filter that scores it) must see
            the message itself, not a line asking for an HTML client.

        **What it tests:**
          - the message has a text/plain part equal to ``text_body`` and a text/html part
            equal to ``html_body``.
        """
        parts = _parts(await _smtp_message(TEXT))
        assert parts == {"text/plain": TEXT, "text/html": HTML}

    @staticmethod
    @pytest.mark.asyncio
    async def test_no_text_body_keeps_the_fallback_line() -> None:
        """Test that a caller that gives no text body still gets the fallback line.

        **Why this test is important:**
          - ``text_body`` is optional so existing callers keep working; their plain part
            must stay what it was.

        **What it tests:**
          - with ``text_body`` left out, and with it empty, the text/plain part is
            ``HTML_ONLY_FALLBACK``.
        """
        for text_body in (None, ""):
            parts = _parts(await _smtp_message(text_body))
            assert parts["text/plain"] == HTML_ONLY_FALLBACK


class TestSesTextPart:
    """Tests for the SES backend's plain-text part."""

    @staticmethod
    @pytest.mark.asyncio
    async def test_text_body_adds_body_text() -> None:
        """Test that a given text body is sent as SES ``Body.Text`` beside ``Body.Html``.

        **Why this test is important:**
          - SES sends only the parts the request names; without ``Body.Text`` the email
            has no plain part at all.

        **What it tests:**
          - the request's ``Body`` carries ``Html`` and ``Text``, each UTF-8 with its
            data.
        """
        assert await _ses_content(TEXT) == {
            "Html": {"Data": HTML, "Charset": "UTF-8"},
            "Text": {"Data": TEXT, "Charset": "UTF-8"},
        }

    @staticmethod
    @pytest.mark.asyncio
    async def test_no_text_body_sends_html_only() -> None:
        """Test that a caller that gives no text body sends the HTML part only.

        **Why this test is important:**
          - ``text_body`` is optional; an existing caller's request must be unchanged.

        **What it tests:**
          - with ``text_body`` left out, and with it empty, ``Body`` is ``Html`` only.
        """
        for text_body in (None, ""):
            assert await _ses_content(text_body) == {
                "Html": {"Data": HTML, "Charset": "UTF-8"},
            }
