from acex_devkit.models.ssh_session import (
    SshSessionAttach,
    SshSessionClose,
    SshSessionCommands,
    SshSessionInfo,
    SshSessionList,
    SshSessionRecorded,
    SshSessionRecords,
)

from acex_client.resources.base import ActionMixin, Resource, action


class SshSessions(Resource, ActionMixin):
    """SSH sessions that end in the session proxy — `/operations/ssh_sessions/*`.

    The proxy takes a session once with `attach`, which gives who it is for, the device and its login. It writes the
    lines that are typed with `record` and says it is over with `close`. A person who reviews reads `query` and
    `commands`. Opening a session is `inventory.node_instances.open_ssh_session`.
    """

    path = "/operations/ssh_sessions"
    response_model = SshSessionInfo  # type: ignore
    list_model = SshSessionInfo  # type: ignore
    create_model = None  # type: ignore
    update_model = None  # type: ignore

    @action("POST", "{session_id}/attach")
    def attach(self, session_id: str) -> SshSessionAttach: ...

    def record(self, session_id: str, payload: SshSessionRecords) -> SshSessionRecorded:
        """Write the lines. The moments are sent as text, which the generic body of an action does not do."""
        data = self.rest.request("POST", f"{self.path}/{session_id}/records", json=payload.model_dump(mode="json"))
        return SshSessionRecorded.model_validate(data)

    @action("POST", "{session_id}/close")
    def close(self, session_id: str, payload: SshSessionClose) -> SshSessionInfo: ...

    @action("GET", "")
    def sessions(
        self, actor: str | None = None, node_id: int | None = None, limit: int = 100, offset: int = 0
    ) -> SshSessionList: ...

    @action("GET", "{session_id}/commands")
    def commands(self, session_id: str, after: int = 0, limit: int = 500) -> SshSessionCommands: ...
