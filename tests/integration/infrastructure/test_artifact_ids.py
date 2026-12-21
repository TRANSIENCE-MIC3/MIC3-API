from uuid import UUID

from alembic import command
from sqlalchemy import create_engine, inspect, text

from tests.integration.factories import queued_run


def test_artifact_backfill_and_rollback(alembic_config, postgres_test_settings):
    command.upgrade(alembic_config, "0007_run_reuse")
    engine = create_engine(postgres_test_settings.database_url)
    try:
        run = queued_run(engine)
        insert = text("INSERT INTO run_artifacts (run_id, bucket, object_key, size_bytes) "
                      "VALUES (:run, 'bucket', :key, 1)")
        with engine.begin() as conn:
            conn.execute(insert, [{"run": run.id, "key": k} for k in ("a", "b")])
        command.upgrade(alembic_config, "head")
        with engine.begin() as conn:
            conn.execute(insert, {"run": run.id, "key": "c"})
            ids = conn.scalars(text("SELECT id FROM run_artifacts")).all()
            assert len(set(ids)) == 3 and all(isinstance(i, UUID) for i in ids)
            assert inspect(conn).get_pk_constraint("run_artifacts")["constrained_columns"] == [
                "run_id", "object_key"]
            assert any(c["column_names"] == ["id"] for c in inspect(conn).get_unique_constraints("run_artifacts"))
        command.downgrade(alembic_config, "0007_run_reuse")
        with engine.connect() as conn:
            assert conn.scalars(text("SELECT object_key FROM run_artifacts ORDER BY object_key")).all() == ["a", "b", "c"]
    finally:
        engine.dispose()
