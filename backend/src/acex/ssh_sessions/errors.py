class SshSessionError(Exception):
    """A session cannot be opened. `status` is the HTTP status to answer with; `headers` go with it."""

    def __init__(self, status: int, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.headers = headers
