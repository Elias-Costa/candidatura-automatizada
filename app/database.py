import psycopg


def initialize_database(database_url: str) -> None:
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        # Serializa a inicialização se dois processos subirem ao mesmo tempo.
        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtext('candidatura.schema_migrations'))"
        )
        connection.execute("CREATE SCHEMA IF NOT EXISTS candidatura")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS candidatura.schema_migrations (
                version integer PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            INSERT INTO candidatura.schema_migrations (version) VALUES (1)
            ON CONFLICT (version) DO NOTHING
            """
        )


def read_schema_version(database_url: str) -> int | None:
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        row = connection.execute(
            "SELECT max(version) FROM candidatura.schema_migrations"
        ).fetchone()
        return row[0] if row is not None else None
