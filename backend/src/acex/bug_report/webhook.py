import logging

import httpx
from acex.models.bug_report import BugReportCreate
from acex.settings import WebhookBugReportSettings

logger = logging.getLogger("acex.bug_report.webhook")


def build_body(
    payload: BugReportCreate, reporter_id: str | None, reporter_email: str | None, session_id: str | None
) -> dict:
    return {
        **({"reporter_id": reporter_id, "reporter_email": reporter_email} if reporter_id else {}),
        "session_id": session_id,
        **payload.model_dump(),
    }


async def dispatch(
    payload: BugReportCreate,
    reporter_id: str | None,
    reporter_email: str | None,
    settings: WebhookBugReportSettings,
    session_id: str | None = None,
) -> bool:
    """POST a bug report as JSON. Any 2xx answer means it was taken; returns False if not configured."""
    if not settings.configured:
        return False

    headers = {"Authorization": f"Bearer {settings.token.get_secret_value()}"} if settings.token else {}
    body = build_body(payload, reporter_id, reporter_email, session_id)

    # The address and the token are credentials: neither the log nor an error may carry them.
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(settings.url.get_secret_value(), json=body, headers=headers)
    except httpx.HTTPError as error:
        raise RuntimeError(f"the webhook could not be reached ({type(error).__name__})") from None
    if not resp.is_success:
        logger.warning(f"The webhook refused the report ({resp.status_code})")
        raise RuntimeError(f"the webhook answered {resp.status_code}")
    return True
