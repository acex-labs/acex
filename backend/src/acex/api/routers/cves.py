from typing import Literal

from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex.cve.cve_manager import CveManager, TargetConflict
from acex.jobs import JobPublishError
from acex.messaging import MessagingNotConfigured
from acex_devkit.models.credential import CredentialCreate, CredentialResponse, CredentialUpdate
from acex_devkit.models.cve import (
    CveApiKeyUpdate,
    CveApplicability,
    CveAssessment,
    CveCreate,
    CveEventResponse,
    CveHandling,
    CveList,
    CveListItem,
    CveResponse,
    CveStateUpdate,
    CveSyncData,
    CveTarget,
    CveTargetCreate,
    CveTargetSynced,
)
from acex_devkit.models.job import JobResponse, JobState
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError

_READ = Depends(_auth.require_permission("vulnerabilities.read"))
_WRITE = Depends(_auth.require_permission("vulnerabilities.write"))

_NVD_CREDENTIAL_NAME = "acex.cve.nvd"


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/cves", tags=["CVE"])
    cves: CveManager = automation_engine.cves

    def nvd_credential() -> CredentialResponse | None:
        credentials = automation_engine.credential_manager.query(name=_NVD_CREDENTIAL_NAME)
        credential = next((item for item in credentials if item.name == _NVD_CREDENTIAL_NAME), None)
        if credential is not None and (credential.credential_type != "token" or credential.source != "local"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Credential {_NVD_CREDENTIAL_NAME} must be a local token credential",
            )
        return credential

    @router.get(
        "/api_key",
        response_model=str | None,
        dependencies=[Depends(_auth.require_permission("credentials.reveal")), Depends(_auth.get_current_user)],
    )
    def api_key(response: Response) -> str | None:
        response.headers["Cache-Control"] = "no-store"
        credential = nvd_credential()
        if credential is None:
            return None
        secret = automation_engine.credential_manager.get_secret(credential.id)
        if not secret.fields.get("token"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="NVD credential has no token; replace it using PUT /cves/api_key",
            )
        return secret.fields["token"]

    @router.put(
        "/api_key", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE, Depends(_auth.get_current_user)]
    )
    def set_api_key(payload: CveApiKeyUpdate) -> Response:
        credential = nvd_credential()
        cm = automation_engine.credential_manager
        try:
            if credential is None:
                cm.create(
                    CredentialCreate(
                        name=_NVD_CREDENTIAL_NAME,
                        credential_type="token",
                        fields={"token": payload.api_key},
                    )
                )
            else:
                cm.update(credential.id, CredentialUpdate(fields={"token": payload.api_key}))
        except IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="NVD credential was changed concurrently; retry the request",
            ) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"})

    @router.delete(
        "/api_key", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE, Depends(_auth.get_current_user)]
    )
    def delete_api_key() -> Response:
        credential = nvd_credential()
        if credential is not None:
            automation_engine.credential_manager.delete(credential.id)
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"})

    @router.post("/sync", response_model=JobResponse, status_code=status.HTTP_202_ACCEPTED, dependencies=[_WRITE])
    def sync(
        response: Response,
        payload: CveSyncData | None = None,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ):
        """Bring the CVEs up to date with NVD: the products given, or every one the inventory runs. While a sync is
        waiting or running, that sync is answered (200) instead of starting another."""
        jobs = automation_engine.jobs
        for state in (JobState.running, JobState.queued, JobState.scheduled):
            active = jobs.list_jobs(type="acex.cve.sync", state=state, limit=1).items
            if active:
                response.status_code = status.HTTP_200_OK
                return jobs.get(active[0].id)
        try:
            return jobs.enqueue("acex.cve.sync", payload or CveSyncData(), created_by=_auth.actor_of(user))
        except MessagingNotConfigured as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
        except JobPublishError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    @router.get("/targets", response_model=list[CveTarget], dependencies=[_READ])
    def targets():
        """The platform products CVEs are fetched for, each with when it was last synced: those the inventory runs,
        which follow it, and those people added."""
        return cves.targets()

    @router.post("/targets", response_model=CveTarget, status_code=status.HTTP_201_CREATED, dependencies=[_WRITE])
    def add_target(
        payload: CveTargetCreate,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ):
        """Fetch the CVEs of a product besides those the inventory runs, from the next sync on. One already fetched,
        by the inventory or added before, answers 409."""
        try:
            return cves.add_target(payload, _auth.actor_of(user))
        except TargetConflict as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    @router.delete("/targets", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE])
    def remove_target(
        cpe: str,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ) -> Response:
        """Stop fetching the CVEs of a product a person added. The CVEs already fetched are kept. The products of the
        inventory cannot be removed: 404, as for one never added."""
        if not cves.remove_target(cpe, _auth.actor_of(user)):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{cpe} was not added by a person")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.put("/targets/synced", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE])
    def target_synced(payload: CveTargetSynced) -> Response:
        """A sync reports a product brought up to date."""
        cves.target_synced(payload)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.post("/bulk", response_model=list[CveListItem], dependencies=[_WRITE])
    def bulk_create(payload: list[CveCreate]):
        return cves.bulk_create(payload)

    @router.get("", response_model=CveList, dependencies=[_READ])
    def query(
        applicability: list[CveApplicability] | None = Query(default=None),  # noqa: B008
        handling: list[CveHandling] | None = Query(default=None),  # noqa: B008
        assessment: list[CveAssessment] | None = Query(default=None),  # noqa: B008
        resolved: bool | None = None,
        kev: bool | None = None,
        backlog: bool | None = None,
        q: str | None = None,
        sort: str = "applicability",
        order: Literal["asc", "desc"] = "asc",
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ):
        """CVEs filtered, searched and sorted, a page of them. `applicability`, `handling` and `assessment` may be
        given more than once; `handling` untriaged and updated are what is to be triaged. `backlog` keeps what is to
        be fixed: CVEs to be remediated, and exceptions that have expired while the CVE still applies. Without a
        `sort` the affected come first, the most severe first; sort `backlog` puts the expired first, then CISA's due
        dates."""
        return cves.query(
            applicability=applicability,
            handling=handling,
            assessment=assessment,
            resolved=resolved,
            kev=kev,
            backlog=backlog,
            q=q,
            sort=sort,
            order=order,
            limit=limit,
            offset=offset,
        )

    @router.get("/{cve_id}", response_model=CveResponse, dependencies=[_READ])
    def get(cve_id: int):
        cve = cves.get(cve_id)
        if cve is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No CVE {cve_id}")
        return cve

    @router.put("/{cve_id}/state", response_model=CveResponse, dependencies=[_WRITE])
    def set_state(
        cve_id: int,
        payload: CveStateUpdate,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
        may_accept: bool = Depends(_auth.holds_permission("vulnerabilities.accept_risk")),  # noqa: B008
    ):
        """Set what was decided about the CVE; the change is written to the audit log. Granting an exception needs the
        permission `vulnerabilities.accept_risk`."""
        if payload.assessment == CveAssessment.exception and not may_accept:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Assessing a CVE as {payload.assessment} needs the permission vulnerabilities.accept_risk",
            )
        cve = cves.set_state(cve_id, payload, _auth.actor_of(user))
        if cve is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No CVE {cve_id}")
        return cve

    @router.get("/{cve_id}/events", response_model=list[CveEventResponse], dependencies=[_READ])
    def events(cve_id: int):
        """The CVE's history, the latest first."""
        found = cves.events(cve_id)
        if found is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No CVE {cve_id}")
        return found

    return router
