import json

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import profile_screening, resume_generation
from app.collection import SourceJob
from app.main import create_app
from app.profile_screening import ProfileAssessment, ProfileScreening
from app.resume_generation import ResumeClaim, ResumeReview
from app.settings import JobSource
from app.triage import WorkMode


PROFILE_EXCERPT = "Desenvolveu APIs em Python e sua experiência profissional é exclusivamente com Python."
SCREENING = ProfileScreening(
    selection_condition="A experiência profissional documentada atende aos requisitos técnicos obrigatórios.",
    evidence=(PROFILE_EXCERPT,),
)
SETTINGS = {
    "enabled_sources": ["Programathor"],
    "blocked_data": ["RG", "CPF"],
    "authorized_destinations": [],
    "requirements": ["Trabalho remoto"],
    "preferences": [],
}


def _listing(external_id: str, description: str, work_mode: WorkMode = WorkMode.REMOTE) -> SourceJob:
    return SourceJob(
        external_id=external_id,
        title="Pessoa desenvolvedora backend",
        company="Empresa Fictícia",
        description=description,
        link=f"https://vagas.example/vagas/{external_id}",
        work_mode=work_mode,
    )


def test_assesses_only_eligible_jobs_and_preserves_the_review_after_restart(
    empty_database: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    python_job = _listing("python", "Experiência profissional com APIs em Python é obrigatória.")
    java_job = _listing("java", "Experiência profissional em Java é obrigatória.")
    generic_job = _listing("generica", "Desenvolvimento backend. Requisitos técnicos a definir.")
    hybrid_job = _listing("hibrida", python_job.description, WorkMode.HYBRID)
    readers = {JobSource.PROGRAMATHOR: lambda: [hybrid_job, python_job, java_job, generic_job]}
    decisions = {
        python_job.description: (
            "selected", "O perfil documenta experiência com APIs em Python.", [PROFILE_EXCERPT],
        ),
        java_job.description: (
            "discarded", "A vaga exige Java e o perfil documenta experiência somente com Python.",
            [PROFILE_EXCERPT],
        ),
        generic_job.description: (
            "awaiting_review", "O anúncio ainda precisa definir os requisitos técnicos.", [],
        ),
    }
    calls = []

    def fake_cli(prompt: str, response_model: type[ProfileAssessment]) -> ProfileAssessment:
        payload = json.loads(prompt.split("\n\n", 1)[1])
        assert payload["condicao_de_selecao"] == SCREENING.selection_condition
        assert payload["trechos_do_perfil"] == [PROFILE_EXCERPT]
        assert payload["vaga"]["work_mode"] == "remoto"
        description = payload["vaga"]["description"]
        calls.append(description)
        decision, reason, evidence = decisions[description]
        return response_model.model_validate_json(json.dumps({
            "decision": decision, "reason": reason, "evidence": evidence,
        }), strict=True)

    monkeypatch.setattr(profile_screening, "run_codex", fake_cli)
    generated = []

    def fake_resume_cli(prompt, response_model):
        payload = json.loads(prompt.split("\n\n", 1)[1])
        if response_model is ResumeReview:
            return ResumeReview(reviews=[{"number": 1, "faithful": True}])
        generated.append(payload["vaga"]["description"])
        return response_model(claims=[ResumeClaim(
            text="Desenvolveu APIs com Python.",
            evidence=PROFILE_EXCERPT,
        )])

    monkeypatch.setattr(resume_generation, "run_codex", fake_resume_cli)
    expected = [
        (JobSource.PROGRAMATHOR, job.external_id, *decisions[job.description])
        for job in (generic_job, java_job, python_job)
    ]
    assessments_query = """
        SELECT source, external_id, decision, reason, evidence
        FROM candidatura.profile_assessments ORDER BY external_id
    """

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        assert client.put("/api/configuracoes", json=SETTINGS).status_code == 204
        assert client.post("/api/coletas").status_code == 200
        assert calls == [python_job.description, java_job.description, generic_job.description]
        assert generated == [python_job.description]
        panel = client.get("/").text
        assert panel.count(generic_job.link) == 1
        assert decisions[generic_job.description][1] in panel
        assert all(job.link not in panel for job in (python_job, java_job, hybrid_job))

    with psycopg.connect(empty_database) as connection:
        assert connection.execute(assessments_query).fetchall() == expected
        assert connection.execute(
            "SELECT triage_status, triage_reason FROM candidatura.jobs WHERE external_id = 'hibrida'"
        ).fetchone() == ("discarded", "Trabalho remoto é obrigatório e a vaga tem regime híbrido.")

    calls.clear()
    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        assert client.get("/").text == panel
        with psycopg.connect(empty_database) as connection:
            assert connection.execute(assessments_query).fetchall() == expected

        response = client.post("/coletas", follow_redirects=False)
        assert response.status_code == 303
        assert client.get("/").text == panel
        assert generic_job.description not in calls
        assert generated == [python_job.description]

    with psycopg.connect(empty_database) as connection:
        assert connection.execute(assessments_query).fetchall() == expected


def test_rejects_assessment_with_an_excerpt_absent_from_the_profile(
    empty_database: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    job = _listing("python", "Experiência profissional com APIs em Python é obrigatória.")
    readers = {JobSource.PROGRAMATHOR: lambda: [job]}

    def fake_cli(_prompt: str, response_model: type[ProfileAssessment]) -> ProfileAssessment:
        return response_model(
            decision="selected",
            reason="O perfil relata experiência em Java e Python.",
            evidence=["Desenvolveu APIs em Java e Python."],
        )

    monkeypatch.setattr(profile_screening, "run_codex", fake_cli)

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        assert client.put("/api/configuracoes", json=SETTINGS).status_code == 204
        response = client.post("/api/coletas")
        assert response.status_code == 502
        assert "evidências do perfil" in response.json()["detail"]

    with psycopg.connect(empty_database) as connection:
        assert connection.execute("SELECT count(*) FROM candidatura.profile_assessments").fetchone() == (0,)
        assert connection.execute("SELECT triage_status FROM candidatura.jobs").fetchone() == (
            "ready_for_screening",
        )
