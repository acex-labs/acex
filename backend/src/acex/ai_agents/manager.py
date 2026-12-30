"""AI agents: who they are, which models they think with, and the client they act in ACEX as.

An agent's identity is a client of the identity provider. Its secret is an `oauth_client` credential that the agent
owns: made with it, renamed with it and deleted with it. What the agent may do is the client's roles, which the
identity provider gives; checking the identity shows them and changes nothing.
"""

import asyncio
import builtins
import logging
from contextlib import contextmanager
from datetime import UTC, datetime

import httpx
from acex.api import auth
from acex.models.ai_agent import AIAgent, AIAgentDestination, AIAgentLevel
from acex.models.authorship import dump_with_audit, touch
from acex.models.notification import NotificationDestination
from acex.settings.ai_ops import AIOpsSettings
from acex_devkit.models.ai_agent import (
    AIAgentCreate,
    AIAgentModel,
    AIAgentResponse,
    AIAgentUpdate,
    AIAgentVerification,
)
from acex_devkit.models.ai_agent import (
    AIAgentDestination as AIAgentDestinationSchema,
)
from acex_devkit.models.credential import CredentialCreate, CredentialUpdate
from jose import JWTError
from sqlmodel import select

logger = logging.getLogger(__name__)


class AIAgentNotFound(LookupError):
    pass


class AIAgentConflict(ValueError):
    """Another agent has the name or the client id."""


class AIAgentInvalid(ValueError):
    """The agent names a provider that is not configured, or a notification destination that does not exist."""


