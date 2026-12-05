import psycopg
import pytest
from fastapi.testclient import TestClient

from app.database import initialize_database
from app.main import app, create_app


def test_startup_rejects_an_invalid_local_profile_without_showing_its_contents(tmp_path, monkeypatch):
    profile_file = tmp_path / "perfil.json"
    profile_file.write_text('{"selection_condition":"Trecho fictício do perfil"}', encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "invalid-database-url")
    monkeypatch.setenv("CANDIDATURA_PROFILE_FILE", str(profile_file))

    with pytest.raises(RuntimeError, match="CANDIDATURA_PROFILE_FILE") as error:
        with TestClient(app):
            pytest.fail("A aplicação iniciou com um perfil incompleto.")

    assert "Trecho fictício" not in str(error.value)


def test_startup_initializes_empty_database_and_preserves_version_on_restart(
    empty_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    migration_query = "SELECT version, applied_at FROM candidatura.schema_migrations ORDER BY version"

    with psycopg.connect(empty_database, autocommit=True) as connection:
        assert connection.execute(
            "SELECT to_regclass('candidatura.schema_migrations')"
        ).fetchone() == (None,)

        with TestClient(create_app()) as client:
            first_health = client.get("/health")
        assert first_health.status_code == 200
        assert first_health.json() == {"status": "ok", "schema_version": 17}
        first_migrations = connection.execute(migration_query).fetchall()
        assert [version for version, _ in first_migrations] == list(range(1, 18))

        with TestClient(create_app()) as client:
            second_health = client.get("/health")
        assert second_health.status_code == 200
        assert second_health.json() == first_health.json()
        assert connection.execute(migration_query).fetchall() == first_migrations


def test_startup_adds_settings_to_an_existing_version_one_database(
    empty_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    with psycopg.connect(empty_database, autocommit=True) as connection:
        connection.execute("CREATE SCHEMA candidatura")
        connection.execute(
            """
            CREATE TABLE candidatura.schema_migrations (
                version integer PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        original_migration = connection.execute(
            "INSERT INTO candidatura.schema_migrations VALUES (1) RETURNING version, applied_at"
        ).fetchone()

        with TestClient(create_app()) as client:
            assert client.get("/health").json() == {"status": "ok", "schema_version": 17}
            assert 'name="blocked_data">RG\nCPF</textarea>' in client.get("/").text

        assert connection.execute(
            "SELECT version, applied_at FROM candidatura.schema_migrations WHERE version = 1"
        ).fetchone() == original_migration


def test_startup_adds_job_storage_to_version_two_and_preserves_settings(
    empty_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    initialize_database(empty_database)

    with psycopg.connect(empty_database, autocommit=True) as connection:
        # Reproduz o esquema da etapa 02 preservando as configurações.
        connection.execute("ALTER TABLE candidatura.jobs DROP CONSTRAINT jobs_application_resume_version_fkey")
        connection.execute("DROP TABLE candidatura.resume_versions")
        connection.execute("DROP TABLE candidatura.profile_assessments")
        connection.execute("DROP TABLE candidatura.jobs")
        connection.execute("DROP TABLE candidatura.daily_collections")
        connection.execute(
            "ALTER TABLE candidatura.settings DROP COLUMN application_answers, DROP COLUMN filter_blocked_data"
        )
        connection.execute("DELETE FROM candidatura.schema_migrations WHERE version > 2")
        connection.execute(
            """
            UPDATE candidatura.settings
            SET enabled_sources = ARRAY['Programathor'], blocked_data = ARRAY['RG', 'CPF', 'CNH']
            """
        )
        original_settings = connection.execute("SELECT * FROM candidatura.settings").fetchone()

        with TestClient(create_app()) as client:
            assert client.get("/health").json() == {"status": "ok", "schema_version": 17}

        saved_settings = connection.execute("SELECT * FROM candidatura.settings").fetchone()
        assert saved_settings == (*original_settings, [], False)
        assert connection.execute("SELECT count(*) FROM candidatura.jobs").fetchone() == (0,)
