import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import codex_cli, profile_screening
from app.collection import SourceJob
from app.main import create_app
from app.profile_screening import ProfileAssessment, ProfileScreening
from app.resume_generation import ResumeDraft
from app.settings import JobSource


API_EXCERPT = "Desenvolvi e documentei APIs internas em Python."
MIGRATION_EXCERPT = "Participei da migração de relatórios para o PostgreSQL."
SCREENING = ProfileScreening(
    selection_condition="A experiência documentada atende ao requisito técnico da vaga.",
    evidence=(API_EXCERPT, MIGRATION_EXCERPT),
)
API_JOB = SourceJob(
    external_id="simulada/1",
    title="Pessoa desenvolvedora de APIs",
    company="Empresa Fictícia",
    description="Experiência com APIs em Python.",
    link="https://vagas.example/apis",
)
MIGRATION_JOB = SourceJob(
    external_id="simulada/1",
    title="Pessoa desenvolvedora para migração",
    company="Outra Empresa Fictícia",
    description="Experiência com migração para PostgreSQL.",
    link="https://vagas.example/migracao",
)
JOBS = {
    JobSource.PROGRAMATHOR: API_JOB,
    JobSource.GUPY: MIGRATION_JOB,
}
CLAIMS = {
    API_JOB.title: {"text": "Desenvolvi APIs em Python.", "evidence": API_EXCERPT},
    MIGRATION_JOB.title: {
        "text": "Integrei a equipe de migração de relatórios para o PostgreSQL.",
        "evidence": MIGRATION_EXCERPT,
    },
}


@pytest.fixture
def simulated_cli(monkeypatch):
    def assess(prompt: str, model: type[ProfileAssessment]) -> ProfileAssessment:
        inputs = json.loads(prompt.split("\n\n", 1)[1])
        excerpt = CLAIMS[inputs["vaga"]["title"]]["evidence"]
        return model(decision="selected", reason="O perfil documenta o requisito.", evidence=[excerpt])

    outputs = {title: {"claims": [claim]} for title, claim in CLAIMS.items()}
    calls = []

    def run(command, *, input, **_options):
        if command[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(command, 0, "Logged in using ChatGPT", "")

        inputs = json.loads(input.split("\n\n", 1)[1])
        assert inputs["trechos_do_material_base"] == list(SCREENING.evidence)
        title = inputs["vaga"]["title"]
        assert inputs["vaga"]["description"] == next(
            job.description for job in JOBS.values() if job.title == title
        )
        calls.append(title)
        schema = Path(command[command.index("--output-schema") + 1])
        assert json.loads(schema.read_text(encoding="utf-8")) == ResumeDraft.model_json_schema()
        output = Path(command[command.index("--output-last-message") + 1])
        output.write_text(json.dumps(outputs[title]), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(profile_screening, "run_codex", assess)
    monkeypatch.setattr(codex_cli.shutil, "which", lambda _name: "codex-simulado")
    monkeypatch.setattr(codex_cli.subprocess, "run", run)
    return outputs, calls


def configure_sources(client: TestClient, *sources: JobSource) -> None:
    settings = {
        "enabled_sources": list(sources),
        "blocked_data": ["RG", "CPF"],
        "authorized_destinations": [],
        "requirements": [],
        "preferences": [],
    }
    assert client.put("/api/configuracoes", json=settings).status_code == 204


def fetch_version(client: TestClient, source: JobSource, external_id: str):
    return client.get("/api/curriculos", params={"source": source, "external_id": external_id})


def test_resumes_stay_linked_to_their_jobs_and_evidence_after_restart(
    empty_database, monkeypatch, simulated_cli,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    _, calls = simulated_cli
    readers = {
        JobSource.PROGRAMATHOR: lambda: [API_JOB],
        JobSource.GUPY: lambda: [MIGRATION_JOB],
    }
    versions = {}

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        configure_sources(client, *readers)
        result = client.post("/api/coletas")
        assert result.status_code == 200, result.text
        for job in result.json()["new_jobs"]:
            source = JobSource(job["source"])
            response = fetch_version(client, source, job["external_id"])
            assert response.status_code == 200, response.text
            versions[source] = response.json()
            assert versions[source]["source"] == source
            assert versions[source]["external_id"] == job["external_id"]
            assert versions[source]["claims"] == [CLAIMS[JOBS[source].title]]

    assert len(versions) == 2
    assert versions[JobSource.PROGRAMATHOR]["version_id"] != versions[JobSource.GUPY]["version_id"]
    assert calls == [API_JOB.title, MIGRATION_JOB.title]

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        assert client.post("/api/coletas").status_code == 200
        for source, version in versions.items():
            assert fetch_version(client, source, version["external_id"]).json() == version
    assert calls == [API_JOB.title, MIGRATION_JOB.title]


@pytest.mark.parametrize(
    ("invalid_claim", "error_message"),
    [
        ({"text": "Liderei uma migração em Java.", "evidence": "Liderei uma migração em Java."},
         "material base fornecido"),
        ({"text": "Desenvolvi APIs em Python."}, "esquema esperado"),
    ],
)
def test_invalid_draft_is_rejected_and_can_be_generated_again_after_restart(
    empty_database, monkeypatch, simulated_cli, invalid_claim, error_message,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    outputs, calls = simulated_cli
    valid_claim = CLAIMS[API_JOB.title]
    outputs[API_JOB.title] = {"claims": [valid_claim, invalid_claim]}
    readers = {JobSource.PROGRAMATHOR: lambda: [API_JOB]}

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        configure_sources(client, *readers)
        response = client.post("/api/coletas")
        assert response.status_code == 502, response.text
        assert error_message in response.json()["detail"]
        assert fetch_version(client, JobSource.PROGRAMATHOR, API_JOB.external_id).status_code == 404

    outputs[API_JOB.title] = {"claims": [valid_claim]}
    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        assert fetch_version(client, JobSource.PROGRAMATHOR, API_JOB.external_id).status_code == 404
        response = client.post("/api/coletas")
        assert response.status_code == 200, response.text
        version = fetch_version(client, JobSource.PROGRAMATHOR, API_JOB.external_id)
        assert version.status_code == 200, version.text
        assert version.json()["claims"] == [valid_claim]
    assert calls == [API_JOB.title, API_JOB.title]
