"""Poll release sources and compare tracked Kubernetes component versions."""

import asyncio
import logging
import re
from datetime import UTC, datetime

from acex.kubernetes.component_manager import KubernetesComponentManager
from acex.kubernetes.version_sources import LatestVersion
from acex.kubernetes.version_sources.endoflife import EndOfLife
from acex.kubernetes.version_sources.github_releases import GitHubReleases
from acex.kubernetes.version_sources.helm_index import HelmIndex
from acex.models.kubernetes import (
    KubernetesCluster,
    KubernetesComponent,
    KubernetesComponentPolicy,
    KubernetesContainer,
    KubernetesVersionCheck,
    KubernetesWorkload,
)
from acex_devkit.models.kubernetes import (
    KubernetesVersionCheckResult,
    KubernetesVersionResponse,
    KubernetesVersionStatus,
)
from packaging.version import InvalidVersion, Version
from sqlmodel import select

log = logging.getLogger(__name__)
_SOURCES = {
    "github_releases": GitHubReleases(),
    "endoflife": EndOfLife(),
    "helm_index": HelmIndex(),
}
_CHART_VERSION = re.compile(r"-(\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.-]+)?)$")


class KubernetesVersionChecker:
    SIX_HOURS = 6 * 60 * 60
    FIRST_CHECK_DELAY = 60

    def __init__(self, db_manager, component_manager: KubernetesComponentManager, credential_manager=None):
        self.db = db_manager
        self.components = component_manager
        self.credential_manager = credential_manager
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._every_six_hours())

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()

    async def _every_six_hours(self) -> None:
        await asyncio.sleep(self.FIRST_CHECK_DELAY)
        while True:
            try:
                await asyncio.to_thread(self.check)
            except Exception:
                log.exception("Could not check Kubernetes component versions")
            await asyncio.sleep(self.SIX_HOURS)

    def check(self, component_ids: list[int] | None = None) -> KubernetesVersionCheckResult:
        self.components.ensure_builtin()
        session = next(self.db.get_session())
        try:
            statement = select(KubernetesComponent).order_by(KubernetesComponent.id)
            if component_ids is not None:
                statement = statement.where(KubernetesComponent.id.in_(component_ids))
            components = session.exec(statement).all()
            checked = failed = 0
            for component in components:
                if component.source_type == "none":
                    continue
                try:
                    token = self._github_token() if component.source_type == "github_releases" else None
                    result = _SOURCES[component.source_type].latest(
                        component.source_ref,
                        component.include_prereleases,
                        token,
                    )
                except Exception as exc:
                    log.exception("Could not check version for Kubernetes component %s", component.name)
                    row = session.get(KubernetesVersionCheck, component.id)
                    if row is None:
                        row = KubernetesVersionCheck(component_id=component.id)
                    row.checked_at = datetime.now(UTC)
                    row.error = str(exc)
                    session.add(row)
                    failed += 1
                else:
                    row = session.get(KubernetesVersionCheck, component.id)
                    if row is None:
                        row = KubernetesVersionCheck(component_id=component.id)
                    self._save_latest(row, result)
                    session.add(row)
                    checked += 1
                session.commit()
            return KubernetesVersionCheckResult(checked=checked, failed=failed)
        finally:
            session.close()

    @staticmethod
    def _save_latest(row: KubernetesVersionCheck, latest: LatestVersion) -> None:
        row.latest_version = latest.version
        row.latest_released_at = latest.released_at
        row.eol_date = latest.eol_date
        row.source_url = latest.source_url
        row.checked_at = datetime.now(UTC)
        row.error = None

    def _github_token(self) -> str | None:
        if self.credential_manager is None:
            return None
        name = "acex.kubernetes.github"
        credential = next((item for item in self.credential_manager.query(name=name) if item.name == name), None)
        if credential is None:
            return None
        if credential.credential_type != "token" or credential.source != "local":
            raise ValueError(f"Credential {name} must be a local token credential")
        token = self.credential_manager.get_secret(credential.id).fields.get("token")
        if not token:
            raise ValueError(f"Credential {name} has no token")
        return token

    def versions(
        self,
        *,
        cluster_id: int | None = None,
        status: KubernetesVersionStatus | None = None,
    ) -> list[KubernetesVersionResponse]:
        self.components.ensure_builtin()
        session = next(self.db.get_session())
        try:
            clusters_statement = select(KubernetesCluster).order_by(KubernetesCluster.name)
            if cluster_id is not None:
                clusters_statement = clusters_statement.where(KubernetesCluster.id == cluster_id)
            clusters = session.exec(clusters_statement).all()
            if cluster_id is not None and not clusters:
                from fastapi import HTTPException

                raise HTTPException(status_code=404, detail=f"No Kubernetes cluster {cluster_id}")

            components = session.exec(select(KubernetesComponent).order_by(KubernetesComponent.id)).all()
            policies = session.exec(select(KubernetesComponentPolicy)).all()
            checks = {
                check.component_id: check for check in session.exec(select(KubernetesVersionCheck)).all()
            }
            rows = []
            for cluster in clusters:
                workloads = session.exec(
                    select(KubernetesWorkload).where(KubernetesWorkload.cluster_id == cluster.id)
                ).all()
                for component in components:
                    running = self._running_versions(session, component, cluster, workloads)
                    component_policies = [policy for policy in policies if policy.component_id == component.id]
                    golden = self._golden(component_policies, cluster.id)
                    check = checks.get(component.id)
                    latest = check.latest_version if check else None
                    target = golden.version if golden else latest
                    rows.append(
                        KubernetesVersionResponse(
                            component_id=component.id,
                            component_name=component.name,
                            cluster_id=cluster.id,
                            cluster_name=cluster.name,
                            running_versions=running,
                            version_statuses={
                                value: self._single_status(value, target) for value in running
                            },
                            latest_version=latest,
                            golden_version=golden.version if golden else None,
                            target_version=target,
                            status=self._status(running, target),
                            eol_date=check.eol_date if check else None,
                            checked_at=check.checked_at if check else None,
                            source_url=check.source_url if check else None,
                            error=check.error if check else None,
                        )
                    )
            if status is not None:
                rows = [row for row in rows if row.status == status]
            return rows
        finally:
            session.close()

    def _running_versions(
        self, session, component: KubernetesComponent, cluster: KubernetesCluster, workloads: list[KubernetesWorkload]
    ) -> list[str]:
        if component.version_from == "cluster_version":
            return [cluster.kubernetes_version] if cluster.kubernetes_version else []
        found = set()
        for workload in workloads:
            if self.components.matching_component(session, workload) != component:
                continue
            containers = session.exec(
                select(KubernetesContainer).where(KubernetesContainer.workload_id == workload.id)
            ).all()
            if component.version_from == "image_tag":
                found.update(container.image_tag for container in containers if container.image_tag)
            elif component.version_from == "helm_chart":
                chart_version = self._helm_version(workload.helm_chart)
                if chart_version:
                    found.add(chart_version)
            elif component.version_from.startswith("label:"):
                label = workload.labels.get(component.version_from.removeprefix("label:"))
                if label:
                    found.add(label)
        return sorted(found)

    @staticmethod
    def _helm_version(chart: str | None) -> str | None:
        if not chart:
            return None
        match = _CHART_VERSION.search(chart)
        return match.group(1) if match else None

    @staticmethod
    def _golden(policies: list[KubernetesComponentPolicy], cluster_id: int) -> KubernetesComponentPolicy | None:
        scoped = next((policy for policy in policies if policy.cluster_id == cluster_id and policy.golden), None)
        return scoped or next((policy for policy in policies if policy.cluster_id is None and policy.golden), None)

    @staticmethod
    def _status(running: list[str], target: str | None) -> KubernetesVersionStatus:
        if not running or target is None:
            return KubernetesVersionStatus.unknown
        if len(set(running)) > 1:
            return KubernetesVersionStatus.mixed
        return KubernetesVersionChecker._single_status(running[0], target)

    @staticmethod
    def _single_status(running: str, target: str | None) -> KubernetesVersionStatus:
        if target is None:
            return KubernetesVersionStatus.unknown
        if running == target:
            return KubernetesVersionStatus.up_to_date
        try:
            running_version = Version(running.removeprefix("v"))
            target_version = Version(target.removeprefix("v"))
        except InvalidVersion:
            return KubernetesVersionStatus.unknown
        if running_version == target_version:
            return KubernetesVersionStatus.up_to_date
        return KubernetesVersionStatus.behind if running_version < target_version else KubernetesVersionStatus.ahead


__all__ = ["KubernetesVersionChecker"]
