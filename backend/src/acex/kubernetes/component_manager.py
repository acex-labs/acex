"""Tracked Kubernetes components, match selectors and golden version policies."""

from datetime import UTC, datetime
from fnmatch import fnmatchcase
from importlib.resources import files
from urllib.parse import urlparse

import yaml
from acex.models.kubernetes import (
    KubernetesCluster,
    KubernetesComponent,
    KubernetesComponentPolicy,
    KubernetesContainer,
    KubernetesVersionCheck,
    KubernetesWorkload,
)
from acex_devkit.models.kubernetes import (
    KubernetesComponentCreate,
    KubernetesComponentPolicyCreate,
    KubernetesComponentPolicyResponse,
    KubernetesComponentPolicyUpdate,
    KubernetesComponentResponse,
    KubernetesComponentSuggestion,
    KubernetesComponentUpdate,
)
from fastapi import HTTPException
from sqlalchemy import delete
from sqlmodel import select

_SELECTOR_KEYS = {"namespace", "kind", "name", "container", "image_repository", "helm_chart", "helm_release"}
_VERSION_FIELDS = {"image_tag", "helm_chart", "cluster_version"}


def _catalog() -> dict[str, dict]:
    path = files("acex.kubernetes").joinpath("sources.yaml")
    entries = yaml.safe_load(path.read_text()) or []
    return {entry["name"]: entry for entry in entries}


def _validate_component(
    *,
    name: str,
    match: dict[str, str | bool],
    version_from: str,
    source_type: str,
    source_ref: dict[str, str],
) -> None:
    if not name.strip():
        raise HTTPException(status_code=422, detail="Component name cannot be empty")
    if version_from not in _VERSION_FIELDS and not version_from.startswith("label:"):
        raise HTTPException(status_code=422, detail=f"Unsupported version_from value: {version_from}")
    unknown = set(match) - _SELECTOR_KEYS - {"cluster_version"}
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown match selector keys: {sorted(unknown)}")
    if any(not isinstance(value, str) for key, value in match.items() if key != "cluster_version"):
        raise HTTPException(status_code=422, detail="Match selector values must be strings")
    if "cluster_version" in match and match["cluster_version"] is not True:
        raise HTTPException(status_code=422, detail="cluster_version must be true when present")
    if source_type not in {"github_releases", "endoflife", "helm_index", "none"}:
        raise HTTPException(status_code=422, detail=f"Unsupported version source: {source_type}")
    if source_type == "none" and source_ref:
        raise HTTPException(status_code=422, detail="source_ref must be empty when source_type is none")
    required = {
        "github_releases": {"repo"},
        "endoflife": {"product"},
        "helm_index": {"repo_url", "chart"},
    }.get(source_type, set())
    if missing := required - source_ref.keys():
        raise HTTPException(status_code=422, detail=f"{source_type} source_ref is missing: {sorted(missing)}")
    if source_type == "helm_index":
        parsed = urlparse(source_ref["repo_url"])
        if parsed.scheme != "https" or not parsed.netloc:
            raise HTTPException(status_code=422, detail="Helm repository URLs must use HTTPS and include a host")
    if version_from.startswith("label:") and not version_from.removeprefix("label:"):
        raise HTTPException(status_code=422, detail="label-based version_from needs a label key")


def matches_workload(
    selector: dict[str, str | bool],
    workload: KubernetesWorkload,
    containers: list[KubernetesContainer],
) -> bool:
    """Whether every selector key matches this workload and, where specified, one of its containers."""
    if selector.get("cluster_version"):
        return False
    fields = {
        "namespace": workload.namespace,
        "kind": workload.kind,
        "name": workload.name,
        "helm_chart": workload.helm_chart,
        "helm_release": workload.helm_release,
    }
    for key, actual in fields.items():
        expected = selector.get(key)
        if expected is not None and (actual is None or not _matches_value(key, str(expected), actual)):
            return False

    container_name = selector.get("container")
    repository = selector.get("image_repository")
    if container_name is None and repository is None:
        return True
    return any(
        (container_name is None or container.name == container_name)
        and (repository is None or _matches_value("image_repository", str(repository), container.image_repository))
        for container in containers
    )


def _matches_value(key: str, expected: str, actual: str) -> bool:
    if key in {"name", "image_repository"} and "*" in expected:
        return fnmatchcase(actual, expected)
    return expected == actual


