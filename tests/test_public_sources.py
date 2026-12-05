import json
from datetime import UTC, datetime
from email.utils import format_datetime
from io import BytesIO
from urllib.error import HTTPError
from urllib.request import Request

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import profile_screening, public_sources
from app.main import app, create_app
from app.profile_screening import ProfileScreening
from app.settings import JobSource


PUBLISHED = datetime.now(UTC).replace(microsecond=0)
REMOTE_OK_JOB = {
    "id": "12345",
    "position": "Desenvolvedora Python",
    "company": "Empresa Fictícia",
    "description": "<h2>Atividades</h2><p>Serviços &amp; APIs.</p>",
    "url": "https://remoteOK.com/remote-jobs/vaga-ficticia-12345",
    "apply_url": "https://formulario.example/vaga-ficticia",
    "date": PUBLISHED.isoformat(),
}
WWR_LINK = "https://weworkremotely.com/remote-jobs/empresa-ficticia-vaga-aberta"
WWR_FEED = f"""<rss version="2.0"><channel>
    <item>
        <title>Outra Empresa Fictícia: Pessoa engenheira: Dados</title>
        <description><![CDATA[<p>Cuide de <b>pipelines</b>.</p>
            <script>Texto oculto.</script><p>Informe
            <strong>o RG</strong>.</p>]]></description>
        <guid>{WWR_LINK}</guid><link>{WWR_LINK}</link>
        <pubDate>{format_datetime(PUBLISHED)}</pubDate>
        <expires_at>Fri, 01 Jan 2100 00:00:00 +0000</expires_at>
    </item>
    <item>
        <title>Outra Empresa Fictícia: Vaga encerrada</title>
        <description>Trabalho encerrado.</description>
        <guid>https://weworkremotely.com/remote-jobs/empresa-ficticia-vaga-encerrada</guid>
        <link>https://weworkremotely.com/remote-jobs/empresa-ficticia-vaga-encerrada</link>
        <expires_at>Sat, 01 Jan 2000 00:00:00 +0000</expires_at>
    </item>
</channel></rss>""".encode()


def test_public_sources_follow_menu_and_store_listings_once(empty_database, monkeypatch, screening):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    responses = {
        public_sources.REMOTE_OK_FEED: (
            "application/json", json.dumps([{"legal": "Atribua a fonte."}, REMOTE_OK_JOB]).encode()
        ),
        public_sources.WE_WORK_REMOTELY_FEED: ("application/rss+xml", WWR_FEED),
    }
    requests = []

    def get_feed(request: Request, *, timeout: int) -> BytesIO:
        requests.append((request.get_method(), request.full_url))
        media_type, data = responses[request.full_url]
        assert request.get_header("Accept") == media_type
        assert request.get_header("User-agent") == "CandidaturaAutomatizada/1.0"
        return BytesIO(data)

    monkeypatch.setattr(public_sources, "urlopen", get_feed)
    settings = {
        "enabled_sources": ["Remote OK", "We Work Remotely"],
        "authorized_destinations": [],
        "requirements": [],
        "preferences": [],
    }
    remote_ok_get = ("GET", public_sources.REMOTE_OK_FEED)
    wwr_get = ("GET", public_sources.WE_WORK_REMOTELY_FEED)
    def public_app():
        return create_app(source_readers=app.state.source_readers, profile_screening=screening)

    with TestClient(public_app()) as client:
        assert client.post("/api/coletas").json()["queried_sources"] == []
        assert requests == []
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        started_at = datetime.now(UTC)
        response = client.post("/api/coletas")
        finished_at = datetime.now(UTC)

    assert response.status_code == 200
    result = response.json()
    assert result["queried_sources"] == settings["enabled_sources"]
    remote_ok, wwr = result["new_jobs"]
    assert result["eligible_jobs"] == [remote_ok, wwr]
    assert remote_ok["application_link"] == REMOTE_OK_JOB["apply_url"]
    assert wwr["application_link"] is None
    assert requests == [remote_ok_get, wwr_get]
    expected_jobs = [
        ("Remote OK", "12345", "Desenvolvedora Python", "Empresa Fictícia",
         "Atividades\nServiços & APIs.", REMOTE_OK_JOB["url"]),
        ("We Work Remotely", WWR_LINK, "Pessoa engenheira: Dados", "Outra Empresa Fictícia",
         "Cuide de pipelines.\nInforme o RG.", WWR_LINK),
    ]
    for job, expected in zip((remote_ok, wwr), expected_jobs, strict=True):
        assert tuple(job[key] for key in ("source", "external_id", "title", "company", "description", "link")) == expected
        assert started_at <= datetime.fromisoformat(job["collected_at"]) <= finished_at
        assert datetime.fromisoformat(job["published_at"]) == PUBLISHED

    with TestClient(public_app()) as client:
        response = client.post("/api/coletas")
        assert response.status_code == 200
        assert response.json() == {
            "queried_sources": settings["enabled_sources"], "new_jobs": [], "eligible_jobs": [remote_ok, wwr],
            "recommended_jobs": [],
        }
        panel = client.get("/").text
        assert "Dados bloqueados solicitados no anúncio" not in panel
        assert requests == [remote_ok_get, wwr_get, remote_ok_get, wwr_get]

        for source, expected_request in (("We Work Remotely", wwr_get), ("Remote OK", remote_ok_get)):
            requests.clear()
            assert client.put("/api/configuracoes", json={**settings, "enabled_sources": [source]}).status_code == 204
            response = client.post("/api/coletas")
            assert response.status_code == 200
            assert response.json()["queried_sources"] == [source]
            assert requests == [expected_request]

    with psycopg.connect(empty_database) as connection:
        rows = connection.execute("""
            SELECT source, external_id, title, company, description, link, collected_at, application_attempt_id
            FROM candidatura.jobs
            ORDER BY source
        """).fetchall()
    assert rows == [
        (*expected, datetime.fromisoformat(job["collected_at"]), None)
        for job, expected in zip((remote_ok, wwr), expected_jobs, strict=True)
    ]


