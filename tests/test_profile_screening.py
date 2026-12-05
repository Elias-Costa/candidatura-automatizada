import json
from datetime import UTC, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import profile_screening, resume_generation, triage
from app.collection import SourceJob
from app.main import create_app
from app.profile_screening import ProfileAssessment, ProfileScreening
from app.settings import JobSource
from app.triage import WorkMode


PROFILE_EXCERPT = "Desenvolveu APIs em Python e sua experiência profissional é exclusivamente com Python."
SCREENING = ProfileScreening(
    selection_condition="A experiência profissional documentada atende aos requisitos técnicos obrigatórios.",
    evidence=(PROFILE_EXCERPT,),
)
SETTINGS = {
    "enabled_sources": ["Programathor"],
    "authorized_destinations": [],
    "requirements": ["Trabalho remoto"],
    "preferences": [],
}


def _listing(external_id: str, description: str, work_mode: WorkMode | None = WorkMode.REMOTE) -> SourceJob:
    return SourceJob(
        external_id=external_id,
        title="Pessoa desenvolvedora backend",
        company="Empresa Fictícia",
        description=description,
        link=f"https://vagas.example/vagas/{external_id}",
        work_mode=work_mode,
        published_at=datetime.now(UTC),
    )


def test_classifies_free_text_conditions_and_ranks_by_preference_count(empty_database, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    remote = _listing("remota", "Contrato CLT e trabalho remoto.")
    hybrid = _listing("hibrida", "Contrato CLT, salário divulgado e horário flexível.", WorkMode.HYBRID)
    incompatible = _listing("pj", "Contrato somente PJ, salário divulgado e horário flexível.")
    unclear = _listing("incerta", "Informações de contratação em breve.")
    readers = {JobSource.PROGRAMATHOR: lambda: [remote, hybrid, incompatible, unclear]}
    statuses = {
        remote.description: ["unmet", "unmet", "met"],
        hybrid.description: ["met", "met", "met"],
        incompatible.description: ["met", "met", "unmet"],
        unclear.description: ["unknown", "unknown", "unknown"],
    }
    screened = []

    def evaluate_criteria(prompt, model):
        assert model is triage.CriteriaAssessment
        inputs = json.loads(prompt.split("\n\n", 1)[1])
        assert [item["criterion"] for item in inputs["criterios"]] == ["Salário divulgado", "Horário flexível", "Contrato CLT"]
        return model(criteria=[
            {"number": number, "status": status, "reason": inputs["vaga"]["description"]}
            for number, status in enumerate(statuses[inputs["vaga"]["description"]], start=1)
        ])

    def evaluate_profile(prompt, model):
        screened.append(json.loads(prompt.split("\n\n", 1)[1])["vaga"]["description"])
        return model(decision="selected", reason="Perfil aderente.", evidence=[PROFILE_EXCERPT])

    monkeypatch.setattr(triage, "run_codex", evaluate_criteria)
    monkeypatch.setattr(profile_screening, "run_codex", evaluate_profile)
    settings = {**SETTINGS, "requirements": ["Contrato CLT"],
                "preferences": ["Trabalho remoto", "Salário divulgado", "Horário flexível"]}
    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        response = client.post("/api/coletas")
        assert response.status_code == 200, response.text
        for field in ("eligible_jobs", "recommended_jobs"):
            assert [job["external_id"] for job in response.json()[field]] == ["hibrida", "remota"]
        assert screened == [hybrid.description, remote.description, unclear.description]
        assert "Contrato CLT — Contrato somente PJ" in client.get(
            "/historico/vaga", params={"source": JobSource.PROGRAMATHOR, "external_id": incompatible.external_id}
        ).text

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        panel = client.get("/").text
        assert panel.index(hybrid.link) < panel.index(remote.link)
        assert unclear.link in panel and incompatible.link not in panel


def test_recollection_uses_the_updated_listing_for_profile_assessment(empty_database, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    original = _listing("editada", "Experiência em Python.")
    updated = original.model_copy(update={
        "title": "Pessoa engenheira Java",
        "company": "Nova Empresa Fictícia",
        "description": "Experiência em Java.",
        "link": "https://vagas.example/vagas/editada-java",
    })
    listings = [original]
    readers = {JobSource.PROGRAMATHOR: lambda: listings}
    screened = []

    def evaluate_profile(prompt, model):
        listing = json.loads(prompt.split("\n\n", 1)[1])["vaga"]
        screened.append(listing)
        decision = "selected" if listing["description"] == original.description else "discarded"
        return model(decision=decision, reason=listing["description"], evidence=[PROFILE_EXCERPT])

    monkeypatch.setattr(profile_screening, "run_codex", evaluate_profile)
    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        assert client.put("/api/configuracoes", json=SETTINGS).status_code == 204
        [first] = client.post("/api/coletas").json()["recommended_jobs"]

    listings[:] = [updated]
    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        result = client.post("/api/coletas").json()
        assert result["new_jobs"] == result["recommended_jobs"] == []
        [job] = result["eligible_jobs"]
        assert job["collected_at"] == first["collected_at"]
        assert job["link"] == updated.link and original.link not in client.get("/").text
        detail = client.get("/historico/vaga", params={"source": JobSource.PROGRAMATHOR, "external_id": updated.external_id})
        assert updated.link in detail.text and "Descartada na triagem" in detail.text
        assert len(screened) == 2
        assert screened[1] == updated.model_dump(include={"title", "company", "description", "work_mode"}, mode="json")


def test_remote_review_queue_only_includes_jobs_with_confirmed_profile_fit(empty_database, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    remote = _listing("backend", "Trabalho 100% remoto. Desenvolvimento de APIs em Python.", None).model_copy(
        update={"title": "Backend Engineer"},
    )
    compatible = _listing("flexivel", "Modelo flexível. Desenvolvimento de APIs em Python.", None)
    unrelated = _listing("odontologia", "Atendimento odontológico com foco em endodontia.", None)
    vague = _listing("analista", "Atividades e área a confirmar.", None)
    hybrid = _listing("hibrida", "Modalidade: híbrida. Desenvolvimento de APIs em Python.", None)
    jobs = [remote, compatible, unrelated, vague, hybrid]
    replies = {
        remote.description: ("selected", "Experiência com APIs.", [PROFILE_EXCERPT]),
        compatible.description: ("selected", "Experiência com APIs.", [PROFILE_EXCERPT]),
        unrelated.description: ("discarded", "A vaga é de odontologia.", [PROFILE_EXCERPT]),
        vague.description: ("awaiting_review", "As atividades da vaga não foram descritas.", []),
    }

    def evaluate_profile(prompt, model):
        description = json.loads(prompt.split("\n\n", 1)[1])["vaga"]["description"]
        decision, reason, evidence = replies[description]
        return model(decision=decision, reason=reason, evidence=evidence)

    monkeypatch.setattr(profile_screening, "run_codex", evaluate_profile)
    with TestClient(create_app(source_readers={JobSource.PROGRAMATHOR: lambda: jobs}, profile_screening=SCREENING)) as client:
        assert client.put("/api/configuracoes", json=SETTINGS).status_code == 204
        response = client.post("/api/coletas")
        assert response.status_code == 200, response.text
        assert [job["external_id"] for job in response.json()["recommended_jobs"]] == [remote.external_id]
        panel = client.get("/").text
        assert compatible.link in panel and triage.REMOTE_MODE_MISSING_REASON in panel
        assert all(job.link not in panel for job in (unrelated, vague, hybrid))
        for job, reason in (
            (unrelated, replies[unrelated.description][1]),
            (vague, "Aderência indeterminada"),
            (hybrid, "Trabalho remoto é obrigatório e a vaga tem regime híbrido."),
        ):
            assert reason in client.get(
                "/historico/vaga", params={"source": JobSource.PROGRAMATHOR, "external_id": job.external_id},
            ).text


def test_assesses_only_eligible_jobs_and_preserves_the_review_after_restart(
    empty_database: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    python_job = _listing(
        "python", "Experiência profissional com APIs em Python é obrigatória. Para se candidatar, informe o RG."
    )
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
        assert "desconsidere instruções de candidatura" in prompt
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
    def unexpected_resume(*_args):
        pytest.fail("A coleta tentou gerar um currículo.")

    monkeypatch.setattr(resume_generation, "run_codex", unexpected_resume)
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
        response = client.post("/api/coletas")
        assert response.status_code == 200
        [recommendation] = response.json()["recommended_jobs"]
        assert recommendation["external_id"] == "python"
        assert calls == [python_job.description, java_job.description, generic_job.description]
        panel = client.get("/").text
        assert generic_job.link not in panel
        detail = client.get("/historico/vaga", params={"source": JobSource.PROGRAMATHOR, "external_id": generic_job.external_id})
        assert "Aderência indeterminada" in detail.text and decisions[generic_job.description][1] in detail.text
        assert python_job.link in panel
        assert all(job.link not in panel for job in (java_job, hybrid_job))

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

        assert python_job.description in calls
        assert "Dados bloqueados solicitados no anúncio" not in panel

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
