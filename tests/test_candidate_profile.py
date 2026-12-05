import json
from base64 import b64encode
from datetime import UTC, datetime
from unittest.mock import Mock

import psycopg
from fastapi.testclient import TestClient

from app import profile_screening
from app.candidate_profile import read_profile
from app.codex_cli import CodexUsagePausedError
from app.collection import SourceJob
from app.database import initialize_database
from app.main import create_app
from app.settings import JobSource


DEFAULT_RULE = "Recomendar quando os currículos demonstrarem experiência com os requisitos técnicos obrigatórios da vaga."
CUSTOM_RULE = "Recomendar vagas que aceitem experiência com APIs em Python."
API_EVIDENCE = "Desenvolvi APIs em Python na Empresa Fictícia."
MIGRATION_EVIDENCE = "Participei de uma migração na Empresa Exemplo."


def test_collection_requires_saved_pdfs_and_uses_edited_profile_after_restart(
    empty_database, monkeypatch, pdf_resume, simulated_portal, simulated_profile_preparation,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    monkeypatch.setenv("CANDIDATURA_DAILY_COLLECTION_TIME", "horário antigo inválido")
    link, portal_requests = simulated_portal
    job = SourceJob(
        external_id="python",
        title="Dev Python",
        company="Empresa Fictícia",
        description="Experiência com Python. Na candidatura, informe o RG.",
        link=link,
        published_at=datetime.now(UTC),
    )
    steps = []

    def read_source():
        steps.append("coletar")
        return [job]

    reader = Mock(side_effect=read_source)
    readers = {JobSource.PROGRAMATHOR: reader}
    assessments = []
    prepared = []

    def fake_cli(prompt, model):
        data = json.loads(prompt.split("\n\n", 1)[1])
        if model is profile_screening.PreparedSearch:
            steps.append("preparar")
            prepared.append(data)
            return model(focus="Desenvolvimento de APIs", evidence=data["trechos_do_perfil"])
        assert data["foco_da_busca"] == "Desenvolvimento de APIs"
        assessments.append(data)
        if data["condicao_de_selecao"] == DEFAULT_RULE:
            return model(decision="awaiting_review", reason="Confirme a experiência exigida.", evidence=[])
        return model(decision="selected", reason="O currículo comprova experiência com APIs.", evidence=[API_EVIDENCE])

    monkeypatch.setattr(profile_screening, "run_codex", fake_cli)
    monkeypatch.setattr(profile_screening, "prepare_profile", simulated_profile_preparation)
    settings = {"enabled_sources": ["Programathor"], "requirements": [], "preferences": []}
    with TestClient(create_app(source_readers=readers)) as client:
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        assert client.put("/api/configuracoes", json={**settings, "filter_blocked_data": True}).status_code == 422
        panel = client.get("/").text
        assert "Varredura agendada" not in panel
        assert "Filtro de dados no anúncio" not in panel
        assert 'disabled aria-describedby="search-help">Buscar vagas' in panel
        assert DEFAULT_RULE in panel
        assert client.post("/api/coletas").status_code == 409
        assert client.post("/coletas", headers={"Accept": "text/html"}).status_code == 409
        reader.assert_not_called()
        assert assessments == prepared == steps == portal_requests == []

        response = client.put("/api/perfil", json={
            "revision": 0,
            "selection_condition": DEFAULT_RULE,
            "portfolio_url": "https://portfolio.example/projetos",
            "new_resumes": [
                pdf_resume("experiencia.pdf", API_EVIDENCE),
                pdf_resume("projetos.pdf", MIGRATION_EVIDENCE),
            ],
        })
        assert response.status_code == 204, response.text
        fetched = client.post("/api/coletas")
        assert fetched.status_code == 200, fetched.text
        assert fetched.json()["recommended_jobs"] == []
        assert "Confirme a experiência exigida." not in client.get("/").text
        detail = client.get("/historico/vaga", params={"source": JobSource.PROGRAMATHOR, "external_id": job.external_id})
        assert "Confirme a experiência exigida." in detail.text
        assert steps == ["preparar", "coletar"]
        assert assessments[0]["trechos_do_perfil"] == [API_EVIDENCE, MIGRATION_EVIDENCE]
        assert "portfolio.example" not in json.dumps(assessments)

    with TestClient(create_app(source_readers=readers)) as client:
        panel = client.get("/").text
        assert 'class="primary">Buscar vagas' in panel
        assert "experiencia.pdf" in panel and "projetos.pdf" in panel
        assert 'href="https://portfolio.example/projetos">Abrir portfólio' in panel
        assert client.post("/api/coletas").status_code == 200
        assert len(assessments) == 1
        assert len(prepared) == 1
        profile = read_profile(empty_database)
        response = client.put("/api/perfil", json={
            "revision": profile.revision,
            "selection_condition": CUSTOM_RULE,
            "portfolio_url": str(profile.portfolio_url),
            "remove_resumes": [str(profile.resumes[1].id)],
        })
        assert response.status_code == 204, response.text
        panel = client.get("/").text
        assert CUSTOM_RULE in panel and "projetos.pdf" not in panel
        fetched = client.post("/api/coletas").json()
        assert fetched["new_jobs"] == []
        assert [item["external_id"] for item in fetched["recommended_jobs"]] == [job.external_id]
        assert assessments[-1]["trechos_do_perfil"] == [API_EVIDENCE]
        assert assessments[-1]["condicao_de_selecao"] == CUSTOM_RULE
        assert [entry["condicao_de_selecao"] for entry in prepared] == [DEFAULT_RULE, CUSTOM_RULE]
        assert steps == ["preparar", "coletar", "coletar", "preparar", "coletar"]
        assert "Dados bloqueados solicitados" not in client.get("/").text
    assert portal_requests == []


def test_collection_pauses_before_reading_feeds_if_profile_preparation_is_unavailable(
    empty_database, monkeypatch, pdf_resume, simulated_profile_preparation,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    reader = Mock(return_value=[])
    fake_cli = Mock(side_effect=[
        CodexUsagePausedError("Franquia simulada indisponível."),
        profile_screening.PreparedSearch(focus="Desenvolvimento de APIs", evidence=[API_EVIDENCE]),
    ])
    monkeypatch.setattr(profile_screening, "prepare_profile", simulated_profile_preparation)
    monkeypatch.setattr(profile_screening, "run_codex", fake_cli)
    with TestClient(create_app(source_readers={JobSource.PROGRAMATHOR: reader})) as client:
        assert client.put("/api/configuracoes", json={
            "enabled_sources": ["Programathor"], "requirements": [], "preferences": [],
        }).status_code == 204
        assert client.put("/api/perfil", json={
            "revision": 0, "selection_condition": DEFAULT_RULE, "new_resumes": [pdf_resume("cv.pdf", API_EVIDENCE)],
        }).status_code == 204
        assert client.post("/api/coletas").status_code == 503
        reader.assert_not_called()
        assert client.post("/api/coletas").status_code == 200
        reader.assert_called_once_with()


def test_profile_rejects_invalid_pdfs_and_conflicting_edits_without_losing_saved_profile(
    empty_database, monkeypatch, pdf_resume,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    with TestClient(create_app()) as client:
        base = {"revision": 0, "selection_condition": DEFAULT_RULE}
        assert client.put("/api/perfil", json=base).status_code == 422
        assert client.put("/api/perfil", json={**base, "portfolio_url": "javascript:alert(1)"}).json()["field"] == (
            "portfolio-url"
        )
        valid_pdf = pdf_resume("curriculo.pdf", API_EVIDENCE)
        for invalid_pdf in (
            pdf_resume("digitalizacao.pdf"),
            {"name": "corrompido.pdf", "data": b64encode(b"%PDF-1.7\n").decode("ascii")},
            {"name": "curriculo.docx", "data": valid_pdf["data"]},
        ):
            invalid = client.put("/api/perfil", json={**base, "new_resumes": [valid_pdf, invalid_pdf]})
            assert invalid.status_code == 422
            assert invalid.json()["field"] == "resumes"
            assert read_profile(empty_database).resumes == []
        success = client.put("/api/perfil", json={**base, "new_resumes": [valid_pdf]})
        assert success.status_code == 204
        profile = read_profile(empty_database)
        assert client.put("/api/perfil", json=base).status_code == 409
        assert client.put("/api/perfil", json={
            **base,
            "revision": profile.revision,
            "remove_resumes": [str(profile.resumes[0].id)],
        }).status_code == 422
        assert read_profile(empty_database) == profile


def test_upgrading_keeps_criteria_and_historical_reason_but_retriages_old_job(
    empty_database, monkeypatch, screening, downgrade_profile_schema,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    initialize_database(empty_database)
    job = SourceJob(
        external_id="anuncio-antigo", title="Vaga já coletada", company="Empresa Fictícia",
        description="Informe o RG.", link="https://vaga.example/anuncio",
        published_at=datetime.now(UTC),
    )
    former_reason = "Dados bloqueados solicitados no anúncio: RG"
    with psycopg.connect(empty_database) as connection:
        downgrade_profile_schema(connection)
        connection.execute(
            """
            UPDATE candidatura.settings SET filter_blocked_data = true,
                enabled_sources = ARRAY['Programathor'], preferences = ARRAY['Horário flexível', ' ']
            """
        )
        connection.execute(
            """
            INSERT INTO candidatura.jobs (source, external_id, title, company, description, link, triage_status, triage_reason)
            VALUES ('Programathor', %(external_id)s, %(title)s, %(company)s, %(description)s, %(link)s, 'awaiting_review', %(reason)s)
            """,
            {**job.model_dump(), "reason": former_reason},
        )

    readers = {JobSource.PROGRAMATHOR: lambda: [job]}
    with TestClient(create_app(source_readers=readers, profile_screening=screening)) as client:
        panel = client.get("/").text
        assert 'value="Horário flexível" checked' in panel and former_reason not in panel
        detail = client.get("/historico/vaga?source=Programathor&external_id=anuncio-antigo")
        assert former_reason in detail.text
        assert client.put("/api/configuracoes", json={
            "enabled_sources": ["Programathor"], "requirements": [], "preferences": [],
        }).status_code == 204
        response = client.post("/api/coletas")
        assert response.status_code == 200, response.text
        assert response.json()["new_jobs"] == []
        assert [item["external_id"] for item in response.json()["eligible_jobs"]] == [job.external_id]
