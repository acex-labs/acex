"""driver naming standard: NED ids and the Cisco SMB OS

A NED is identified by the name of its `acex.neds` entry point (`cisco-iosxe-cli`)
instead of its class name, and Cisco Business firmware is the OS `cisco_smb`.
The stored values are moved to the new names.

Revision ID: 58e0c4d21941
Revises: b7d3f9a1c5e8
Create Date: 2026-12-07 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "58e0c4d21941"
down_revision: str | Sequence[str] | None = "b7d3f9a1c5e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NED_IDS = {
    "CiscoIOSCLIDriver": "cisco-iosxe-cli",
    "CiscoIOSClassicCLIDriver": "cisco-ios-cli",
    "CiscoBusinessCLIDriver": "cisco-smb-cli",
    "JunosCLI": "juniper-junos-cli",
    "FortiOSCLIDriver": "fortinet-fortios-cli",
    "WaystreamIBOSCLIDriver": "waystream-ibos-cli",
}
NED_COLUMNS = [("asset", "ned_id"), ("assetcluster", "ned_id"), ("ztp_method", "ned")]

OSES = {"cisco_business": "cisco_smb"}
OS_COLUMNS = [
    ("asset", "os"),
    ("collectionagentmatchrule", "os"),
    ("telemetryagentmatchrule", "os"),
    ("software_policy", "os"),
    ("ztp_discovery", "os"),
]


def upgrade() -> None:
    _rename(NED_COLUMNS, NED_IDS)
    _rename(OS_COLUMNS, OSES)


def downgrade() -> None:
    # `CiscoIOSCLIDriver` was the IOS-XE driver's class name, so this reverses without ambiguity.
    _rename(NED_COLUMNS, {new: old for old, new in NED_IDS.items()})
    _rename(OS_COLUMNS, {new: old for old, new in OSES.items()})


def _rename(columns: list[tuple[str, str]], values: dict[str, str]) -> None:
    for table, column in columns:
        for old, new in values.items():
            op.execute(
                sa.text(f'UPDATE "{table}" SET "{column}" = :new WHERE "{column}" = :old').bindparams(old=old, new=new)
            )
