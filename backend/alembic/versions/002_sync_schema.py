"""Synchronize Alembic schema with current SQLAlchemy models.

Revision ID: 002_sync_schema
Revises: 001_initial_schema
Create Date: 2026-11-28 22:10:00.000000

"""
import uuid
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "002_sync_schema"
down_revision: str | None = "001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _get_columns(inspector, table_name: str) -> dict[str, dict]:
    return {col["name"]: col for col in inspector.get_columns(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # ── 1. devices ───────────────────────────────────────────────────────────
    if "devices" in tables:
        cols = _get_columns(inspector, "devices")
        with op.batch_alter_table("devices") as batch_op:
            if "serial_port" not in cols:
                batch_op.add_column(sa.Column("serial_port", sa.String(255), nullable=True))
            if "metadata_extra" not in cols:
                batch_op.add_column(sa.Column("metadata_extra", sa.JSON(), nullable=True))
            if "description" not in cols:
                batch_op.add_column(
                    sa.Column("description", sa.Text(), nullable=False, server_default="")
                )
            if "is_mock" not in cols:
                batch_op.add_column(
                    sa.Column("is_mock", sa.Boolean(), nullable=False, server_default=sa.false())
                )
            if "firmware_version" in cols and not cols["firmware_version"].get("nullable", True):
                batch_op.alter_column(
                    "firmware_version",
                    existing_type=sa.String(50),
                    nullable=True,
                )
            if "uptime_seconds" in cols and not cols["uptime_seconds"].get("nullable", True):
                batch_op.alter_column(
                    "uptime_seconds",
                    existing_type=sa.Integer(),
                    nullable=True,
                )
            if "board_variant" in cols and cols["board_variant"].get("nullable", True):
                batch_op.alter_column(
                    "board_variant",
                    existing_type=sa.String(100),
                    nullable=False,
                    server_default="",
                )

        if "device_metadata" in cols:
            bind.execute(
                sa.text(
                    "UPDATE devices SET metadata_extra = device_metadata "
                    "WHERE metadata_extra IS NULL AND device_metadata IS NOT NULL"
                )
            )

    # ── 2. telemetry_readings ────────────────────────────────────────────────
    if "telemetry_readings" in tables:
        cols = _get_columns(inspector, "telemetry_readings")
        if "event_id" not in cols:
            op.add_column(
                "telemetry_readings",
                sa.Column("event_id", sa.String(36), nullable=True),
            )
            rows = bind.execute(sa.text("SELECT id FROM telemetry_readings WHERE event_id IS NULL")).fetchall()
            for (row_id,) in rows:
                bind.execute(
                    sa.text("UPDATE telemetry_readings SET event_id = :eid WHERE id = :rid"),
                    {"eid": str(uuid.uuid4()), "rid": row_id},
                )
        with op.batch_alter_table("telemetry_readings") as batch_op:
            if "event_id" not in cols:
                batch_op.alter_column(
                    "event_id",
                    existing_type=sa.String(36),
                    nullable=False,
                )
                batch_op.create_unique_constraint("uq_telemetry_readings_event_id", ["event_id"])
            if "firmware_version" in cols and not cols["firmware_version"].get("nullable", True):
                batch_op.alter_column(
                    "firmware_version",
                    existing_type=sa.String(32),
                    type_=sa.String(50),
                    nullable=True,
                )

    # ── 3. firmware_releases ─────────────────────────────────────────────────
    if "firmware_releases" in tables:
        cols = _get_columns(inspector, "firmware_releases")
        with op.batch_alter_table("firmware_releases") as batch_op:
            if "original_filename" not in cols:
                batch_op.add_column(
                    sa.Column("original_filename", sa.String(255), nullable=False, server_default="")
                )
            if "created_by" in cols and not cols["created_by"].get("nullable", True):
                batch_op.alter_column(
                    "created_by",
                    existing_type=sa.String(36),
                    nullable=True,
                )
            if "release_notes" in cols and cols["release_notes"].get("nullable", True):
                bind.execute(
                    sa.text("UPDATE firmware_releases SET release_notes = '' WHERE release_notes IS NULL")
                )
                batch_op.alter_column(
                    "release_notes",
                    existing_type=sa.Text(),
                    nullable=False,
                    server_default="",
                )

    # ── 4. deployment_jobs ───────────────────────────────────────────────────
    if "deployment_jobs" in tables:
        cols = _get_columns(inspector, "deployment_jobs")
        with op.batch_alter_table("deployment_jobs") as batch_op:
            if "source_version" in cols and not cols["source_version"].get("nullable", True):
                batch_op.alter_column(
                    "source_version",
                    existing_type=sa.String(50),
                    nullable=True,
                )
            if "requested_by" in cols and not cols["requested_by"].get("nullable", True):
                batch_op.alter_column(
                    "requested_by",
                    existing_type=sa.String(36),
                    nullable=True,
                )
            if "state" in cols:
                batch_op.alter_column(
                    "state",
                    existing_type=sa.String(20),
                    type_=sa.String(30),
                    nullable=False,
                )

    # ── 5. deployment_audits ─────────────────────────────────────────────────
    if "deployment_audits" in tables:
        cols = _get_columns(inspector, "deployment_audits")
        with op.batch_alter_table("deployment_audits") as batch_op:
            if "old_state" in cols and not cols["old_state"].get("nullable", True):
                batch_op.alter_column(
                    "old_state",
                    existing_type=sa.String(20),
                    type_=sa.String(30),
                    nullable=True,
                )
            if "new_state" in cols and not cols["new_state"].get("nullable", True):
                batch_op.alter_column(
                    "new_state",
                    existing_type=sa.String(20),
                    type_=sa.String(30),
                    nullable=True,
                )

    # ── 6. alerts (migrate INTEGER PK -> String(36) UUID PK + resolved_at) ──
    if "alerts" in tables:
        cols = _get_columns(inspector, "alerts")
        id_type = str(cols.get("id", {}).get("type", "")).upper()
        if "INT" in id_type:
            existing_rows = bind.execute(
                sa.text(
                    "SELECT device_id, alert_type, severity, message, acknowledged, "
                    "created_at, acknowledged_at, acknowledged_by FROM alerts"
                )
            ).fetchall()
            op.drop_table("alerts")
            op.create_table(
                "alerts",
                sa.Column("id", sa.String(36), primary_key=True),
                sa.Column("device_id", sa.String(36), sa.ForeignKey("devices.id"), nullable=True, index=True),
                sa.Column("alert_type", sa.String(50), nullable=False, index=True),
                sa.Column("severity", sa.String(20), nullable=False, server_default="warning"),
                sa.Column("message", sa.Text(), nullable=False),
                sa.Column("acknowledged", sa.Boolean(), nullable=False, server_default=sa.false()),
                sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, index=True),
                sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
                sa.Column("acknowledged_by", sa.String(36), nullable=True),
                sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            )
            for row in existing_rows:
                bind.execute(
                    sa.text(
                        "INSERT INTO alerts (id, device_id, alert_type, severity, message, "
                        "acknowledged, created_at, acknowledged_at, acknowledged_by) "
                        "VALUES (:id, :device_id, :alert_type, :severity, :message, "
                        ":acknowledged, :created_at, :acknowledged_at, :acknowledged_by)"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "device_id": row[0],
                        "alert_type": row[1],
                        "severity": row[2],
                        "message": row[3],
                        "acknowledged": row[4],
                        "created_at": row[5],
                        "acknowledged_at": row[6],
                        "acknowledged_by": row[7],
                    },
                )
        elif "resolved_at" not in cols:
            op.add_column(
                "alerts",
                sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            )


def downgrade() -> None:
    pass
