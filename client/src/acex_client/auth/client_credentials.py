from .token_endpoint import TokenEndpointAuth


class ClientCredentialsAuth(TokenEndpointAuth):
    def __init__(self, client_id: str, client_secret: str, issuer_url: str, verify_ssl: bool):
        self._client_secret = client_secret
        super().__init__(client_id, issuer_url, verify_ssl)

    def _client_fields(self) -> dict[str, str]:
        return {"client_id": self._client_id, "client_secret": self._client_secret}


__all__ = ["ClientCredentialsAuth"]