class KubernetesComponentManager:
    def __init__(self, db_manager):
        self.db = db_manager

    def ensure_builtin(self) -> KubernetesComponent:
        """Create the control-plane version component on demand, after migrations have run."""
        session = next(self.db.get_session())
        try:
            row = session.exec(select(KubernetesComponent).where(KubernetesComponent.name == "kubernetes")).first()
            if row is not None:
                return row
            row = KubernetesComponent(
                name="kubernetes",
                category="platform",
                match={"cluster_version": True},
                version_from="cluster_version",
                source_type="endoflife",
                source_ref={"product": "kubernetes"},
                include_prereleases=False,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return row
        finally:
            session.close()

    def query(self) -> list[KubernetesComponentResponse]:
        self.ensure_builtin()
        session = next(self.db.get_session())
        try:
            rows = session.exec(select(KubernetesComponent).order_by(KubernetesComponent.id)).all()
            return [self._response(row) for row in rows]
        finally:
            session.close()

    def get(self, component_id: int) -> KubernetesComponentResponse:
        session = next(self.db.get_session())
        try:
            return self._response(self._component(session, component_id))
        finally:
            session.close()

    def create(self, payload: KubernetesComponentCreate) -> KubernetesComponentResponse:
        self.ensure_builtin()
        session = next(self.db.get_session())
        try:
            values = payload.model_dump(exclude={"from_workload_id"}, mode="json")
            catalog = _catalog().get(payload.name)
            if catalog:
                if "source_type" not in payload.model_fields_set:
                    values["source_type"] = catalog["source_type"]
                if "source_ref" not in payload.model_fields_set:
                    values["source_ref"] = (
                        catalog.get("source_ref", {}) if values["source_type"] != "none" else {}
                    )
                if "category" not in payload.model_fields_set:
                    values["category"] = catalog["category"]
                if "version_from" not in payload.model_fields_set:
                    values["version_from"] = catalog["version_from"]
                if not payload.match and "match" not in payload.model_fields_set:
                    values["match"] = catalog["match"]
            if payload.from_workload_id is not None:
                workload = session.get(KubernetesWorkload, payload.from_workload_id)
                if workload is None:
                    raise HTTPException(status_code=404, detail=f"No Kubernetes workload {payload.from_workload_id}")
                values["match"] = {
                    **self._workload_selector(session, workload),
                    **values["match"],
                }
            _validate_component(
                name=values["name"],
                match=values["match"],
                version_from=values["version_from"],
                source_type=values["source_type"],
                source_ref=values["source_ref"],
            )
            row = KubernetesComponent(**values)
            session.add(row)
            session.commit()
            session.refresh(row)
            return self._response(row)
        finally:
            session.close()

    def update(self, component_id: int, payload: KubernetesComponentUpdate) -> KubernetesComponentResponse:
        session = next(self.db.get_session())
        try:
            row = self._component(session, component_id)
            if row.name == "kubernetes":
                raise HTTPException(status_code=409, detail="The built-in Kubernetes component cannot be changed")
            for name in payload.model_fields_set:
                value = getattr(payload, name)
                if value is None:
                    raise HTTPException(status_code=422, detail=f"{name} cannot be null")
                setattr(row, name, value)
            _validate_component(
                name=row.name,
                match=row.match,
                version_from=row.version_from,
                source_type=row.source_type,
                source_ref=row.source_ref,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return self._response(row)
        finally:
            session.close()

    def delete(self, component_id: int) -> None:
        session = next(self.db.get_session())
        try:
            component = self._component(session, component_id)
            if component.name == "kubernetes":
                raise HTTPException(status_code=409, detail="The built-in Kubernetes component cannot be deleted")
            session.exec(
                delete(KubernetesComponentPolicy).where(KubernetesComponentPolicy.component_id == component_id)
            )
            session.exec(delete(KubernetesVersionCheck).where(KubernetesVersionCheck.component_id == component_id))
            session.delete(component)
            session.commit()
        finally:
            session.close()

    def suggestions(self) -> list[KubernetesComponentSuggestion]:
        self.ensure_builtin()
        session = next(self.db.get_session())
        try:
            tracked_names = set(session.exec(select(KubernetesComponent.name)).all())
            catalog = _catalog()
            suggestions = []
            workloads = session.exec(select(KubernetesWorkload)).all()
            containers_by_workload = {
                workload.id: session.exec(
                    select(KubernetesContainer).where(KubernetesContainer.workload_id == workload.id)
                ).all()
                for workload in workloads
            }
            for name, entry in catalog.items():
                if name in tracked_names:
                    continue
                if any(
                    matches_workload(entry["match"], workload, containers_by_workload[workload.id])
                    for workload in workloads
                ):
                    suggestions.append(KubernetesComponentSuggestion.model_validate(entry))
            return suggestions
        finally:
            session.close()

    def matching_component(self, session, workload: KubernetesWorkload) -> KubernetesComponent | None:
        containers = session.exec(
            select(KubernetesContainer).where(KubernetesContainer.workload_id == workload.id)
        ).all()
        components = session.exec(select(KubernetesComponent).order_by(KubernetesComponent.id)).all()
        return next(
            (row for row in components if matches_workload(row.match, workload, containers)),
            None,
        )

    def policies(self, component_id: int) -> list[KubernetesComponentPolicyResponse]:
        session = next(self.db.get_session())
        try:
            self._component(session, component_id)
            rows = session.exec(
                select(KubernetesComponentPolicy)
                .where(KubernetesComponentPolicy.component_id == component_id)
                .order_by(KubernetesComponentPolicy.cluster_id, KubernetesComponentPolicy.id)
            ).all()
            return [KubernetesComponentPolicyResponse.model_validate(row) for row in rows]
        finally:
            session.close()

    def create_policy(
        self, component_id: int, payload: KubernetesComponentPolicyCreate, *, updated_by: str
    ) -> KubernetesComponentPolicyResponse:
        session = next(self.db.get_session())
        try:
            self._component(session, component_id)
            self._check_cluster(session, payload.cluster_id)
            row = KubernetesComponentPolicy(component_id=component_id, **payload.model_dump())
            return self._save_policy(session, row, updated_by)
        finally:
            session.close()

    def update_policy(
        self, component_id: int, policy_id: int, payload: KubernetesComponentPolicyUpdate, *, updated_by: str
    ) -> KubernetesComponentPolicyResponse:
        session = next(self.db.get_session())
        try:
            self._component(session, component_id)
            row = session.get(KubernetesComponentPolicy, policy_id)
            if row is None or row.component_id != component_id:
                raise HTTPException(status_code=404, detail=f"No Kubernetes component policy {policy_id}")
            if "cluster_id" in payload.model_fields_set:
                row.cluster_id = payload.cluster_id
            if "version" in payload.model_fields_set:
                if payload.version is None:
                    raise HTTPException(status_code=422, detail="version cannot be null")
                row.version = payload.version
            if "golden" in payload.model_fields_set:
                if payload.golden is None:
                    raise HTTPException(status_code=422, detail="golden cannot be null")
                row.golden = payload.golden
            self._check_cluster(session, row.cluster_id)
            return self._save_policy(session, row, updated_by)
        finally:
            session.close()

    def delete_policy(self, component_id: int, policy_id: int) -> None:
        session = next(self.db.get_session())
        try:
            self._component(session, component_id)
            row = session.get(KubernetesComponentPolicy, policy_id)
            if row is None or row.component_id != component_id:
                raise HTTPException(status_code=404, detail=f"No Kubernetes component policy {policy_id}")
            session.delete(row)
            session.commit()
        finally:
            session.close()

    @staticmethod
    def _workload_selector(session, workload: KubernetesWorkload) -> dict[str, str]:
        selector = {"namespace": workload.namespace, "kind": workload.kind, "name": workload.name}
        containers = session.exec(
            select(KubernetesContainer).where(KubernetesContainer.workload_id == workload.id)
        ).all()
        if len(containers) == 1:
            selector["container"] = containers[0].name
            selector["image_repository"] = containers[0].image_repository
        return selector

    @staticmethod
    def _component(session, component_id: int) -> KubernetesComponent:
        row = session.get(KubernetesComponent, component_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"No Kubernetes component {component_id}")
        return row

    @staticmethod
    def _response(row: KubernetesComponent) -> KubernetesComponentResponse:
        return KubernetesComponentResponse(
            id=row.id,
            name=row.name,
            category=row.category,
            match=row.match,
            version_from=row.version_from,
            source_type=row.source_type,
            source_ref=row.source_ref,
            include_prereleases=row.include_prereleases,
            created_by=row.created_by,
            updated_by=row.updated_by,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _check_cluster(session, cluster_id: int | None) -> None:
        if cluster_id is not None and session.get(KubernetesCluster, cluster_id) is None:
            raise HTTPException(status_code=404, detail=f"No Kubernetes cluster {cluster_id}")

    @staticmethod
    def _save_policy(
        session, row: KubernetesComponentPolicy, updated_by: str
    ) -> KubernetesComponentPolicyResponse:
        if row.golden:
            statement = select(KubernetesComponentPolicy).where(
                KubernetesComponentPolicy.component_id == row.component_id,
                KubernetesComponentPolicy.golden.is_(True),
                KubernetesComponentPolicy.cluster_id.is_(None)
                if row.cluster_id is None
                else KubernetesComponentPolicy.cluster_id == row.cluster_id,
            )
            if row.id is not None:
                statement = statement.where(KubernetesComponentPolicy.id != row.id)
            if session.exec(statement).first() is not None:
                scope = "all clusters" if row.cluster_id is None else f"cluster {row.cluster_id}"
                raise HTTPException(
                    status_code=409,
                    detail=f"A golden version is already set for component {row.component_id} on {scope}",
                )
        row.updated_by = updated_by
        row.updated_at = datetime.now(UTC)
        session.add(row)
        session.commit()
        session.refresh(row)
        return KubernetesComponentPolicyResponse.model_validate(row)


__all__ = ["KubernetesComponentManager", "matches_workload"]
