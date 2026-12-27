"""Messages about a finished run: they carry the product name, escape foreign text and survive missing values."""
from __future__ import annotations

import json
import os
from typing import Any
from unittest.mock import patch

import pytest
from stored_runs import finding, result

from qa_agent.core.brand import FULL_NAME, PRODUCT_NAME
from qa_agent.exports import integrations

HOSTILE = "<b onclick=x>Shop</b> & Co"
SMTP = {"QA_SMTP_HOST": "mail.test", "QA_SMTP_PORT": "2525", "QA_SMTP_USER": "sender@mail.test", "QA_SMTP_PASSWORD": "secret-word", "QA_EMAIL_TO": "a@mail.test,b@mail.test"}


def _run(score: float | None = None):
    run = result("run_1", "http://a.test", "", name=HOSTILE, findings=[finding(1, "<script>Checkout fails</script>", "critical"), finding(2, "Slow page", "low")], score=score)
    run.request.notification_webhooks = ["https://hooks.test/generic?token=abc"]
    return run


@pytest.fixture
def sent():
    """What would have been sent, by address. Nothing leaves the computer."""
    messages: dict[str, Any] = {}
    mails: list[tuple[str, list[str], str]] = []

    class Mailbox:
        def __init__(self, host: str, port: int, *args: Any, **options: Any) -> None:
            messages["smtp"] = (host, port)

        def __enter__(self):
            return self

        def __exit__(self, *details: Any) -> None:
            pass

        def ehlo(self, *args: Any) -> None: ...
        def starttls(self, *args: Any, **options: Any) -> None: ...
        def login(self, user: str, password: str) -> None: ...
        def quit(self) -> None: ...

        def sendmail(self, sender: str, receivers: list[str], content: str) -> None:
            mails.append((sender, receivers, content))

        def send_message(self, message: Any, *args: Any, **options: Any) -> None:
            mails.append((message["From"], [message["To"]], message.as_string()))

    clean = {name: "" for name in ("SLACK_WEBHOOK_URL", "TEAMS_WEBHOOK_URL", *SMTP)}
    with patch.dict(os.environ, clean), patch.object(integrations, "_post_json", lambda url, payload: messages.__setitem__(url, payload)), patch("smtplib.SMTP", Mailbox):
        messages["mails"] = mails
        yield messages


def test_only_configured_channels_are_used(sent) -> None:
    assert integrations.publish_notifications(_run()) == ["Sent notification to webhook: https://hooks.test/generic"]
    assert set(sent) == {"mails", "https://hooks.test/generic?token=abc"} and sent["mails"] == []
    payload = sent["https://hooks.test/generic?token=abc"]
    assert payload["text"].startswith(f"{PRODUCT_NAME}: test run run_1") and payload["findings"] == ["<script>Checkout fails</script>"]
    assert set(payload) == {"text", "run_id", "status", "accessibility_score", "findings"}  # the contract with receiving systems


@pytest.mark.parametrize(("score", "shown"), [(None, "N/A"), (0.0, "0"), (87.4, "87")])
def test_chat_messages_name_the_product_and_state_a_missing_score(sent, score: float | None, shown: str) -> None:
    with patch.dict(os.environ, {"SLACK_WEBHOOK_URL": "https://hooks.test/slack", "TEAMS_WEBHOOK_URL": "https://hooks.test/teams"}):
        notes = integrations.publish_notifications(_run(score))
    assert not [note for note in notes if "failed" in note]
    blocks = sent["https://hooks.test/slack"]["attachments"][0]["blocks"]
    assert f"{PRODUCT_NAME} test:" in blocks[0]["text"]["text"]
    assert any(field["text"].startswith("*A11y Score:*") and shown in field["text"] for field in blocks[1]["fields"])
    card = json.dumps(sent["https://hooks.test/teams"])
    assert f"{PRODUCT_NAME} test:" in card and shown in card


@pytest.mark.parametrize("score", [None, 91.0])
def test_mails_name_the_product_and_hold_foreign_text_as_text(sent, score: float | None) -> None:
    from email import message_from_string, policy

    with patch.dict(os.environ, SMTP):
        notes = integrations.publish_notifications(_run(score))
    assert "Email notification sent via SMTP." in notes and sent["smtp"] == ("mail.test", 2525)
    mail = message_from_string(sent["mails"][0][2], policy=policy.default)
    assert mail["Subject"].startswith(f"[{PRODUCT_NAME}]") and "\n" not in mail["Subject"]
    body = mail.get_body(("html",)).get_content()
    assert FULL_NAME in body and "secret-word" not in mail.as_string()
    assert "<script" not in body and "<b onclick" not in body and "&lt;script&gt;Checkout fails&lt;/script&gt;" in body
