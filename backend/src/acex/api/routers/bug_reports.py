import logging

from acex.api import auth as _auth
from acex.audit.requests import SESSION_HEADER, session_id_from
from acex.bug_report import ado as _ado
from acex.bug_report import file as _file
from acex.bug_report import slack as _slack
from acex.bug_report import webhook as _webhook
from acex.constants import BASE_URL
from acex.models.bug_report import BugReportCreate, BugReportResponse
from fastapi import APIRouter, Depends, HTTPException, Request, status

_WRITE = Depends(_auth.require_permission("bug_reports.write"))

logger = logging.getLogger("acex.api.bug_reports")

# Slack cannot carry a screenshot; the others keep them.
_KEEPS_SCREENSHOTS = {"ado", "file", "webhook"}


def _listed(names: list[str]) -> str:
    """`names` as they are read out: a, b and c."""
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/bug-reports", tags=["Bug Reports"])
    targets = automation_engine.settings.bug_report

    @router.post(
        "",
        response_model=BugReportResponse,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            status.HTTP_502_BAD_GATEWAY: {"description": "Every configured target failed: the report was not saved."},
            status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "No target is configured: the report was not saved."},
        },
        dependencies=[_WRITE],
    )
    async def submit_bug_report(
        payload: BugReportCreate,
        request: Request,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ):
        """Send a bug report to every target that is configured. It is accepted when at least one took it;
        `dispatched_to` names those that did, and `screenshots_kept` says whether one of them keeps screenshots, which
        Slack does not. A report carries the session it was sent from (the header `X-ACEX-Session`), so that what was
        done before the problem can be looked up. Where `ACEX_BUG_REPORT_INCLUDE_REPORTER` is `false` it does not name
        the reporter."""
        reporter_id = user.get("sub")
        if not reporter_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Could not identify reporter from token",
            )

        session_id = session_id_from(request.headers.get(SESSION_HEADER))
        if not targets.include_reporter:
            reporter_id, reporter_email = None, None
        else:
            reporter_email = user.get("email")
        dispatched_to: list[str] = []
        failed: list[str] = []

        try:
            if await _slack.dispatch(payload, reporter_id, reporter_email, targets.slack, session_id):
                dispatched_to.append("slack")
        except Exception:
            logger.warning("Slack dispatch failed", exc_info=True)
            failed.append("Slack")

        try:
            if await _ado.dispatch(payload, reporter_id, reporter_email, targets.ado, session_id):
                dispatched_to.append("ado")
        except Exception:
            logger.warning("ADO dispatch failed", exc_info=True)
            failed.append("Azure DevOps")

        try:
            if await _file.dispatch(payload, reporter_id, reporter_email, targets.file, session_id):
                dispatched_to.append("file")
        except Exception:
            logger.warning("File dispatch failed", exc_info=True)
            failed.append("the folder")

        try:
            if await _webhook.dispatch(payload, reporter_id, reporter_email, targets.webhook, session_id):
                dispatched_to.append("webhook")
        except Exception:
            logger.warning("Webhook dispatch failed", exc_info=True)
            failed.append("the webhook")

        # A report that nothing took is lost, so it is not answered as accepted.
        if not dispatched_to and failed:
            logger.error(f"Bug report {payload.title!r} was not saved: {', '.join(failed)} failed")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"The bug report was not saved: sending it to {_listed(failed)} failed.",
            )
        if not dispatched_to:
            logger.error(f"Bug report {payload.title!r} was not saved: no target is configured")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The bug report was not saved: bug reports are not set up on this installation.",
            )

        return BugReportResponse(
            type=payload.type,
            title=payload.title,
            severity=payload.severity,
            reporter_id=reporter_id,
            reporter_email=reporter_email,
            dispatched_to=dispatched_to,
            screenshots_kept=bool(_KEEPS_SCREENSHOTS & set(dispatched_to)) if payload.screenshots else None,
        )

    return router
