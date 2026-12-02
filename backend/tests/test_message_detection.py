"""Message parsing: only known email headers are headers; everything else is content
that the message rules must see."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.message_detection import assess_message, parse_message
from app.message_rules import MESSAGE_RULES

SCREEN_EXAMPLES = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "screenExamples.js"


def _labels(text: str) -> list[str]:
    return [MESSAGE_RULES[flag.rule].label for flag in assess_message(text).flags]


def _screen_examples() -> list[str]:
    """The sample messages the screen page offers, read from the frontend so the
    test follows them if they change. Each is a double-quoted JS string, which is
    also valid JSON."""
    return [json.loads(raw) for raw in re.findall(r'text: ("(?:[^"\\]|\\.)*")', SCREEN_EXAMPLES.read_text())]


def test_urgent_opening_line_is_content():
    text = "Urgent: please wire $5,000 today."
    assert parse_message(text).body == text
    assert "Urgent language" in _labels(text)


def test_important_opening_line_is_content():
    text = "IMPORTANT: verify your password at bit.ly/x"
    assert parse_message(text).body == text
    assert "Sensitive request" in _labels(text)


@pytest.mark.parametrize("name", ["From", "Reply-To", "To", "Cc", "Subject", "Date", "Sender"])
def test_known_headers_are_headers_in_any_case(name):
    for written in (name, name.upper(), name.lower()):
        message = parse_message(f"{written}: something\n\nThe body.")
        assert message.body == "The body.", written


def test_header_values_are_read_case_insensitively():
    message = parse_message("FROM: Alerts <alerts@example.com>\nreply-to: other@example.net\nSUBJECT: Hello\n\nBody")
    assert message.sender_address == "alerts@example.com"
    assert message.reply_to == "other@example.net"
    assert message.subject == "Hello"
    assert message.body == "Body"


def test_unknown_line_ends_the_header_block():
    """A "Word:" line after real headers starts the body, with or without a blank line."""
    message = parse_message("From: a@example.com\nSubject: Hi\nAction required: verify your password now")
    assert message.subject == "Hi"
    assert message.body == "Action required: verify your password now"
    assert "Sensitive request" in _labels("From: a@example.com\nSubject: Hi\nAction required: verify your password now")


@pytest.mark.parametrize("text", _screen_examples(), ids=["invoice", "suspension", "ordinary"])
def test_screen_examples_still_parse(text):
    message = parse_message(text)
    headers = dict(re.findall(r"^(From|Reply-To|Subject): (.*)$", text.split("\n\n")[0], re.MULTILINE))
    assert message.subject == headers["Subject"]
    assert message.sender_address and message.sender_address in headers["From"]
    if "Reply-To" in headers:
        assert message.reply_to == headers["Reply-To"]
    assert message.body == text.split("\n\n", 1)[1]
    assert not message.body.startswith(("From:", "Reply-To:", "Subject:"))