class AIAgentManager:
    CREDENTIAL_TYPE = "oauth_client"
    TIMEOUT = 10.0
    #: Fields an update sent as null leaves as they are; the limits are cleared by null instead.
    REQUIRED = ("name", "description", "enabled", "system_prompt", "models", "client_id")

    def __init__(self, db, credentials, ai_ops: AIOpsSettings, transport: httpx.AsyncBaseTransport | None = None):
        self.db = db
        self.credentials = credentials
        self.ai_ops = ai_ops
        #: How the identity provider is reached; the network unless a test gives another.
        self.transport = transport

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    def list(self) -> list[AIAgentResponse]:
        with self.session() as session:
            rows = session.exec(select(AIAgent).order_by(AIAgent.name)).all()
            ids = [row.id for row in rows]
            chains, destinations = self.chains(session, ids), self.destinations(session, ids)
            return [self.response(row, chains[row.id], destinations[row.id]) for row in rows]

    def get(self, id: int) -> AIAgentResponse:
        with self.session() as session:
            return self.full_response(session, self.row(session, id))

    def create(self, payload: AIAgentCreate) -> AIAgentResponse:
        self.check_models(payload.models)
        with self.session() as session:
            self.check_destinations(session, payload.destinations)
            self.check_free(session, payload.name, payload.client_id)
            credential = self.credentials.create(
                CredentialCreate(
                    name=self.credential_name(payload.name),
                    credential_type=self.CREDENTIAL_TYPE,
                    fields={"client_id": payload.client_id, "client_secret": payload.client_secret},
                )
            )
            row = AIAgent(
                **payload.model_dump(mode="json", exclude={"client_secret", "models", "destinations"}),
                credential_id=credential.id,
            )
            session.add(row)
            session.flush()
            self.keep_chain(session, row.id, payload.models)
            self.keep_destinations(session, row.id, payload.destinations)
            session.commit()
            session.refresh(row)
            return self.full_response(session, row)

    def update(self, id: int, payload: AIAgentUpdate) -> AIAgentResponse:
        sent = payload.model_dump(mode="json", exclude_unset=True)
        secret = sent.pop("client_secret", None)
        changes = {key: value for key, value in sent.items() if value is not None or key not in self.REQUIRED}
        models = changes.pop("models", None)
        destinations = changes.pop("destinations", None)
        if models is not None:
            self.check_models(payload.models)
        with self.session() as session:
            row = self.row(session, id)
            if destinations is not None:
                self.check_destinations(session, payload.destinations)
            self.check_free(session, changes.get("name", row.name), changes.get("client_id", row.client_id), but=id)
            if "system_prompt" in changes and changes["system_prompt"] != row.system_prompt:
                row.revision += 1
            identity_changed = secret is not None or changes.get("client_id", row.client_id) != row.client_id
            renamed = changes.get("name", row.name) != row.name
            for key, value in changes.items():
                setattr(row, key, value)
            if identity_changed:
                row.verified_at, row.verification_error = None, None
            if identity_changed or renamed:
                row.credential_id = self.save_credential(row, secret)
            if models is not None and payload.models != self.chain(session, id):
                self.keep_chain(session, id, payload.models)
                touch(session, row)
            if destinations is not None and payload.destinations != self.destinations(session, [id])[id]:
                self.keep_destinations(session, id, payload.destinations)
                touch(session, row)
            session.add(row)
            session.commit()
            session.refresh(row)
            return self.full_response(session, row)

    def delete(self, id: int) -> None:
        with self.session() as session:
            row = self.row(session, id)
            credential_id = row.credential_id
            self.keep_chain(session, id, [])
            self.keep_destinations(session, id, [])
            session.delete(row)
            session.commit()
        if credential_id is not None:
            try:
                self.credentials.delete(credential_id)
            except Exception as exc:  # the agent is gone either way; a credential left behind is only clutter
                logger.warning(f"[AI agents] could not delete credential {credential_id} of agent {id}: {exc}")

    async def verify(self, id: int) -> AIAgentVerification:
        """Log in as the agent and check the token as the API would check it: the agent's identity works when the
        identity provider gives it a token that the API accepts and that names the agent's client."""
        with self.session() as session:
            row = self.row(session, id)
            client_id, credential_id = row.client_id, row.credential_id
        now = datetime.now(UTC)
        try:
            _, claims, expires_in = await self.log_in(client_id, credential_id)
            result = AIAgentVerification(
                ok=True,
                verified_at=now,
                azp=claims.get("azp"),
                roles=sorted(auth.roles_of(claims)),
                permissions=sorted(auth.permissions_of(claims)),
                expires_in=expires_in,
            )
        except IdentityError as exc:
            result = AIAgentVerification(ok=False, verified_at=now, error=str(exc), azp=exc.azp)
        with self.session() as session:
            row = self.row(session, id)
            row.verified_at = now if result.ok else None
            row.verification_error = result.error
            session.add(row)
            session.commit()
        return result

    async def token(self, id: int) -> str:
        """An access token of the agent's own, to act in ACE-X as the agent. Raises IdentityError when it cannot log
        in."""
        with self.session() as session:
            row = self.row(session, id)
            client_id, credential_id = row.client_id, row.credential_id
        token, _, _ = await self.log_in(client_id, credential_id)
        return token

    async def log_in(self, client_id: str, credential_id: int | None) -> tuple[str, dict, int | None]:
        """A token the agent gets with its client credentials, its claims, and how long it lasts."""
        if auth.OIDC_ISSUER_URL is None:
            raise IdentityError("No identity provider is configured, so the agent has no identity to check.")
        if credential_id is None:
            raise IdentityError("The agent has no secret: set its client secret.")
        secret = self.credentials.get_secret(credential_id).fields.get("client_secret")
        if not secret:
            raise IdentityError(f"Credential {credential_id} holds no client secret: set the agent's client secret.")
        try:
            endpoint = await asyncio.to_thread(auth.token_endpoint)
            async with httpx.AsyncClient(
                verify=auth.verifies_ssl(), timeout=self.TIMEOUT, transport=self.transport
            ) as client:
                response = await client.post(
                    endpoint, data={"grant_type": "client_credentials"}, auth=(client_id, secret)
                )
        except (httpx.HTTPError, OSError, RuntimeError) as exc:
            raise IdentityError(f"The identity provider could not be reached: {exc}") from exc
        if response.status_code != 200:
            raise IdentityError(f"The identity provider refused the agent's client: {self.reason_of(response)}")
        body = response.json()
        try:
            claims = auth.claims_of(body["access_token"])
        except JWTError as exc:
            raise IdentityError(f"The identity provider gave the agent a token that the API refuses: {exc}") from exc
        if claims.get("azp") != client_id:
            raise IdentityError(
                f"The token was issued to {claims.get('azp')!r}, not to the agent's client {client_id!r}.",
                azp=claims.get("azp"),
            )
        return body["access_token"], claims, body.get("expires_in")

    def check_models(self, models: builtins.list[AIAgentModel]) -> None:
        unknown = sorted({level.provider for level in models} - set(self.ai_ops.providers))
        if unknown:
            configured = ", ".join(sorted(self.ai_ops.providers)) or "none"
            raise AIAgentInvalid(f"No AI provider named {', '.join(unknown)}. The providers are: {configured}.")

    @staticmethod
    def chains(session, ids: builtins.list[int]) -> dict[int, builtins.list[AIAgentModel]]:
        """The chains of models of the agents `ids`, each in the order its levels are tried."""
        chains: dict[int, builtins.list[AIAgentModel]] = {id: [] for id in ids}
        levels = session.exec(
            select(AIAgentLevel)
            .where(AIAgentLevel.agent_id.in_(ids))
            .order_by(AIAgentLevel.agent_id, AIAgentLevel.position)
        ).all()
        for level in levels:
            chains[level.agent_id].append(
                AIAgentModel(provider=level.provider, model=level.model, reasoning_effort=level.reasoning_effort)
            )
        return chains

    @classmethod
    def chain(cls, session, id: int) -> builtins.list[AIAgentModel]:
        """The chain of models of the agent `id`; empty when it has none of its own."""
        return cls.chains(session, [id])[id]

    @staticmethod
    def keep_chain(session, id: int, models: builtins.list[AIAgentModel]) -> None:
        """Make `models` the chain of the agent `id`, in their order."""
        for level in session.exec(select(AIAgentLevel).where(AIAgentLevel.agent_id == id)).all():
            session.delete(level)
        session.flush()
        for position, level in enumerate(models):
            session.add(AIAgentLevel(agent_id=id, position=position, **level.model_dump()))

    @staticmethod
    def destinations(session, ids: builtins.list[int]) -> dict[int, builtins.list[AIAgentDestinationSchema]]:
        """Where the reports of the agents `ids` go, each by destination id."""
        found: dict[int, builtins.list[AIAgentDestinationSchema]] = {id: [] for id in ids}
        query = (
            select(AIAgentDestination)
            .where(AIAgentDestination.agent_id.in_(ids))
            .order_by(AIAgentDestination.agent_id, AIAgentDestination.destination_id)
        )
        for row in session.exec(query).all():
            found[row.agent_id].append(
                AIAgentDestinationSchema(destination_id=row.destination_id, min_severity=row.min_severity)
            )
        return found

    @staticmethod
    def keep_destinations(session, id: int, destinations: builtins.list[AIAgentDestinationSchema]) -> None:
        """Make `destinations` where the reports of the agent `id` go."""
        for row in session.exec(select(AIAgentDestination).where(AIAgentDestination.agent_id == id)).all():
            session.delete(row)
        session.flush()
        for destination in {d.destination_id: d for d in destinations}.values():
            session.add(
                AIAgentDestination(
                    agent_id=id, destination_id=destination.destination_id, min_severity=destination.min_severity
                )
            )

    @staticmethod
    def check_destinations(session, destinations: builtins.list[AIAgentDestinationSchema]) -> None:
        ids = {d.destination_id for d in destinations}
        if not ids:
            return
        query = select(NotificationDestination.id).where(NotificationDestination.id.in_(ids))
        missing = sorted(ids - set(session.exec(query).all()))
        if missing:
            raise AIAgentInvalid(f"No notification destination with id {', '.join(map(str, missing))}.")

    @staticmethod
    def check_free(session, name: str, client_id: str, but: int | None = None) -> None:
        for column, value, what in ((AIAgent.name, name, "name"), (AIAgent.client_id, client_id, "client id")):
            other = session.exec(select(AIAgent).where(column == value)).first()
            if other is not None and other.id != but:
                raise AIAgentConflict(f"The agent {other.name!r} already has the {what} {value!r}.")

    def save_credential(self, row: AIAgent, secret: str | None) -> int | None:
        """The credential of `row` brought up to date with its name, client id and, when sent, a new secret."""
        if row.credential_id is None:
            if secret is None:
                return None
            return self.credentials.create(
                CredentialCreate(
                    name=self.credential_name(row.name),
                    credential_type=self.CREDENTIAL_TYPE,
                    fields={"client_id": row.client_id, "client_secret": secret},
                )
            ).id
        if secret is None:
            secret = self.credentials.get_secret(row.credential_id).fields.get("client_secret", "")
        self.credentials.update(
            row.credential_id,
            CredentialUpdate(
                name=self.credential_name(row.name), fields={"client_id": row.client_id, "client_secret": secret}
            ),
        )
        return row.credential_id

    @staticmethod
    def credential_name(name: str) -> str:
        return f"ai-agent-{name}"

    @staticmethod
    def row(session, id: int) -> AIAgent:
        row = session.get(AIAgent, id)
        if row is None:
            raise AIAgentNotFound(f"No AI agent with id {id}.")
        return row

    def full_response(self, session, row: AIAgent) -> AIAgentResponse:
        return self.response(row, self.chain(session, row.id), self.destinations(session, [row.id])[row.id])

    @staticmethod
    def response(
        row: AIAgent,
        models: builtins.list[AIAgentModel],
        destinations: builtins.list[AIAgentDestinationSchema],
    ) -> AIAgentResponse:
        return AIAgentResponse.model_validate({**dump_with_audit(row), "models": models, "destinations": destinations})

    @staticmethod
    def reason_of(response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            return response.text[:200] or f"HTTP {response.status_code}"
        return body.get("error_description") or body.get("error") or f"HTTP {response.status_code}"


class IdentityError(Exception):
    """Why an agent could not log in, or got a token the API would not accept."""

    def __init__(self, message: str, azp: str | None = None):
        super().__init__(message)
        self.azp = azp
