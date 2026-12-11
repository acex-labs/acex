"""place each site in at most one region, directly or through an availability zone

A site could belong to any number of regions (`siteregionassignment`). It now points to one region or one
availability zone, and a zone to one region. Each site keeps the region of its oldest assignment; the others are
logged so they can be placed again by hand. Names of regions, zones and sites become unique; if two share a name the
migration stops before changing anything and lists them.

Revision ID: 19795628be78
Revises: e5f7a9c1b3d2
Create Date: 2026-12-09 12:00:00.000000

"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "19795628be78"
down_revision: str | Sequence[str] | None = "e5f7a9c1b3d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT = sqlmodel.sql.sqltypes.AutoString
log = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    bind = op.get_bind()
    duplicates = {
        table: bind.execute(sa.text(f"SELECT name FROM {table} GROUP BY name HAVING count(*) > 1 ORDER BY name"))
        .scalars()
        .all()
        for table in ("region", "site")
    }
    if any(duplicates.values()):
        found = "; ".join(f"{table}: {', '.join(names)}" for table, names in duplicates.items() if names)
        raise RuntimeError(f"Names must be unique before this migration; rename these first. {found}")

    op.create_table(
        "availability_zone",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", TEXT(), nullable=False),
        sa.Column("display_name", TEXT(), nullable=True),
        sa.Column("description", TEXT(), nullable=True),
        sa.Column("region_id", sa.Integer(), sa.ForeignKey("region.id"), nullable=False),
        sa.UniqueConstraint("name", name="uq_availability_zone_name"),
    )
    with op.batch_alter_table("region") as batch:
        batch.create_unique_constraint("uq_region_name", ["name"])
    with op.batch_alter_table("site") as batch:
        batch.add_column(sa.Column("region_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("availability_zone_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_site_region_id", "region", ["region_id"], ["id"])
        batch.create_foreign_key("fk_site_availability_zone_id", "availability_zone", ["availability_zone_id"], ["id"])
        batch.create_check_constraint("ck_site_one_placement", "region_id IS NULL OR availability_zone_id IS NULL")
        batch.create_unique_constraint("uq_site_name", ["name"])

    assignments = bind.execute(
        sa.text(
            "SELECT a.site_name, a.region_name, r.id FROM siteregionassignment a "
            "LEFT JOIN region r ON r.name = a.region_name ORDER BY a.site_name, a.id"
        )
    ).all()
    sites = set(bind.execute(sa.text("SELECT name FROM site")).scalars().all())
    placed: set[str] = set()
    for site_name, region_name, region_id in assignments:
        if site_name in placed:
            log.warning(f"Site '{site_name}' is no longer in region '{region_name}': a site is in one region now")
        elif site_name not in sites or region_id is None:
            log.warning(f"Assignment of site '{site_name}' to region '{region_name}' dropped: one of them is gone")
        else:
            bind.execute(
                sa.text("UPDATE site SET region_id = :region_id WHERE name = :site_name"),
                {"region_id": region_id, "site_name": site_name},
            )
            placed.add(site_name)

    op.drop_table("siteregionassignment")


def downgrade() -> None:
    op.create_table(
        "siteregionassignment",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("region_name", TEXT(), nullable=False),
        sa.Column("site_name", TEXT(), nullable=False),
    )
    op.execute(
        "INSERT INTO siteregionassignment (region_name, site_name) "
        "SELECT r.name, s.name FROM site s "
        "LEFT JOIN availability_zone z ON z.id = s.availability_zone_id "
        "JOIN region r ON r.id = COALESCE(s.region_id, z.region_id)"
    )
    with op.batch_alter_table("site") as batch:
        batch.drop_constraint("uq_site_name", type_="unique")
        batch.drop_constraint("ck_site_one_placement", type_="check")
        batch.drop_constraint("fk_site_availability_zone_id", type_="foreignkey")
        batch.drop_constraint("fk_site_region_id", type_="foreignkey")
        batch.drop_column("availability_zone_id")
        batch.drop_column("region_id")
    with op.batch_alter_table("region") as batch:
        batch.drop_constraint("uq_region_name", type_="unique")
    op.drop_table("availability_zone")
