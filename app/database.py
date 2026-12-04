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
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 2"
        ).fetchone() is None:
            connection.execute(
                """
                CREATE TABLE candidatura.settings (
                    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                    enabled_sources text[] NOT NULL DEFAULT '{}',
                    blocked_data text[] NOT NULL DEFAULT '{RG,CPF}',
                    authorized_destinations text[] NOT NULL DEFAULT '{}',
                    requirements text[] NOT NULL DEFAULT '{}',
                    preferences text[] NOT NULL DEFAULT '{}'
                )
                """
            )
            connection.execute("INSERT INTO candidatura.settings DEFAULT VALUES")
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (2)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 3"
        ).fetchone() is None:
            connection.execute(
                """
                CREATE TABLE candidatura.jobs (
                    source text NOT NULL,
                    external_id text NOT NULL,
                    title text NOT NULL,
                    company text NOT NULL,
                    description text NOT NULL,
                    link text NOT NULL,
                    collected_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (source, external_id)
                )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (3)"
            )


def read_schema_version(database_url: str) -> int | None:
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        row = connection.execute(
            "SELECT max(version) FROM candidatura.schema_migrations"
        ).fetchone()
        return row[0] if row is not None else None
