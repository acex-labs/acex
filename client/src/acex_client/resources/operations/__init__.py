"""Operations namespace — config change history, LLDP neighbors, runs on nodes, workflows, SSH sessions."""

from __future__ import annotations

from acex_client.http import RestClient
from acex_client.resources.operations.config_history import ConfigHistory
from acex_client.resources.operations.lldp import Lldp
from acex_client.resources.operations.runs import Actions, Execute, Patch, Runs
from acex_client.resources.operations.ssh_sessions import SshSessions
from acex_client.resources.operations.workflows import Workflows


class OperationsNamespace:
    def __init__(self, rest: RestClient):
        self.config_history = ConfigHistory(rest)
        self.execute = Execute(rest)
        self.actions = Actions(rest)
        self.patch = Patch(rest)
        self.runs = Runs(rest)
        self.lldp = Lldp(rest)
        self.workflows = Workflows(rest)
        self.ssh_sessions = SshSessions(rest)
