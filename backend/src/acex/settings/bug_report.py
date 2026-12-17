"""Where bug reports submitted from the web UI are sent. Each target is off until configured."""

from acex.settings.section import Section
from pydantic import Field, SecretStr


class AdoBugReportSettings(Section, name="bug_report.ado"):
    """Azure DevOps: each report becomes a User Story under a feature."""

    service_pat: SecretStr | None = None
    org: str | None = None
    project: str | None = None
    #: Work item id of the feature the User Stories are created under.
    feature_id: int | None = None
    #: Area the User Stories are placed in, as Azure DevOps writes it (`Project\Team`). Left out, the project's root.
    area_path: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.service_pat and self.org and self.project and self.feature_id)


class SlackBugReportSettings(Section, name="bug_report.slack"):
    """Slack: each report is posted to an incoming webhook."""

    #: The URL carries its own credential, so it is kept secret.
    webhook_url: SecretStr | None = None

    @property
    def configured(self) -> bool:
        return self.webhook_url is not None


class FileBugReportSettings(Section, name="bug_report.file"):
    """Local files: each report is written as JSON, screenshots alongside."""

    dir: str | None = None

    @property
    def configured(self) -> bool:
        return self.dir is not None


class WebhookBugReportSettings(Section, name="bug_report.webhook"):
    """Any system that takes an HTTPS POST: each report is sent to it as JSON."""

    #: The address may carry a credential of its own, so it is kept secret.
    url: SecretStr | None = None
    #: Sent as `Authorization: Bearer <token>` when set.
    token: SecretStr | None = None

    @property
    def configured(self) -> bool:
        return self.url is not None


class BugReportSettings(Section, name="bug_report"):
    #: Whether a report names who sent it, by id and email. Off, a report carries the session id and nothing that names
    #: the reporter.
    include_reporter: bool = True
    ado: AdoBugReportSettings = Field(default_factory=AdoBugReportSettings)
    slack: SlackBugReportSettings = Field(default_factory=SlackBugReportSettings)
    file: FileBugReportSettings = Field(default_factory=FileBugReportSettings)
    webhook: WebhookBugReportSettings = Field(default_factory=WebhookBugReportSettings)
