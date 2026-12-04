import os
from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo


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
