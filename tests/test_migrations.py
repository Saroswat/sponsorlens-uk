from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect

from sponsorlens.db import ensure_schema, make_engine
from sponsorlens.models import Base


def test_migrations_match_models(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'm.db'}")
    ensure_schema(engine)

    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_ensure_schema_is_idempotent(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'm.db'}")
    ensure_schema(engine)
    ensure_schema(engine)
    assert {"snapshots", "licences", "alembic_version"} <= set(inspect(engine).get_table_names())


def test_active_key_index_is_partial_unique(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'm.db'}")
    ensure_schema(engine)
    indexes = {ix["name"]: ix for ix in inspect(engine).get_indexes("licences")}
    assert indexes["uq_licences_active_key"]["unique"]
