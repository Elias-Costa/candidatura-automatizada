import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.collection import SourceJob
from app.database import initialize_database
from app.main import create_app
from app.settings import JobSource
from app.simulated_sources import read_simulated_programathor


def test_manual_collection_triages_blocked_requests_and_preserves_review_after_restart(
    empty_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    [asks_for_rg] = read_simulated_programathor()
    asks_for_custom_data = SourceJob(
        external_id="vaga-personalizada",
        title="Pessoa desenvolvedora backend",
        company="Empresa Fictícia",
        description="Se desejar, anexe uma cópia do comprovante de residência.",
        link="https://vagas.example/vagas/personalizada",
    )
    without_request = SourceJob(
        external_id="vaga-sem-pedido",
        title="Pessoa desenvolvedora de integrações",
        company="Empresa Fictícia",
        description="Manutenção de sistemas de validação de RG. Não informe CPF na candidatura.",
        link="https://vagas.example/vagas/sem-pedido",
    )
    readers = {JobSource.PROGRAMATHOR: lambda: [asks_for_rg, asks_for_custom_data, without_request]}
    settings = {
        "enabled_sources": ["Programathor"],
        "blocked_data": ["RG", "CPF"],
        "authorized_destinations": [],
        "requirements": [],
        "preferences": [],
    }
    stored_jobs_sql = """
        SELECT external_id, triage_status, triage_reason, collected_at
        FROM candidatura.jobs ORDER BY external_id
    """

    with TestClient(create_app(source_readers=readers)) as client:
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        response = client.post("/api/coletas")
        assert response.status_code == 200
        assert len(response.json()["new_jobs"]) == 3
        with psycopg.connect(empty_database) as connection:
            assert connection.execute(
                "SELECT triage_status FROM candidatura.jobs WHERE external_id = %s",
                (asks_for_custom_data.external_id,),
            ).fetchone() == ("ready_for_screening",)

        settings["blocked_data"].append("Comprovante de residência")
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        response = client.post("/api/coletas")
        assert response.status_code == 200
        assert response.json()["new_jobs"] == []

    with psycopg.connect(empty_database, row_factory=dict_row) as connection:
        first_triage = connection.execute(stored_jobs_sql).fetchall()
    assert {
        row["external_id"]: (row["triage_status"], row["triage_reason"])
        for row in first_triage
    } == {
        asks_for_rg.external_id: ("awaiting_review", "Dados bloqueados solicitados no anúncio: RG"),
        asks_for_custom_data.external_id: (
            "awaiting_review",
            "Dados bloqueados solicitados no anúncio: Comprovante de residência",
        ),
        without_request.external_id: ("ready_for_screening", None),
    }

    with TestClient(create_app(source_readers=readers)) as client:
        response = client.post("/api/coletas")
        assert response.status_code == 200
        assert response.json() == {"queried_sources": ["Programathor"], "new_jobs": []}

    with psycopg.connect(empty_database, row_factory=dict_row) as connection:
        assert connection.execute(stored_jobs_sql).fetchall() == first_triage


def test_collection_triages_existing_job_after_schema_upgrade(
    empty_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    initialize_database(empty_database)
    [listing] = read_simulated_programathor()
    readers = {JobSource.PROGRAMATHOR: read_simulated_programathor}
    with psycopg.connect(empty_database) as connection:
        connection.execute(
            "ALTER TABLE candidatura.jobs DROP COLUMN triage_status, DROP COLUMN triage_reason"
        )
        connection.execute("DELETE FROM candidatura.schema_migrations WHERE version = 4")
        connection.execute("UPDATE candidatura.settings SET enabled_sources = ARRAY['Programathor']")
        original_job = connection.execute(
            """
            INSERT INTO candidatura.jobs (source, external_id, title, company, description, link)
            VALUES ('Programathor', %(external_id)s, %(title)s, %(company)s, %(description)s, %(link)s)
            RETURNING *
            """,
            listing.model_dump(),
        ).fetchone()

    with TestClient(create_app(source_readers=readers)) as client:
        assert client.get("/health").json()["schema_version"] == 4
        response = client.post("/api/coletas")
        assert response.status_code == 200
        assert response.json()["new_jobs"] == []

    with psycopg.connect(empty_database) as connection:
        saved_jobs = connection.execute("SELECT * FROM candidatura.jobs").fetchall()
    assert saved_jobs == [(*original_job, "awaiting_review", "Dados bloqueados solicitados no anúncio: RG")]
