import logging

import asyncssh
import pytest
from acex_session_proxy.server import ProxyServer
from acex_session_proxy.session import Services
from acex_session_proxy.settings import ProxySettings

from tests.fakes import FakeApi, FakeDevice

logging.getLogger("asyncssh").setLevel(logging.WARNING)


@pytest.fixture
async def device():
    fake = await FakeDevice().start()
    yield fake
    await fake.stop()


@pytest.fixture
def api(device):
    return FakeApi(device)


def local_settings(**overrides) -> ProxySettings:
    values = {"mode": "local", "front_host": "127.0.0.1", "device_timeout_seconds": 10}
    values.update(overrides)
    return ProxySettings(**values)


@pytest.fixture
async def proxy(api):
    """A proxy in local mode on a free port, talking to the fake API."""
    started: list[ProxyServer] = []

    async def start(**overrides) -> ProxyServer:
        services = Services(
            settings=local_settings(**overrides),
            api=api,
            host_key=asyncssh.generate_private_key("ssh-ed25519"),
            tick=0.05,
        )
        server = ProxyServer(services, None)
        await server.start(port=0)
        started.append(server)
        return server

    yield start
    for server in started:
        await server.stop()
