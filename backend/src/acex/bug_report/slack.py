import logging

import httpx
from acex.models.bug_report import BugReportCreate
from acex.settings import SlackBugReportSettings

logger = logging.getLogger("acex.bug_report.slack")

_SEVERITY_EMOJI = {
    "low": "🟡",
    "medium": "🟠",
    "high": "🔴",
    "critical": "🚨",
}

# What Slack accepts in one block: a header is 150 characters, a section 3000.
_HEADER_LIMIT = 150
_SECTION_LIMIT = 3000
_URL_LIMIT = 2000


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _split(text: str, limit: int) -> list[str]:
    pieces = []
    while len(text) > limit:
        at = max(text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        at = at if at > limit // 2 else limit
        pieces.append(text[:at])
        text = text[at:].lstrip()
    return [*pieces, text] if text else pieces


def _sections(label: str, text: str) -> list[dict]:
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": piece}}
        for piece in _split(f"*{label}:*\n{text}", _SECTION_LIMIT)
    ]


def _build_blocks(payload: BugReportCreate, reporter: str | None, session_id: str | None = None) -> list[dict]:
    emoji = _SEVERITY_EMOJI.get(payload.severity, "⚪")
    kind = "Bug Report" if payload.type == "bug" else "Feature Request"
    headline = f"{emoji} {kind}: {payload.title}"
    blocks: list[dict] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": _cut(headline, _HEADER_LIMIT)},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Severity:*\n{payload.severity.upper()}"},
                *([{"type": "mrkdwn", "text": f"*Reporter:*\n{reporter}"}] if reporter else []),
                *([{"type": "mrkdwn", "text": f"*Session:*\n{session_id}"}] if session_id else []),
            ],
        },
    ]
    if len(headline) > _HEADER_LIMIT:
        blocks += _sections("Title", payload.title)
    blocks += _sections("Description", payload.description)
    if payload.steps:
        blocks += _sections("Steps to reproduce", payload.steps)
    if payload.page_url:
        blocks += _sections("Page", _cut(payload.page_url, _URL_LIMIT))
    if payload.screenshots:
        count = len(payload.screenshots)
        sent = f"{count} screenshots were" if count > 1 else "A screenshot was"
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"📎 {sent} sent with the report. Slack cannot show them."},
            }
        )
    return blocks


async def dispatch(
    payload: BugReportCreate,
    reporter_id: str | None,
    reporter_email: str | None,
    settings: SlackBugReportSettings,
    session_id: str | None = None,
) -> bool:
    """Post a bug report to Slack. Returns True if sent, False if not configured."""
    if not settings.configured:
        logger.warning("ACEX_BUG_REPORT_SLACK_WEBHOOK_URL not set — skipping Slack dispatch")
        return False

    reporter = reporter_email or reporter_id
    blocks = _build_blocks(payload, reporter, session_id)

    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(settings.webhook_url.get_secret_value(), json={"blocks": blocks})

    # Not raise_for_status: its message carries the address, which is the credential.
    if not resp.is_success:
        reason = resp.text[:200]
        logger.warning(f"Slack refused the report ({resp.status_code}): {reason}")
        raise RuntimeError(f"Slack answered {resp.status_code}: {reason}")

    return True
