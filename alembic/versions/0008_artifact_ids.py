"""Assign stable public IDs to recorded result files."""
import sqlalchemy as sa
from alembic import op

revision = "0008_artifact_ids"
down_revision = "0007_run_reuse"


def upgrade() -> None:
    # PostgreSQL evaluates the volatile default separately for every existing row.
    op.add_column("run_artifacts", sa.Column(
        "id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()")))
    op.create_unique_constraint("uq_run_artifacts_id", "run_artifacts", ["id"])


def downgrade() -> None:
    op.drop_constraint("uq_run_artifacts_id", "run_artifacts", type_="unique")
    op.drop_column("run_artifacts", "id")
