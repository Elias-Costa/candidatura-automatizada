from datetime import UTC, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.collection import SourceJob
from app.database import initialize_database
from app.main import create_app
from app.settings import JobSource
from app.simulated_sources import read_simulated_programathor
from app.triage import WorkMode


def test_collection_triages_existing_job_after_schema_upgrade(
    empty_database: str, monkeypatch: pytest.MonkeyPatch, screening, downgrade_profile_schema
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    initialize_database(empty_database)
    [listing] = read_simulated_programathor()
    readers = {JobSource.PROGRAMATHOR: read_simulated_programathor}
    with psycopg.connect(empty_database) as connection:
        downgrade_profile_schema(connection)
        connection.execute(
            """
            ALTER TABLE candidatura.jobs
            DROP COLUMN triage_status, DROP COLUMN triage_reason, DROP COLUMN work_mode,
            DROP COLUMN expires_at, DROP COLUMN listing_revision, DROP COLUMN matched_preferences,
            DROP COLUMN resume_usage_paused_at, DROP COLUMN application_review_reason,
            DROP COLUMN application_closed_at, DROP COLUMN application_closed_reason,
            DROP COLUMN application_attempt_id, DROP COLUMN application_resume_version_id,
            DROP COLUMN application_started_at, DROP COLUMN application_confirmed_at,
            DROP COLUMN application_receipt,
            DROP COLUMN application_link, DROP COLUMN manual_status, DROP COLUMN manual_decided_at
            """
        )
        connection.execute("DROP TABLE candidatura.resume_versions")
        connection.execute("DROP TABLE candidatura.profile_assessments")
        connection.execute(
            "ALTER TABLE candidatura.settings DROP COLUMN application_answers, DROP COLUMN filter_blocked_data"
        )
        connection.execute("DROP TABLE candidatura.daily_collections")
        connection.execute("DELETE FROM candidatura.schema_migrations WHERE version > 3")
        connection.execute("UPDATE candidatura.settings SET enabled_sources = ARRAY['Programathor']")
        original_job = connection.execute(
            """
            INSERT INTO candidatura.jobs (source, external_id, title, company, description, link)
            VALUES ('Programathor', %(external_id)s, %(title)s, %(company)s, %(description)s, %(link)s)
            RETURNING *
            """,
            listing.model_dump(),
        ).fetchone()

    with TestClient(create_app(source_readers=readers, profile_screening=screening)) as client:
        assert client.get("/health").json()["schema_version"] == 19
        response = client.post("/api/coletas")
        assert response.status_code == 200
        assert response.json()["new_jobs"] == []
        assert [job["external_id"] for job in response.json()["eligible_jobs"]] == [listing.external_id]

    with psycopg.connect(empty_database) as connection:
        saved_jobs = connection.execute("SELECT * FROM candidatura.jobs").fetchall()
    assert saved_jobs == [
        (*original_job, "ready_for_screening", None,
         None, None, None, None, None,
         None, None, None, None, None,
         None, None, None, None, 1, [], listing.published_at)
    ]


def test_collection_applies_remote_requirement_then_ranks_the_same_jobs_after_restart(
    empty_database: str, monkeypatch: pytest.MonkeyPatch, screening
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    remote_job = SourceJob(
        external_id="remota",
        title="Pessoa desenvolvedora Python",
        company="Empresa Fictícia",
        description="Desenvolvimento Python.",
        link="https://vagas.example/vagas/remota",
        work_mode=WorkMode.REMOTE,
        published_at=datetime.now(UTC),
    )
    hybrid_job = remote_job.model_copy(
        update={
            "external_id": "hibrida",
            "link": "https://vagas.example/vagas/hibrida",
            "work_mode": WorkMode.HYBRID,
        }
    )
    unknown_job = remote_job.model_copy(
        update={
            "external_id": "sem-modalidade",
            "link": "https://vagas.example/vagas/sem-modalidade",
            "work_mode": None,
        }
    )
    blocked_job = hybrid_job.model_copy(
        update={
            "external_id": "pede-rg",
            "description": "Informe o RG.",
            "link": "https://vagas.example/vagas/pede-rg",
        }
    )
    readers = {JobSource.PROGRAMATHOR: lambda: [hybrid_job, remote_job, unknown_job, blocked_job]}
    settings = {
        "enabled_sources": ["Programathor"],
        "authorized_destinations": [],
        "requirements": ["Trabalho remoto"],
        "preferences": ["trabalho remoto"],
    }
    decisions_sql = """
        SELECT external_id, work_mode, triage_status, triage_reason, collected_at
        FROM candidatura.jobs ORDER BY external_id
    """

    with TestClient(create_app(source_readers=readers, profile_screening=screening)) as client:
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        response = client.post("/api/coletas")
        assert response.status_code == 200
        assert [job["external_id"] for job in response.json()["eligible_jobs"]] == ["remota"]
        assert len(response.json()["new_jobs"]) == 4
        panel = client.get("/").text
        assert unknown_job.link not in panel
        detail = client.get("/historico/vaga", params={"source": JobSource.PROGRAMATHOR, "external_id": unknown_job.external_id})
        assert "Trabalho remoto é obrigatório e a modalidade da vaga não foi informada." in detail.text
        assert blocked_job.link not in panel
        assert hybrid_job.link not in panel

    with psycopg.connect(empty_database) as connection:
        first_decisions = connection.execute(decisions_sql).fetchall()
    assert [row[:-1] for row in first_decisions] == [
        (
            "hibrida", "híbrido", "discarded",
            "Trabalho remoto é obrigatório e a vaga tem regime híbrido.",
        ),
        ("pede-rg", "híbrido", "discarded", "Trabalho remoto é obrigatório e a vaga tem regime híbrido."),
        (
            "remota", "remoto", "ready_for_screening",
            "A vaga atende à condição obrigatória de trabalho remoto.",
        ),
        (
            "sem-modalidade", None, "awaiting_review",
            "Trabalho remoto é obrigatório e a modalidade da vaga não foi informada.",
        ),
    ]

    with TestClient(create_app(source_readers=readers, profile_screening=screening)) as client:
        assert client.get("/").text == panel
        with psycopg.connect(empty_database) as connection:
            assert connection.execute(decisions_sql).fetchall() == first_decisions

        settings["requirements"] = []
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        response = client.post("/api/coletas")
        assert response.status_code == 200
        assert response.json()["new_jobs"] == []
        assert [job["external_id"] for job in response.json()["eligible_jobs"]] == ["remota", "hibrida", "sem-modalidade", "pede-rg"]

    with psycopg.connect(empty_database) as connection:
        second_decisions = connection.execute(decisions_sql).fetchall()
    first_hybrid, first_blocked, first_remote, first_unknown = first_decisions
    hybrid, blocked, remote, unknown = second_decisions
    assert hybrid == (
        "hibrida", "híbrido", "ready_for_screening",
        "A vaga segue elegível sem atender à preferência por trabalho remoto.", first_hybrid[-1],
    )
    assert remote == (
        "remota", "remoto", "ready_for_screening",
        "A vaga atende à preferência por trabalho remoto.", first_remote[-1],
    )
    assert blocked == (
        "pede-rg", "híbrido", "ready_for_screening",
        "A vaga segue elegível sem atender à preferência por trabalho remoto.", first_blocked[-1],
    )
    assert unknown == (
        "sem-modalidade", None, "ready_for_screening",
        "A vaga segue elegível sem atender à preferência por trabalho remoto.", first_unknown[-1],
    )
