import asyncio
import json
import logging

import httpx
import pytest
from acex.bug_report import slack
from acex.models.bug_report import BugReportCreate
from acex.settings import SlackBugReportSettings

SCREENSHOT = "data:image/png;base64,iVBORw0KGgo="


def report(**more) -> BugReportCreate:
    fields = {
        "title": "The node list is empty",
        "description": "Nodes shows no rows although the site has twelve.",
        "severity": "medium",
    }
    return BugReportCreate(**(fields | more))


def texts(blocks: list[dict]) -> list[str]:
    return [block["text"]["text"] for block in blocks if "text" in block]


def should_keep_every_block_within_what_slack_accepts_for_the_longest_report():
    blocks = slack._build_blocks(
        report(
            title="t" * 200,
            description="word " * 1000,
            steps="step\n" * 400,
            page_url="https://acex.example/nodes?" + "filter=a&" * 5000,
            screenshots=[SCREENSHOT] * 3,
        ),
        "anna@example.com",
        "tab-7f3a",
    )

    header = next(block for block in blocks if block["type"] == "header")
    assert len(header["text"]["text"]) <= 150
    assert all(len(block["text"]["text"]) <= 3000 for block in blocks if block["type"] == "section" and "text" in block)
    assert len(blocks) <= 50


def should_cut_a_long_title_in_the_header_and_give_it_whole_below():
    title = "The node list is empty " * 8
    blocks = slack._build_blocks(report(title=title), None)

    assert blocks[0]["text"]["text"].endswith("…")
    assert f"*Title:*\n{title}" in texts(blocks)


def should_leave_a_short_title_as_it_is_and_not_repeat_it():
    blocks = slack._build_blocks(report(), None)

    assert blocks[0]["text"]["text"] == "🟠 Bug Report: The node list is empty"
    assert not any(text.startswith("*Title:*") for text in texts(blocks))


def should_carry_a_long_description_over_several_sections_without_losing_a_word():
    description = " ".join(f"word{i}" for i in range(600))
    assert 3000 < len(description) <= 5000

    sections = [text for text in texts(slack._build_blocks(report(description=description), None)) if "word" in text]

    assert len(sections) == 2
    assert sections[0].startswith("*Description:*\n")
    assert " ".join(sections).replace("*Description:*\n", "").split() == description.split()


def should_cut_a_page_address_that_is_far_longer_than_it_is_worth():
    page = slack._sections("Page", slack._cut("https://acex.example/?" + "x" * 10000, 2000))

    assert len(page) == 1
    assert page[0]["text"]["text"].endswith("…")


def should_say_that_slack_cannot_show_the_screenshots_and_not_point_to_a_report():
    [text] = [text for text in texts(slack._build_blocks(report(screenshots=[SCREENSHOT] * 2), None)) if "📎" in text]

    assert text == "📎 2 screenshots were sent with the report. Slack cannot show them."
    assert "file report" not in text


def should_say_it_in_the_singular_for_one_screenshot():
    [text] = [text for text in texts(slack._build_blocks(report(screenshots=[SCREENSHOT]), None)) if "📎" in text]

    assert text.startswith("📎 A screenshot was sent")


def should_not_mention_screenshots_when_there_are_none():
    assert not any("📎" in text for text in texts(slack._build_blocks(report(), None)))


def should_post_the_longest_report_in_one_request(monkeypatch):
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200)

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(answer), **kw))
    settings = SlackBugReportSettings(webhook_url="https://hooks.example/T000/B000/secret")

    sent = asyncio.run(slack.dispatch(report(title="t" * 200, description="d" * 5000), None, None, settings))

    assert sent is True
    [posted] = seen
    assert len(posted["blocks"]) <= 50


def should_not_put_the_webhook_address_in_the_error_when_slack_refuses(monkeypatch, caplog):
    client = httpx.AsyncClient
    refuse = httpx.MockTransport(lambda request: httpx.Response(400, text="invalid_blocks"))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=refuse, **kw))
    settings = SlackBugReportSettings(webhook_url="https://hooks.example/T000/B000/secret")

    with caplog.at_level(logging.WARNING, logger="acex.bug_report.slack"), pytest.raises(RuntimeError) as refused:
        asyncio.run(slack.dispatch(report(), None, None, settings))

    assert str(refused.value) == "Slack answered 400: invalid_blocks"
    assert "400" in caplog.text and "invalid_blocks" in caplog.text
    assert "hooks.example" not in caplog.text and "secret" not in caplog.text


def should_head_a_feature_request_as_one_and_not_as_a_bug():
    blocks = slack._build_blocks(report(type="feature_request"), None)

    assert blocks[0]["text"]["text"] == "🟠 Feature Request: The node list is empty"
