import json
import re
import subprocess
from datetime import UTC, datetime
from html import escape, unescape
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pypdf import PdfReader

from app import codex_cli, profile_screening
from app.collection import SourceJob
from app.main import app, create_app
from app.profile_screening import ProfileAssessment, ProfileScreening
from app.resume_generation import ResumeDraft, ResumeReview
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
    published_at=datetime.now(UTC),
)
MIGRATION_JOB = SourceJob(
    external_id="simulada/1",
    title="Pessoa desenvolvedora para migração",
    company="Outra Empresa Fictícia",
    description="Experiência com migração para PostgreSQL. Conhecimento de Redis é desejável.",
    link="https://vagas.example/migracao",
    published_at=datetime.now(UTC),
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
FAITHFUL_MIGRATION = CLAIMS[MIGRATION_JOB.title]["text"]
LEADERSHIP_CLAIM = "Liderei a migração de relatórios para o PostgreSQL."
AD_ONLY_SKILL_CLAIM = "Participei da migração de relatórios para o PostgreSQL e tenho experiência com Redis."


@pytest.fixture
def exhausted_at() -> set[type[ResumeDraft] | type[ResumeReview]]:
    return set()


@pytest.fixture
def usage_response() -> dict:
    return {
        "ordinaryUsageAllowed": True,
        "rateLimits": {"credits": {"hasCredits": False, "unlimited": False, "balance": "0"}},
    }


@pytest.fixture
def simulated_cli(monkeypatch, exhausted_at, usage_response):
    def assess(prompt: str, model: type[ProfileAssessment]) -> ProfileAssessment:
        inputs = json.loads(prompt.split("\n\n", 1)[1])
        excerpt = CLAIMS[inputs["vaga"]["title"]]["evidence"]
        return model(decision="selected", reason="O perfil documenta o requisito.", evidence=[excerpt])

    drafts = {title: {"claims": [claim]} for title, claim in CLAIMS.items()}
    reviews = {
        ((claim["text"], claim["evidence"]),): [{"number": 1, "faithful": True}]
        for claim in CLAIMS.values()
    }
    draft_calls = []
    review_calls = []

    def run(command, *, input, **_options):
        if command[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(command, 0, "Logged in using ChatGPT", "")

        inputs = json.loads(input.split("\n\n", 1)[1])
        schema = Path(command[command.index("--output-schema") + 1])
        response_schema = json.loads(schema.read_text(encoding="utf-8"))
        if response_schema == ResumeReview.model_json_schema():
            stage = ResumeReview
            assert set(inputs) == {"claims"}
            claims = inputs["claims"]
            assert [claim["number"] for claim in claims] == list(range(1, len(claims) + 1))
            pairs = tuple((claim["text"], claim["evidence"]) for claim in claims)
            review_calls.append(pairs)
            response = {"reviews": reviews[pairs]}
        else:
            stage = ResumeDraft
            assert response_schema == ResumeDraft.model_json_schema()
            assert inputs["trechos_do_material_base"] == list(SCREENING.evidence)
            title = inputs["vaga"]["title"]
            assert inputs["vaga"]["description"] == next(
                job.description for job in JOBS.values() if job.title == title
            )
            draft_calls.append(title)
            response = drafts[title]
        if stage in exhausted_at:
            event = json.dumps({
                "type": "turn.failed",
                "error": {"message": "You’ve hit your usage limit. Try again later."},
            })
            return subprocess.CompletedProcess(command, 1, event, "")
        output = Path(command[command.index("--output-last-message") + 1])
        output.write_text(json.dumps(response), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(profile_screening, "run_codex", assess)
    monkeypatch.setattr(codex_cli.shutil, "which", lambda _name: "codex-simulado")
    monkeypatch.setattr(codex_cli.subprocess, "run", run)
    monkeypatch.setattr(codex_cli, "_read_account_usage", lambda *_: codex_cli._AccountUsage.model_validate(usage_response))
    return drafts, reviews, draft_calls, review_calls


def configure_sources(client: TestClient, *sources: JobSource) -> None:
    settings = {
        "enabled_sources": list(sources),
        "authorized_destinations": [],
        "requirements": [],
        "preferences": [],
    }
    assert client.put("/api/configuracoes", json=settings).status_code == 204


def fetch_version(client: TestClient, source: JobSource, external_id: str):
    return client.get("/api/curriculos", params={"source": source, "external_id": external_id})


def request_version(client: TestClient, source: JobSource, external_id: str, *, browser: bool = False):
    return client.post(
        "/historico/vaga/curriculo", params={"source": source, "external_id": external_id},
        headers={"Accept": "text/html"} if browser else None,
        follow_redirects=False,
    )


def assert_manual_application_download(client: TestClient, job: SourceJob, version: dict) -> str:
    history = client.get("/historico")
    assert history.status_code == 200
    [job_href] = re.findall(rf'<a href="([^"]+)">{re.escape(job.title)}</a>', history.text)
    detail = client.get(unescape(job_href))
    assert detail.status_code == 200
    [listing_href] = re.findall(r'<a href="([^"]+)">Abrir anúncio</a>', detail.text)
    assert unescape(listing_href) == job.link
    assert "<dt>Situação</dt><dd>Recomendada</dd>" in detail.text
    assert f'<dt>Trecho de evidência</dt><dd>{escape(CLAIMS[job.title]["evidence"])}</dd>' in detail.text
    [href] = re.findall(r'<a href="([^"]+)">Baixar currículo conferido \(PDF\)</a>', detail.text)
    download = client.get(unescape(href))
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/pdf"
    assert download.headers["content-disposition"] == f'attachment; filename="curriculo-{version["version_id"]}.pdf"'
    assert download.headers["cache-control"] == "no-store"
    pdf = PdfReader(BytesIO(download.content))
    [page] = pdf.pages
    assert page.extract_text().splitlines() == ["Currículo", CLAIMS[job.title]["text"]]
    return unescape(listing_href)


def test_resumes_stay_linked_to_their_jobs_and_evidence_after_restart(
    empty_database, monkeypatch, simulated_cli, simulated_portal, pdf_resume,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    portal_link, portal_requests = simulated_portal
    api_job = API_JOB.model_copy(update={"link": portal_link})
    jobs = {**JOBS, JobSource.PROGRAMATHOR: api_job}
    _, _, draft_calls, review_calls = simulated_cli
    readers = {
        JobSource.PROGRAMATHOR: lambda: [api_job],
        JobSource.GUPY: lambda: [MIGRATION_JOB],
    }
    monkeypatch.setattr(app.state, "source_readers", readers)
    versions = {}

    with TestClient(app) as client:
        assert client.put("/api/perfil", json={
            "revision": 0,
            "selection_condition": SCREENING.selection_condition,
            "new_resumes": [pdf_resume("curriculo.pdf", *SCREENING.evidence)],
        }).status_code == 204
        configure_sources(client, *readers)
        [action] = re.findall(r'<form action="([^"]+)" method="post" ', client.get("/").text)
        assert client.post(action, follow_redirects=False).status_code == 303
        assert draft_calls == review_calls == []
        for source, job in jobs.items():
            assert fetch_version(client, source, job.external_id).status_code == 404
            detail = client.get("/historico/vaga", params={"source": source, "external_id": job.external_id})
            [generate_href] = re.findall(
                r'<form action="([^"]+)" method="post" [^>]+><button [^>]+>Gerar currículo personalizado',
                detail.text,
            )
            generation = client.post(unescape(generate_href), headers={"Accept": "text/html"}, follow_redirects=False)
            assert generation.status_code == 303
            assert generation.headers["location"].endswith("#curriculo")
            response = fetch_version(client, source, job.external_id)
            assert response.status_code == 200, response.text
            versions[source] = response.json()
            assert versions[source]["source"] == source
            assert versions[source]["external_id"] == job.external_id
            assert versions[source]["claims"] == [CLAIMS[job.title]]
            assert versions[source]["fidelity_checked"] is True
            listing_href = assert_manual_application_download(client, job, versions[source])
            if source == JobSource.PROGRAMATHOR:
                assert portal_requests == []
                with urlopen(listing_href, timeout=5) as response:
                    assert response.status == 200
                    assert b"Vaga no portal simulado" in response.read()

    assert len(versions) == 2
    assert versions[JobSource.PROGRAMATHOR]["version_id"] != versions[JobSource.GUPY]["version_id"]
    assert draft_calls == [API_JOB.title, MIGRATION_JOB.title]

    with TestClient(app) as client:
        assert client.post("/api/coletas").status_code == 200
        for source, version in versions.items():
            assert fetch_version(client, source, version["external_id"]).json() == version
            assert_manual_application_download(client, jobs[source], version)
    assert portal_requests == [("GET", "/vaga?origem=teste&id=1")]
    assert draft_calls == [API_JOB.title, MIGRATION_JOB.title]
    assert review_calls == [
        ((CLAIMS[API_JOB.title]["text"], API_EXCERPT),),
        ((FAITHFUL_MIGRATION, MIGRATION_EXCERPT),),
    ]


def test_manual_decisions_survive_restart_and_remove_jobs_from_recommendations(
    empty_database, monkeypatch, simulated_cli, simulated_portal,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    _, _, draft_calls, review_calls = simulated_cli
    direct_link, portal_requests = simulated_portal
    first_job = API_JOB.model_copy(update={"application_link": direct_link})
    readers = {
        JobSource.PROGRAMATHOR: lambda: [first_job],
        JobSource.GUPY: lambda: [MIGRATION_JOB],
    }
    decisions = (
        (JobSource.PROGRAMATHOR, first_job, "Descartar", "Descartada por você"),
        (JobSource.GUPY, MIGRATION_JOB, "Marcar como candidatura concluída", "Candidatura concluída por você"),
    )
    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        configure_sources(client, *readers)
        assert client.post("/api/coletas").status_code == 200
        panel = client.get("/").text
        assert f'href="{escape(direct_link)}">Abrir candidatura' in panel
        assert f'href="{MIGRATION_JOB.link}">Abrir anúncio' in panel
        for source, job, action, result in decisions:
            params = {"source": source, "external_id": job.external_id}
            detail = client.get("/historico/vaga", params=params)
            assert job.description in detail.text
            [action_href] = re.findall(
                rf'<form action="([^"]+)" method="post"><button [^>]+>{action}</button>', detail.text
            )
            saved = client.post(unescape(action_href), follow_redirects=False)
            assert saved.status_code == 303
            assert result in client.get(saved.headers["location"]).text
            assert client.post(unescape(action_href), follow_redirects=False).status_code == 303
            assert request_version(client, source, job.external_id).status_code == 409

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        response = client.post("/api/coletas")
        assert response.status_code == 200
        assert response.json()["new_jobs"] == response.json()["recommended_jobs"] == []
        panel = client.get("/").text
        history = client.get("/historico").text
        for _, job, _, result in decisions:
            assert job.title not in panel
            assert job.title in history and result in history
        assert "Nenhuma vaga recomendada." in panel
        assert client.post("/historico/vaga/decisao", params={
            "source": JobSource.PROGRAMATHOR, "external_id": first_job.external_id, "decision": "completed",
        }).status_code == 409

    assert portal_requests == draft_calls == review_calls == []
    with psycopg.connect(empty_database) as connection:
        assert connection.execute("""
            SELECT manual_status, manual_decided_at IS NOT NULL, application_attempt_id
            FROM candidatura.jobs ORDER BY manual_status
        """).fetchall() == [("completed", True, None), ("discarded", True, None)]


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
    drafts, _, draft_calls, review_calls = simulated_cli
    valid_claim = CLAIMS[API_JOB.title]
    drafts[API_JOB.title] = {"claims": [valid_claim, invalid_claim]}
    readers = {JobSource.PROGRAMATHOR: lambda: [API_JOB]}

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        configure_sources(client, *readers)
        assert client.post("/api/coletas").status_code == 200
        response = request_version(client, JobSource.PROGRAMATHOR, API_JOB.external_id)
        assert response.status_code == 502, response.text
        assert error_message in response.json()["detail"]
        assert fetch_version(client, JobSource.PROGRAMATHOR, API_JOB.external_id).status_code == 404

    with psycopg.connect(empty_database) as connection:
        assert connection.execute(
            "SELECT resume_usage_paused_at FROM candidatura.jobs"
        ).fetchone() == (None,)

    assert review_calls == []
    drafts[API_JOB.title] = {"claims": [valid_claim]}
    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        assert fetch_version(client, JobSource.PROGRAMATHOR, API_JOB.external_id).status_code == 404
        response = request_version(client, JobSource.PROGRAMATHOR, API_JOB.external_id)
        assert response.status_code == 303, response.text
        version = fetch_version(client, JobSource.PROGRAMATHOR, API_JOB.external_id)
        assert version.status_code == 200, version.text
        assert version.json()["claims"] == [valid_claim]
    assert draft_calls == [API_JOB.title, API_JOB.title]
    assert review_calls == [((valid_claim["text"], valid_claim["evidence"]),)]


@pytest.mark.parametrize(("stage", "pause_detail", "draft_attempts", "review_attempts"), [
    (ResumeDraft, "franquia de uso está esgotada", 3, 1),
    (ResumeReview, "franquia de uso está esgotada", 3, 3),
    (None, "franquia incluída do Codex está indisponível", 1, 1),
], ids=["draft", "fidelity", "before-exec"])
def test_resume_recovers_from_usage_exhaustion_after_restart(
    empty_database, monkeypatch, simulated_cli, exhausted_at, simulated_portal, usage_response,
    stage, pause_detail, draft_attempts, review_attempts,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    _, _, draft_calls, review_calls = simulated_cli
    link, portal_requests = simulated_portal
    job = API_JOB.model_copy(update={"link": link})
    source = JobSource.PROGRAMATHOR
    readers = {source: lambda: [job]}
    if stage is None:
        usage_response["ordinaryUsageAllowed"] = False
    else:
        exhausted_at.add(stage)

    with psycopg.connect(empty_database, autocommit=True, row_factory=dict_row) as connection:
        history_query = """
            SELECT job.source, job.external_id, job.collected_at, job.resume_usage_paused_at,
                   assessment.decision, assessment.reason, assessment.evidence,
                   version.version_id, version.fidelity_checked
            FROM candidatura.jobs AS job
            JOIN candidatura.profile_assessments AS assessment USING (source, external_id)
            LEFT JOIN candidatura.resume_versions AS version USING (source, external_id)
        """
        with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
            configure_sources(client, source)
            assert client.post("/api/coletas").status_code == 200
            response = request_version(client, source, job.external_id, browser=True)
            assert response.status_code == 503, response.text
            assert "Geração do currículo pausada." in response.text
            assert pause_detail in response.text
            assert "Gerar currículo personalizado" in response.text
            assert fetch_version(client, source, job.external_id).status_code == 404

        [paused] = connection.execute(history_query).fetchall()
        assert paused["source"] == source
        assert paused["external_id"] == job.external_id
        assert paused["decision"] == "selected"
        assert paused["resume_usage_paused_at"] is not None
        assert paused["version_id"] is None
        assert portal_requests == []

        with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
            assert connection.execute(history_query).fetchall() == [paused]
            assert fetch_version(client, source, job.external_id).status_code == 404
            params = {"source": source, "external_id": job.external_id}
            assert "Geração pausada pelo Codex" in client.get("/historico/vaga", params=params).text
            assert client.post("/api/coletas").status_code == 200
            assert request_version(client, source, job.external_id).status_code == 503
            assert connection.execute(history_query).fetchall() == [paused]
            assert portal_requests == []

            exhausted_at.clear()
            usage_response["ordinaryUsageAllowed"] = True
            retry = request_version(client, source, job.external_id)
            assert retry.status_code == 303, retry.text
            version = fetch_version(client, source, job.external_id)
            assert version.status_code == 200, version.text
            assert version.json()["claims"] == [CLAIMS[job.title]]
            assert version.json()["fidelity_checked"] is True
            assert "Pausa anterior pelo Codex" in client.get("/historico/vaga", params=params).text

            assert client.post("/api/coletas").status_code == 200
            assert fetch_version(client, source, job.external_id).json() == version.json()

        [resumed] = connection.execute(history_query).fetchall()
        assert str(resumed["version_id"]) == version.json()["version_id"]
        assert resumed == {
            **paused,
            "version_id": resumed["version_id"],
            "fidelity_checked": True,
        }

    assert draft_calls == [job.title] * draft_attempts
    claim = CLAIMS[job.title]
    assert review_calls == [((claim["text"], claim["evidence"]),)] * review_attempts
    assert portal_requests == []


def test_fidelity_check_pauses_when_credits_appear_after_drafting(
    empty_database, monkeypatch, simulated_cli, simulated_portal, usage_response,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    _, _, draft_calls, review_calls = simulated_cli
    link, portal_requests = simulated_portal
    job = API_JOB.model_copy(update={"link": link})
    source = JobSource.PROGRAMATHOR

    def read_usage(*_args):
        if draft_calls:
            usage_response["rateLimits"]["credits"] = {"hasCredits": True, "unlimited": False, "balance": "10"}
        return codex_cli._AccountUsage.model_validate(usage_response)

    monkeypatch.setattr(codex_cli, "_read_account_usage", read_usage)
    with TestClient(create_app(source_readers={source: lambda: [job]}, profile_screening=SCREENING)) as client:
        configure_sources(client, source)
        assert client.post("/api/coletas").status_code == 200
        response = request_version(client, source, job.external_id)
        assert response.status_code == 503
        assert "créditos disponíveis" in response.json()["detail"]
        assert fetch_version(client, source, job.external_id).status_code == 404

    assert draft_calls == [job.title]
    assert review_calls == portal_requests == []
    with psycopg.connect(empty_database) as connection:
        assert connection.execute(
            "SELECT resume_usage_paused_at IS NOT NULL, application_attempt_id FROM candidatura.jobs"
        ).fetchone() == (True, None)


@pytest.mark.parametrize(
    ("text", "review", "message"),
    [
        (LEADERSHIP_CLAIM, [{"number": 1, "faithful": True}, {"number": 2, "faithful": False}],
         "Afirmações sem respaldo no trecho citado: 2."),
        (AD_ONLY_SKILL_CLAIM, [{"number": 1, "faithful": True}, {"number": 2, "faithful": False}],
         "Afirmações sem respaldo no trecho citado: 2."),
        (LEADERSHIP_CLAIM, [{"number": 1, "faithful": True}],
         "A conferência do currículo deve trazer um parecer por afirmação."),
        (LEADERSHIP_CLAIM, [{"number": 1, "faithful": True}, {"number": 1, "faithful": True}],
         "A conferência do currículo deve trazer um parecer por afirmação."),
    ],
    ids=["leadership", "ad-only-skill", "missing-review", "duplicate-review"],
)
def test_a_draft_requires_faithful_reviews_for_every_claim(
    empty_database, monkeypatch, simulated_cli, text, review, message,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    drafts, reviews, draft_calls, review_calls = simulated_cli
    pairs = ((FAITHFUL_MIGRATION, MIGRATION_EXCERPT), (text, MIGRATION_EXCERPT))
    drafts[MIGRATION_JOB.title] = {
        "claims": [{"text": claim, "evidence": excerpt} for claim, excerpt in pairs]
    }
    reviews[pairs] = review
    readers = {JobSource.GUPY: lambda: [MIGRATION_JOB]}

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        configure_sources(client, *readers)
        assert client.post("/api/coletas").status_code == 200
        response = request_version(client, JobSource.GUPY, MIGRATION_JOB.external_id)
        assert response.status_code == 502, response.text
        assert response.json()["detail"] == message
        assert fetch_version(client, JobSource.GUPY, MIGRATION_JOB.external_id).status_code == 404

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        assert fetch_version(client, JobSource.GUPY, MIGRATION_JOB.external_id).status_code == 404
    assert draft_calls == [MIGRATION_JOB.title]
    assert review_calls == [pairs]


@pytest.mark.parametrize(("claim", "faithful"), [(FAITHFUL_MIGRATION, True), (LEADERSHIP_CLAIM, False)])
def test_existing_resume_keeps_its_id_and_requires_review(
    empty_database, monkeypatch, simulated_cli, claim, faithful, downgrade_profile_schema,
):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    _, reviews, draft_calls, review_calls = simulated_cli
    pairs = ((claim, MIGRATION_EXCERPT),)
    reviews[pairs] = [{"number": 1, "faithful": faithful}]
    readers = {JobSource.GUPY: lambda: [MIGRATION_JOB]}
    claims = [{"text": claim, "evidence": MIGRATION_EXCERPT}]
    params = {"source": JobSource.GUPY, "external_id": MIGRATION_JOB.external_id}
    download_path = "/historico/vaga/curriculo"

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        configure_sources(client, *readers)
        assert client.post("/api/coletas").status_code == 200
        assert client.get(download_path, params=params).status_code == 404

    with psycopg.connect(empty_database) as connection:
        downgrade_profile_schema(connection)
        connection.execute("ALTER TABLE candidatura.resume_versions DROP COLUMN fidelity_checked")
        connection.execute(
            "ALTER TABLE candidatura.jobs DROP COLUMN resume_usage_paused_at, "
            "DROP COLUMN application_review_reason, "
            "DROP COLUMN application_closed_at, DROP COLUMN application_closed_reason, "
            "DROP COLUMN application_attempt_id, DROP COLUMN application_resume_version_id, "
            "DROP COLUMN application_started_at, DROP COLUMN application_confirmed_at, "
            "DROP COLUMN application_receipt, "
            "DROP COLUMN application_link, DROP COLUMN manual_status, DROP COLUMN manual_decided_at, "
            "DROP COLUMN expires_at, DROP COLUMN listing_revision, DROP COLUMN matched_preferences"
        )
        connection.execute("ALTER TABLE candidatura.profile_assessments DROP COLUMN listing_revision")
        connection.execute("ALTER TABLE candidatura.resume_versions DROP CONSTRAINT resume_versions_job_version_key")
        connection.execute(
            "ALTER TABLE candidatura.settings DROP COLUMN application_answers, DROP COLUMN filter_blocked_data"
        )
        connection.execute("DROP TABLE candidatura.daily_collections")
        connection.execute("DELETE FROM candidatura.schema_migrations WHERE version > 7")
        version_id, = connection.execute(
            """
            INSERT INTO candidatura.resume_versions (source, external_id, claims)
            VALUES (%s, %s, %s)
            RETURNING version_id
            """,
            (JobSource.GUPY.value, MIGRATION_JOB.external_id, Jsonb(claims)),
        ).fetchone()

    with TestClient(create_app(source_readers=readers, profile_screening=SCREENING)) as client:
        before = fetch_version(client, JobSource.GUPY, MIGRATION_JOB.external_id).json()
        assert before["version_id"] == str(version_id)
        assert before["claims"] == claims
        assert before["fidelity_checked"] is False
        assert "Baixar currículo conferido" not in client.get("/historico/vaga", params=params).text
        assert client.get(download_path, params=params).status_code == 404
        assert client.post("/api/coletas").status_code == 200
        response = request_version(client, JobSource.GUPY, MIGRATION_JOB.external_id)
        assert response.status_code == (303 if faithful else 502), response.text

    with TestClient(create_app()) as client:
        after = fetch_version(client, JobSource.GUPY, MIGRATION_JOB.external_id).json()
        assert after == {**before, "fidelity_checked": faithful}
        assert client.get(download_path, params=params).status_code == (200 if faithful else 404)
    assert draft_calls == []
    assert review_calls == [pairs]
