from typing import Literal

from pydantic import BaseModel, Field


class BugReportCreate(BaseModel):
    type: Literal["bug", "feature_request"] = "bug"
    title: str = Field(min_length=5, max_length=200)
    description: str = Field(min_length=10, max_length=5000)
    severity: Literal["low", "medium", "high", "critical"]
    steps: str | None = Field(default=None, max_length=2000)
    page_url: str | None = None
    screenshots: list[str] | None = Field(default=None, max_length=3)


class BugReportResponse(BaseModel):
    type: str = "bug"
    title: str
    severity: str
    reporter_id: str | None = None
    reporter_email: str | None = None
    dispatched_to: list[str] = []
    #: Whether a target that keeps screenshots took the report. Empty when the report had none.
    screenshots_kept: bool | None = None
