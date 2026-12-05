import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app import collection, profile_screening, settings_menu
from app.collection import SourceJob
from app.codex_cli import CodexUsagePausedError
from app.main import create_app
from app.public_sources import SourceReadError
from app.settings import JobSource


def test_manual_collection_queries_only_enabled_source_and_preserves_job_after_restart(
    empty_database: str, monkeypatch: pytest.MonkeyPatch, screening
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    listing = SourceJob(
        external_id="vaga-001",
        title="Pessoa desenvolvedora Python",
        company="Tecnologia Fictícia",
        description="Desenvolvimento de serviços internos.",
        link="https://primeira-fonte.example/vagas/001",
        published_at=datetime.now(UTC),
    )
    enabled_reader = Mock(return_value=[listing])
    other_listing = listing.model_copy(update={"link": "https://segunda-fonte.example/vagas/001"})
    disabled_reader = Mock(return_value=[other_listing])
    readers = {
        JobSource.PROGRAMATHOR: enabled_reader,
        JobSource.LINKEDIN_JOBS: disabled_reader,
    }
    settings = {
        "enabled_sources": ["Programathor"],
        "authorized_destinations": ["https://segunda-fonte.example"],
        "requirements": [],
        "preferences": [],
    }

    with TestClient(create_app(source_readers=readers, profile_screening=screening)) as client:
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        started_at = datetime.now(UTC)
        response = client.post("/api/coletas")
        finished_at = datetime.now(UTC)

    assert response.status_code == 200
    assert response.json()["queried_sources"] == ["Programathor"]
    [new_job] = response.json()["new_jobs"]
    collected_at_json = new_job.pop("collected_at")
    collected_at = datetime.fromisoformat(collected_at_json)
    assert started_at <= collected_at <= finished_at
    assert {**new_job, "published_at": datetime.fromisoformat(new_job["published_at"])} == {
        **listing.model_dump(), "source": "Programathor",
    }
    assert response.json()["eligible_jobs"] == response.json()["new_jobs"]
    enabled_reader.assert_called_once_with()
    disabled_reader.assert_not_called()

    with TestClient(create_app(source_readers=readers, profile_screening=screening)) as client:
        response = client.post("/api/coletas")

    assert response.status_code == 200
    assert response.json() == {
        "queried_sources": ["Programathor"],
        "new_jobs": [],
        "eligible_jobs": [{**new_job, "collected_at": collected_at_json}],
        "recommended_jobs": [],
    }
    assert enabled_reader.call_count == 2
    disabled_reader.assert_not_called()

    with psycopg.connect(empty_database, row_factory=dict_row) as connection:
        saved_jobs = connection.execute(
            """
            SELECT source, external_id, title, company, description, link, application_link, work_mode, collected_at,
                   published_at
            FROM candidatura.jobs
            """
        ).fetchall()
    assert saved_jobs == [{**new_job, "collected_at": collected_at, "published_at": listing.published_at}]


def test_manual_collection_displays_no_sources_and_recovers_from_failures(
    empty_database: str, monkeypatch: pytest.MonkeyPatch, screening
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    reader = Mock(side_effect=[
        SourceReadError("Falha no feed simulado."),
        CodexUsagePausedError("Franquia simulada indisponível."),
        [],
    ])
    browser = {"Accept": "text/html"}

    with TestClient(create_app(source_readers={JobSource.PROGRAMATHOR: reader}, profile_screening=screening)) as client:
        empty = client.post("/coletas", headers=browser)
        assert "Nenhuma fonte consultada." in empty.text
        reader.assert_not_called()

        settings = {"enabled_sources": ["Programathor"], "requirements": [], "preferences": []}
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        for code, title, detail in (
            (502, "Falha durante a busca.", "Falha no feed simulado."),
            (503, "Busca pausada pelo Codex.", "Franquia simulada indisponível."),
        ):
            response = client.post("/coletas", headers=browser)
            assert response.status_code == code
            assert response.headers["content-type"].startswith("text/html")
            assert title in response.text and detail in response.text
            assert "Buscar vagas</button>" in response.text

        completed = client.post("/coletas", headers=browser)
        assert completed.status_code == 200
        assert "Busca concluída." in completed.text


def test_publication_period_filters_api_and_panel_before_job_assessment(empty_database, monkeypatch, screening):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    now = datetime.now(UTC).replace(microsecond=0)

    class SearchClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(collection, "datetime", SearchClock)
    monkeypatch.setattr(settings_menu, "datetime", SearchClock)
    one_second = timedelta(seconds=1)
    ages = {
        "24h": timedelta(days=1), "24h-antes": timedelta(days=1) + one_second,
        "7d": timedelta(days=7), "7d-antes": timedelta(days=7) + one_second,
        "15d": timedelta(days=15), "15d-antes": timedelta(days=15) + one_second,
        "futura": -one_second,
    }
    jobs = [
        SourceJob(
            external_id=key, title=key, company="Empresa Fictícia", description="Integrações de software.",
            link=f"https://vagas.example/{key}", published_at=now - age,
        )
        for key, age in ages.items()
    ]
    jobs.append(jobs[0].model_copy(update={"external_id": "sem-data", "title": "sem-data", "published_at": None}))
    screened = []

    def evaluate_profile(prompt, model):
        screened.append(json.loads(prompt.split("\n\n", 1)[1])["vaga"]["title"])
        return model(decision="selected", reason="Experiência compatível.", evidence=list(screening.evidence))

    monkeypatch.setattr(profile_screening, "run_codex", evaluate_profile)
    settings = {"enabled_sources": ["Programathor"], "requirements": [], "preferences": []}

    def make_app():
        return create_app(source_readers={JobSource.PROGRAMATHOR: lambda: jobs}, profile_screening=screening)

    with TestClient(make_app()) as client:
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        for period, expected in (
            (None, ["24h", "24h-antes", "7d"]),
            ("15d", ["24h", "24h-antes", "7d", "7d-antes", "15d"]),
            ("24h", ["24h"]),
        ):
            if period is not None:
                assert client.put("/api/configuracoes", json={**settings, "publication_period": period}).status_code == 204
            screened.clear()
            response = client.post("/api/coletas")
            assert response.status_code == 200, response.text
            assert screened == expected
            for field in ("eligible_jobs", "recommended_jobs"):
                assert [job["external_id"] for job in response.json()[field]] == expected
            panel = client.get("/").text
            for key in ages:
                assert (f'external_id={key}"' in panel) == (key in expected)

    with TestClient(make_app()) as client:
        assert '<option value="24h" selected>' in client.get("/").text
        detail = client.get("/historico/vaga", params={"source": JobSource.PROGRAMATHOR, "external_id": "15d"})
        assert detail.status_code == 200 and "Publicação" in detail.text
