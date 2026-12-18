"""The Waystream iBOS method: the device is given a plain iBOS configuration with the method's login, and
the DHCP server points it there."""

from types import SimpleNamespace

import pytest
from acex.api.routers.ztp import create_router
from acex.jobs import JobManager
from acex.models.job import Job
from acex.ztp import KeaConfigRenderer, ZtpDhcpScopeManager, ZtpMethodManager, ZtpVendorClassManager
from acex_devkit.models.ztp import ZtpMethod, ZtpMethodUpdate, ZtpVendorClassCreate
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

BOOTSTRAP = "/api/v1/ztp/init_config/waystream_ibos_bootp/config.txt"
DEVICE_IP = "10.1.2.3"


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


class _Producer:
    configured = True

    def __init__(self):
        self.published: list[tuple[str, int]] = []

    def publish(self, job_type: str, job_id: int) -> None:
        self.published.append((job_type, job_id))


@pytest.fixture
def db():
    return _Db()


def _fetch(db, login=("acex-ztp", "Temp123")):
    methods = ZtpMethodManager(db, neds=set)
    if login:
        username, password = login
        methods.update(
            ZtpMethod.waystream_ibos_bootp,
            ZtpMethodUpdate(bootstrap_username=username, bootstrap_password=password),
            updated_by="alice",
        )
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(jobs=JobManager(db, _Producer()), ztp_methods=methods)))
    return TestClient(app, client=(DEVICE_IP, 50000)).get(BOOTSTRAP)


def _jobs(db) -> list[Job]:
    with Session(db.engine) as session:
        return list(session.exec(select(Job)).all())


def test_the_device_is_given_a_configuration_with_the_methods_login(db):
    response = _fetch(db)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text.splitlines() == [
        "hostname acex-ztp-init-device",
        "username acex-ztp password Temp123",
        "username acex-ztp privilege admin",
        "sshd",
        "sshd version 2",
    ]


def test_the_login_lands_in_admin_mode_so_discovery_needs_no_enable(db):
    assert "username acex-ztp privilege admin" in _fetch(db).text


def test_fetching_the_configuration_queues_discovery_of_the_device(db):
    _fetch(db)

    [job] = _jobs(db)
    assert job.type == "acex.ztp.discover"
    assert job.data == {"ip": DEVICE_IP, "method": "waystream_ibos_bootp"}


@pytest.mark.parametrize("password", ["two words", "x\nusername root privilege admin", "tab\there"])
def test_a_login_that_would_add_commands_is_refused(db, password):
    response = _fetch(db, login=("acex-ztp", password))

    assert response.status_code == 503
    assert "can't be written" in response.json()["detail"]
    assert _jobs(db) == []


def test_the_configuration_is_refused_without_a_login(db):
    assert _fetch(db, login=None).status_code == 503


def test_the_dhcp_server_points_a_waystream_device_to_the_configuration(db):
    methods = ZtpMethodManager(db, neds=set)
    vendor_classes = ZtpVendorClassManager(db)
    vendor_classes.create(
        ZtpVendorClassCreate(vendor_class="waystream", match="prefix", method=ZtpMethod.waystream_ibos_bootp),
        updated_by="alice",
    )
    kea = KeaConfigRenderer(methods, vendor_classes, ZtpDhcpScopeManager(db))

    [waystream] = kea.render("http://acex.lab:8080/")["Dhcp4"]["client-classes"]

    assert waystream["name"] == "ztp-waystream_ibos_bootp"
    assert waystream["test"] == "substring(option[60].text,0,9) == 'waystream'"
    assert waystream["option-data"] == [{"name": "boot-file-name", "data": "http://acex.lab:8080" + BOOTSTRAP}]
