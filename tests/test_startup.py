import os
from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app.main import create_app


@pytest.fixture
def empty_database() -> Iterator[str]:
    maintenance_url = os.environ.get("TEST_DATABASE_URL")
    if not maintenance_url:
        pytest.fail("Defina TEST_DATABASE_URL para o PostgreSQL local de teste.")

    database_name = f"candidatura_teste_{uuid4().hex}"
    identifier = sql.Identifier(database_name)
    with psycopg.connect(maintenance_url, autocommit=True, connect_timeout=5) as connection:
        connection.execute(
            sql.SQL("CREATE DATABASE {} WITH TEMPLATE template0").format(identifier)
        )
        try:
            yield make_conninfo(maintenance_url, dbname=database_name)
        finally:
            connection.execute(sql.SQL("DROP DATABASE {}").format(identifier))


def test_startup_initializes_empty_database_and_preserves_version_on_restart(
    empty_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    migration_query = "SELECT version, applied_at FROM candidatura.schema_migrations"

    with psycopg.connect(empty_database, autocommit=True) as connection:
        assert connection.execute(
            "SELECT to_regclass('candidatura.schema_migrations')"
        ).fetchone() == (None,)

        with TestClient(create_app()) as client:
            first_health = client.get("/health")
        assert first_health.status_code == 200
        assert first_health.json() == {"status": "ok", "schema_version": 1}
        first_migrations = connection.execute(migration_query).fetchall()
        assert len(first_migrations) == 1

        with TestClient(create_app()) as client:
            second_health = client.get("/health")
        assert second_health.status_code == 200
        assert second_health.json() == first_health.json()
        assert connection.execute(migration_query).fetchall() == first_migrations
