"""Fingerprint v2 payloads and reuse of equivalent runs.

A run either executes its own Job (an executor) or uses another run's results
(reused_from_run_id is set): a succeeded executor's stored files, or a running
executor it waits for. Version-1 runs keep a NULL payload and are never reused.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0007_run_reuse"
down_revision = "0006_run_notifications"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("runs", sa.Column("fingerprint_payload", postgresql.JSONB(), nullable=True))
    op.add_column("runs", sa.Column("reuse_requested", sa.Boolean(), server_default=sa.true(), nullable=False))
    op.add_column("runs", sa.Column("reused_from_run_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(op.f("fk_runs_reused_from_run_id_runs"), "runs", "runs",
                          ["reused_from_run_id"], ["id"], ondelete="RESTRICT")
    op.create_check_constraint(op.f("ck_runs_payload_object"), "runs",
                               "fingerprint_payload IS NULL OR jsonb_typeof(fingerprint_payload) = 'object'")
    op.create_check_constraint(op.f("ck_runs_reuse_not_self"), "runs", "reused_from_run_id <> id")
    op.drop_index("ix_runs_fingerprint", table_name="runs")
    op.create_index("ix_runs_reusable", "runs", ["fingerprint", "finished_at"],
                    postgresql_where=sa.text("status = 'succeeded' AND reused_from_run_id IS NULL"))
    # One Job per fingerprint; claims are serialized, so this is a safety net.
    op.create_index("ux_runs_one_executor", "runs", ["fingerprint"], unique=True,
                    postgresql_where=sa.text("status = 'running' AND reused_from_run_id IS NULL"))
    op.create_index("ix_runs_followers", "runs", ["reused_from_run_id"],
                    postgresql_where=sa.text("reused_from_run_id IS NOT NULL"))


def downgrade():
    op.drop_index("ix_runs_followers", table_name="runs")
    op.drop_index("ux_runs_one_executor", table_name="runs")
    op.drop_index("ix_runs_reusable", table_name="runs")
    op.create_index("ix_runs_fingerprint", "runs", ["fingerprint"])
    op.drop_constraint(op.f("ck_runs_reuse_not_self"), "runs", type_="check")
    op.drop_constraint(op.f("ck_runs_payload_object"), "runs", type_="check")
    op.drop_constraint(op.f("fk_runs_reused_from_run_id_runs"), "runs", type_="foreignkey")
    op.drop_column("runs", "reused_from_run_id")
    op.drop_column("runs", "reuse_requested")
    op.drop_column("runs", "fingerprint_payload")
