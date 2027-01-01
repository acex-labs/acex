import builtins
from contextlib import contextmanager, nullcontext

from acex.inventory.uniqueness import DuplicateError
from acex.models.authorship import audit_of, touch
from acex.models.credential import (
    CREDENTIAL_TYPE_FIELDS,
    Credential,
    CredentialField,
    NodeCredential,
    SiteCredential,
    SiteCredentialCreate,
    SiteCredentialResponse,
)
from acex.models.logical_node import LogicalNode
from acex.models.node import Node
from acex_devkit.models.credential import (
    CredentialCreate,
    CredentialFieldResponse,
    CredentialRef,
    CredentialResponse,
    CredentialSecret,
    CredentialUpdate,
    NodeCredentialCreate,
    NodeCredentialResponse,
    _validate_field_enums,
)
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import delete, select


class CredentialManager:
    def __init__(self, db_manager, encryption_key: str | None = None, vault_client=None):
        self.db = db_manager
        if not encryption_key:
            raise RuntimeError("Encryption key required: set ACEX_CREDENTIALS_ENCRYPTION_KEY")
        self._fernet = Fernet(encryption_key.encode() if isinstance(encryption_key, str) else encryption_key)
        self._vault = vault_client

    def _encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def _decrypt(self, ciphertext: str) -> str:
        return self._fernet.decrypt(ciphertext.encode()).decode()

    @contextmanager
    def _session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    # ── Helpers ──────────────────────────────────────────────────

    @staticmethod
    def _holder_of(session, name: str, exclude_id: int | None = None) -> Credential | None:
        """The credential that already has this name, if any."""
        query = select(Credential).where(Credential.name == name)
        if exclude_id is not None:
            query = query.where(Credential.id != exclude_id)
        return session.exec(query).first()

    @staticmethod
    def _duplicate(name: str, existing_id: int) -> DuplicateError:
        return DuplicateError(
            "credential", "name", name, existing_id, f"Credential '{name}' already exists (id {existing_id})."
        )

    @contextmanager
    def _unique_name(self, session, name: str, exclude_id: int | None = None):
        """Around a write that gives a credential this name: 409 if another credential has it. When two requests race
        past the check, the unique index fails the second write, and it is looked up again to tell a duplicate from
        any other integrity error, which propagates."""
        existing = self._holder_of(session, name, exclude_id)
        if existing is not None:
            raise self._duplicate(name, existing.id)
        try:
            yield
        except IntegrityError as exc:
            session.rollback()
            existing = self._holder_of(session, name, exclude_id)
            if existing is None:
                raise
            raise self._duplicate(name, existing.id) from exc

    def _get_type_fields(self, credential_type: str) -> list[tuple]:
        """Returns [(field_name, sensitive), ...] for a credential type."""
        fields = CREDENTIAL_TYPE_FIELDS.get(credential_type)
        if fields is None:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown credential type: {credential_type}. "
                f"Valid types: {', '.join(CREDENTIAL_TYPE_FIELDS.keys())}",
            )
        return fields

    def _validate_fields(self, credential_type: str, fields: dict[str, str]):
        """Validate that only allowed field names are provided, and that
        enum-constrained field values are valid."""
        type_fields = self._get_type_fields(credential_type)
        allowed = {name for name, _ in type_fields}
        unknown = set(fields.keys()) - allowed
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown fields for type '{credential_type}': {', '.join(unknown)}. "
                f"Allowed: {', '.join(allowed)}",
            )
        try:
            _validate_field_enums(credential_type, fields)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    def _build_response(self, cred: Credential, fields: list[CredentialField]) -> CredentialResponse:
        return CredentialResponse(
            id=cred.id,
            name=cred.name,
            credential_type=cred.credential_type,
            source=cred.source,
            vault_path=cred.vault_path,
            **audit_of(cred),
            fields=[
                CredentialFieldResponse(
                    field_name=f.field_name,
                    field_value=self._decrypt(f.field_value) if not f.sensitive else None,
                    sensitive=f.sensitive,
                )
                for f in fields
            ],
        )

    def _remove_credential_link(self, session, model, filters: list) -> None:
        deleted = session.exec(delete(model).where(*filters)).rowcount
        if not deleted:
            raise HTTPException(status_code=404, detail="Assignment not found")
        session.commit()

    def _save_fields(
        self, session, credential_id: int, credential_type: str, fields: dict[str, str]
    ) -> list[CredentialField]:
        """Save fields based on type definition. Sensitivity is derived from the type."""
        type_fields = self._get_type_fields(credential_type)

        db_fields = []
        for name, sensitive in type_fields:
            value = fields.get(name, "")
            field = CredentialField(
                credential_id=credential_id,
                field_name=name,
                field_value=self._encrypt(value) if value else self._encrypt(""),
                sensitive=sensitive,
            )
            session.add(field)
            db_fields.append(field)
        return db_fields

    # ── CRUD ─────────────────────────────────────────────────────

    def create(self, payload: CredentialCreate) -> CredentialResponse:
        self._get_type_fields(payload.credential_type)  # validate type exists

        with self._session() as session, self._unique_name(session, payload.name):
            cred = Credential(
                name=payload.name,
                credential_type=payload.credential_type,
                source=payload.source,
                vault_path=payload.vault_path,
            )
            session.add(cred)
            session.flush()

            db_fields = []
            if payload.source != "vault":
                self._validate_fields(payload.credential_type, payload.fields)
                db_fields = self._save_fields(session, cred.id, cred.credential_type, payload.fields)

            session.commit()
            session.refresh(cred)
            return self._build_response(cred, db_fields)

    def query(self, name: str | None = None) -> list[CredentialResponse]:
        with self._session() as session:
            query = select(Credential)
            if name:
                query = query.where(Credential.name.ilike(f"{name}%"))
            creds = session.exec(query.order_by(Credential.name)).all()

            result = []
            for cred in creds:
                fields = session.exec(select(CredentialField).where(CredentialField.credential_id == cred.id)).all()
                result.append(self._build_response(cred, fields))
            return result

    def get(self, id: int) -> CredentialResponse:
        with self._session() as session:
            cred = session.get(Credential, id)
            if not cred:
                raise HTTPException(status_code=404, detail="Credential not found")
            fields = session.exec(select(CredentialField).where(CredentialField.credential_id == cred.id)).all()
            return self._build_response(cred, fields)

    def update(self, id: int, payload: CredentialUpdate) -> CredentialResponse:
        with self._session() as session:
            cred = session.get(Credential, id)
            if not cred:
                raise HTTPException(status_code=404, detail="Credential not found")
            renamed = payload.name is not None and payload.name != cred.name
            with self._unique_name(session, payload.name, exclude_id=id) if renamed else nullcontext():
                return self._update(session, cred, payload)

    def _update(self, session, cred: Credential, payload: CredentialUpdate) -> CredentialResponse:
        if payload.name is not None:
            cred.name = payload.name
        if payload.source is not None:
            cred.source = payload.source
        if payload.vault_path is not None:
            cred.vault_path = payload.vault_path

        if payload.fields is not None:
            self._validate_fields(cred.credential_type, payload.fields)
            # The secrets are rows of their own and cannot be compared (they are stored encrypted), so sending
            # them is the edit. Only the row of the credential says who changed it.
            touch(session, cred)
            session.exec(delete(CredentialField).where(CredentialField.credential_id == cred.id))
            db_fields = self._save_fields(session, cred.id, cred.credential_type, payload.fields)
        else:
            db_fields = session.exec(select(CredentialField).where(CredentialField.credential_id == cred.id)).all()

        session.commit()
        session.refresh(cred)
        return self._build_response(cred, db_fields)

    def delete(self, id: int) -> None:
        with self._session() as session:
            cred = session.get(Credential, id)
            if not cred:
                raise HTTPException(status_code=404, detail="Credential not found")
            session.exec(delete(CredentialField).where(CredentialField.credential_id == cred.id))
            session.exec(delete(NodeCredential).where(NodeCredential.credential_id == cred.id))
            session.exec(delete(SiteCredential).where(SiteCredential.credential_id == cred.id))
            session.delete(cred)
            session.commit()

    def get_secret(self, id: int) -> CredentialSecret:
        with self._session() as session:
            cred = session.get(Credential, id)
            if not cred:
                raise HTTPException(status_code=404, detail="Credential not found")

            if cred.source == "vault":
                return self._get_vault_secret(cred)

            fields = session.exec(select(CredentialField).where(CredentialField.credential_id == cred.id)).all()

            return CredentialSecret(
                id=cred.id,
                credential_type=cred.credential_type,
                fields={f.field_name: self._decrypt(f.field_value) for f in fields},
            )

    def _get_vault_secret(self, cred: Credential) -> CredentialSecret:
        if not self._vault:
            raise HTTPException(
                status_code=501, detail="Vault not configured. Call ae.set_vault() before create_app()."
            )
        if not cred.vault_path:
            raise HTTPException(status_code=400, detail=f"Credential '{cred.name}' has source=vault but no vault_path")

        try:
            vault_data = self._vault.read_secret(cred.vault_path)
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"Vault unreachable: {e}") from e

        # Filter to only the fields defined for this credential type
        type_fields = self._get_type_fields(cred.credential_type)
        allowed = {name for name, _ in type_fields}
        fields = {k: v for k, v in vault_data.items() if k in allowed}

        return CredentialSecret(
            id=cred.id,
            credential_type=cred.credential_type,
            fields=fields,
        )

    # ── Node ↔ Credential mapping ────────────────────────────────

    def assign_to_node(self, node_id: int, payload: NodeCredentialCreate) -> NodeCredentialResponse:
        with self._session() as session:
            cred = session.get(Credential, payload.credential_id)
            if not cred:
                raise HTTPException(status_code=404, detail="Credential not found")

            existing = session.exec(
                select(NodeCredential).where(
                    NodeCredential.node_id == node_id,
                    NodeCredential.credential_id == payload.credential_id,
                )
            ).first()
            if existing:
                raise HTTPException(status_code=409, detail="Credential already assigned to this node")

            link = NodeCredential(node_id=node_id, credential_id=payload.credential_id)
            session.add(link)
            session.commit()
            session.refresh(link)
            return NodeCredentialResponse(
                id=link.id,
                node_id=link.node_id,
                credential_id=link.credential_id,
                credential_name=cred.name,
                credential_type=cred.credential_type,
            )

    def list_node_credentials(self, node_id: int) -> builtins.list[NodeCredentialResponse]:
        with self._session() as session:
            links = session.exec(select(NodeCredential).where(NodeCredential.node_id == node_id)).all()
            result = []
            for link in links:
                cred = session.get(Credential, link.credential_id)
                result.append(
                    NodeCredentialResponse(
                        id=link.id,
                        node_id=link.node_id,
                        credential_id=link.credential_id,
                        credential_name=cred.name if cred else None,
                        credential_type=cred.credential_type if cred else None,
                    )
                )
            return result

    def node_credential_refs(self, node_id: int) -> builtins.list[CredentialRef]:
        with self._session() as session:
            creds = session.exec(
                select(Credential)
                .join(NodeCredential, NodeCredential.credential_id == Credential.id)
                .where(NodeCredential.node_id == node_id)
            ).all()
            return [CredentialRef(id=c.id, name=c.name, credential_type=c.credential_type) for c in creds]

    def remove_node_credential(self, node_id: int, credential_id: int) -> None:
        with self._session() as session:
            self._remove_credential_link(
                session,
                NodeCredential,
                [
                    NodeCredential.node_id == node_id,
                    NodeCredential.credential_id == credential_id,
                ],
            )

    def get_node_credentials_for_manifest(self, node_ids: builtins.list[int]) -> dict:
        """Returns {node_id: {credential_type: credential_id}} for manifest generation."""
        with self._session() as session:
            links = session.exec(select(NodeCredential).where(NodeCredential.node_id.in_(node_ids))).all()
            result = {}
            for link in links:
                cred = session.get(Credential, link.credential_id)
                if cred:
                    result.setdefault(link.node_id, {})[cred.credential_type] = link.credential_id
            return result

    # ── Site ↔ Credential mapping ────────────────────────────────

    def assign_to_site(self, site_name: str, payload: SiteCredentialCreate) -> SiteCredentialResponse:
        with self._session() as session:
            cred = session.get(Credential, payload.credential_id)
            if not cred:
                raise HTTPException(status_code=404, detail="Credential not found")

            existing = session.exec(
                select(SiteCredential).where(
                    SiteCredential.site_name == site_name,
                    SiteCredential.credential_id == payload.credential_id,
                )
            ).first()
            if existing:
                raise HTTPException(status_code=409, detail="Credential already assigned to this site")

            link = SiteCredential(site_name=site_name, credential_id=payload.credential_id)
            session.add(link)
            session.commit()
            session.refresh(link)
            return SiteCredentialResponse(
                id=link.id,
                site_name=link.site_name,
                credential_id=link.credential_id,
                credential_name=cred.name,
                credential_type=cred.credential_type,
            )

    def list_site_credentials(self, site_name: str) -> builtins.list[SiteCredentialResponse]:
        with self._session() as session:
            links = session.exec(select(SiteCredential).where(SiteCredential.site_name == site_name)).all()
            result = []
            for link in links:
                cred = session.get(Credential, link.credential_id)
                result.append(
                    SiteCredentialResponse(
                        id=link.id,
                        site_name=link.site_name,
                        credential_id=link.credential_id,
                        credential_name=cred.name if cred else None,
                        credential_type=cred.credential_type if cred else None,
                    )
                )
            return result

    def remove_site_credential(self, site_name: str, credential_id: int) -> None:
        with self._session() as session:
            self._remove_credential_link(
                session,
                SiteCredential,
                [
                    SiteCredential.site_name == site_name,
                    SiteCredential.credential_id == credential_id,
                ],
            )

    def get_node_community(self, node_id: int) -> str | None:
        """Return the SNMP community string assigned to a node, or None if not set."""
        with self._session() as session:
            link = session.exec(
                select(NodeCredential)
                .where(NodeCredential.node_id == node_id)
                .join(Credential, Credential.id == NodeCredential.credential_id)
                .where(Credential.credential_type == "snmp_community")
            ).first()
            if link is None:
                return None
            secret = self.get_secret(link.credential_id)
            return secret.fields.get("community")

    def get_site_community(self, site_name: str) -> str:
        """Return the SNMP community string assigned to a site, or 'public' if none."""
        with self._session() as session:
            link = session.exec(
                select(SiteCredential)
                .where(SiteCredential.site_name == site_name)
                .join(Credential, Credential.id == SiteCredential.credential_id)
                .where(Credential.credential_type == "snmp_community")
            ).first()
            if link is None:
                return "public"
            secret = self.get_secret(link.credential_id)
            return secret.fields.get("community", "public")

    def resolve_snmp_community_source(self, node_id: int, site: str | None = None) -> str:
        """Return which source resolves the SNMP community for a node: 'node', 'site', or 'default'.

        Checks for assignment only — never decrypts or returns the secret value.
        """
        with self._session() as session:
            node_link = session.exec(
                select(NodeCredential)
                .where(NodeCredential.node_id == node_id)
                .join(Credential, Credential.id == NodeCredential.credential_id)
                .where(Credential.credential_type == "snmp_community")
            ).first()
            if node_link is not None:
                return "node"

            if site is not None:
                site_link = session.exec(
                    select(SiteCredential)
                    .where(SiteCredential.site_name == site)
                    .join(Credential, Credential.id == SiteCredential.credential_id)
                    .where(Credential.credential_type == "snmp_community")
                ).first()
                if site_link is not None:
                    return "site"

            return "default"

    def get_snmp_resolution(self, node_id: int) -> dict:
        """Return {node_id, source} where source is 'node', 'site', or 'default'."""
        with self._session() as session:
            node = session.get(Node, node_id)
            if not node:
                raise HTTPException(status_code=404, detail="Node not found")
            ln = session.get(LogicalNode, node.logical_node_id)
            site = ln.site if ln else None

        source = self.resolve_snmp_community_source(node_id, site)
        return {"node_id": node_id, "source": source}