def test_we_work_remotely_expiry_removes_recommendation_and_preserves_history(empty_database, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    feed = WWR_FEED
    source = JobSource.WE_WORK_REMOTELY
    evidence = "Desenvolvi pipelines de dados."
    profile = ProfileScreening(selection_condition="Experiência com pipelines.", evidence=(evidence,))
    monkeypatch.setattr(public_sources, "urlopen", lambda request, **kwargs: BytesIO(feed))
    monkeypatch.setattr(profile_screening, "run_codex", lambda prompt, model: model(
        decision="selected", reason="Perfil documenta experiência com pipelines.", evidence=[evidence],
    ))
    readers = {source: public_sources.read_we_work_remotely}
    with TestClient(create_app(source_readers=readers, profile_screening=profile)) as client:
        assert client.put("/api/configuracoes", json={
            "enabled_sources": [source], "requirements": [], "preferences": [],
        }).status_code == 204
        [job] = client.post("/api/coletas").json()["recommended_jobs"]
        assert job["external_id"] == WWR_LINK and WWR_LINK in client.get("/").text

    feed = feed.replace(b"Fri, 01 Jan 2100 00:00:00 +0000", b"Sat, 01 Jan 2000 00:00:00 +0000")
    params = {"source": source, "external_id": WWR_LINK}
    with TestClient(create_app(source_readers=readers, profile_screening=profile)) as client:
        result = client.post("/api/coletas").json()
        assert result["new_jobs"] == result["recommended_jobs"] == []
        assert WWR_LINK not in client.get("/").text
        detail = client.get("/historico/vaga", params=params).text
        assert "Vaga encerrada" in detail and WWR_LINK in detail
        assert "Gerar currículo personalizado" not in detail
        assert client.post("/historico/vaga/curriculo", params=params).status_code == 409


@pytest.mark.parametrize("failure", ["http", "invalid_link"])
def test_bad_public_feed_reports_failure_without_writing_jobs(empty_database, monkeypatch, failure, screening):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    invalid_job = {**REMOTE_OK_JOB, "url": "https://formulario.example/anuncio"}

    def get_feed(request: Request, *, timeout: int) -> BytesIO:
        if failure == "http":
            raise HTTPError(request.full_url, 503, "Unavailable", {}, None)
        return BytesIO(json.dumps([{"legal": "Atribua a fonte."}, REMOTE_OK_JOB, invalid_job]).encode())

    monkeypatch.setattr(public_sources, "urlopen", get_feed)
    with TestClient(create_app(source_readers=app.state.source_readers, profile_screening=screening)) as client:
        assert client.put("/api/configuracoes", json={
            "enabled_sources": ["Remote OK"],
            "authorized_destinations": [], "requirements": [], "preferences": [],
        }).status_code == 204
        response = client.post("/api/coletas")

    assert response.status_code == 502
    expected = "a consulta ao feed retornou HTTP 503." if failure == "http" else "o feed retornou um formato inválido."
    assert response.json() == {"detail": f"Remote OK: {expected}"}
    with psycopg.connect(empty_database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM candidatura.jobs").fetchone() == (0,)
