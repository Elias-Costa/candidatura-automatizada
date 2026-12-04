from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import profile_screening, resume_generation
from app.application_navigation import read_http_application_page, read_http_redirect
from app.collection import SourceJob
from app.main import create_app
from app.profile_screening import ProfileAssessment, ProfileScreening
from app.resume_generation import ResumeDraft, ResumeReview
from app.settings import JobSource, Settings, write_settings


@pytest.fixture
def application_portals():
    requests = []
    redirects = {}
    pages = {}

    class PortalHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            route = (self.server.server_port, self.path)
            requests.append((self.server.server_port, "GET", self.path))
            if route in redirects:
                self.send_response(302)
                self.send_header("Location", redirects[route])
                self.end_headers()
                return

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            markup = pages.get(route, '<form action="/enviar" method="post"><input name="nome"></form>')
            self.wfile.write(markup.encode("utf-8"))

        def do_POST(self) -> None:
            requests.append((self.server.server_port, self.command, self.path))
            self.send_response(204)
            self.end_headers()

        do_PUT = do_PATCH = do_POST

    with ExitStack() as stack:
        ports = []
        for _ in range(3):
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), PortalHandler))
            ports.append(server.server_port)
            thread = Thread(target=server.serve_forever)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
        yield ports, redirects, pages, requests


@pytest.fixture
def selected_application(empty_database, monkeypatch, application_portals):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    (listing_port, _, _), _, _, _ = application_portals
    listing = SourceJob(
        external_id="backend-1",
        title="Pessoa desenvolvedora backend",
        company="Empresa Fictícia",
        description="Experiência com APIs em Python.",
        link=f"http://127.0.0.1:{listing_port}/vaga",
    )
    evidence = "Desenvolvi APIs internas em Python."
    screening = ProfileScreening(
        selection_condition="A experiência documentada atende ao requisito técnico.", evidence=(evidence,)
    )
    assessment = Mock(return_value=ProfileAssessment(
        decision="selected", reason="O perfil documenta experiência com APIs.", evidence=[evidence],
    ))
    monkeypatch.setattr(profile_screening, "run_codex", assessment)
    resume_cli = Mock(side_effect=[
        ResumeDraft(claims=[{"text": "Desenvolvi APIs em Python.", "evidence": evidence}]),
        ResumeReview(reviews=[{"number": 1, "faithful": True}]),
    ])
    monkeypatch.setattr(resume_generation, "run_codex", resume_cli)
    return listing, screening, assessment, resume_cli


@pytest.mark.parametrize("second_portal", ["blocked", "authorized", "revoked"])
def test_checks_each_redirect_before_visiting_the_destination(
    empty_database, application_portals, selected_application, second_portal,
):
    (listing_port, first_port, second_port), redirects, _, requests = application_portals
    first_origin = f"http://127.0.0.1:{first_port}"
    second_origin = f"http://127.0.0.1:{second_port}"
    listing, screening, assessment, resume_cli = selected_application
    redirects[listing_port, "/vaga"] = f"{first_origin}/candidatura"
    redirects[first_port, "/candidatura"] = "/continuar"
    redirects[first_port, "/continuar"] = f"{second_origin}/formulario"
    settings = Settings(
        enabled_sources=[JobSource.LINKEDIN_JOBS],
        blocked_data=["RG", "CPF"],
        authorized_destinations=[first_origin] if second_portal == "blocked" else [first_origin, second_origin],
        requirements=[],
        preferences=[],
    )

    def read_redirect(url: str) -> str | None:
        location = read_http_redirect(url)
        if second_portal == "revoked" and url == f"{first_origin}/continuar":
            write_settings(empty_database, settings.model_copy(update={"authorized_destinations": [first_origin]}))
        return location

    app_options = {
        "source_readers": {JobSource.LINKEDIN_JOBS: lambda: [listing]},
        "profile_screening": screening,
        "application_redirect_reader": read_redirect,
    }
    with TestClient(create_app(**app_options)) as client:
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        result = client.post("/coletas", follow_redirects=True)
        assert result.status_code == 200, result.text
        assert result.url.fragment == "vagas-para-analisar"
        panel = result.text

    expected_visits = [
        (listing_port, "GET", "/vaga"),
        (first_port, "GET", "/candidatura"),
        (first_port, "GET", "/continuar"),
    ]
    if second_portal == "authorized":
        assert requests == [*expected_visits, (second_port, "GET", "/formulario")]
        assert "Nenhuma vaga aguardando análise." in panel
        return

    # O portal recusado não recebeu visita, preenchimento, anexo ou envio.
    assert requests == expected_visits
    reason = f"Destino de candidatura não autorizado: {second_origin}"
    assert panel.count(reason) == 1
    assert f'<a href="{listing.link}">{listing.title}</a>' in panel
    assert listing.company in panel
    with psycopg.connect(empty_database) as connection:
        assert connection.execute(
            """
            SELECT jobs.application_review_reason, assessment.decision, resume.fidelity_checked
            FROM candidatura.jobs AS jobs
            JOIN candidatura.profile_assessments AS assessment USING (source, external_id)
            JOIN candidatura.resume_versions AS resume USING (source, external_id)
            """
        ).fetchall() == [(reason, "selected", True)]

    with TestClient(create_app(**app_options)) as client:
        assert client.get("/").text == panel
        assert client.post("/coletas", follow_redirects=True).text == panel
    assert requests == expected_visits
    assert assessment.call_count == 1
    assert resume_cli.call_count == 2


@pytest.mark.parametrize(
    ("first_field", "last_field", "blocked_extra", "reason"),
    [
        ("", '<label for="doc">CPF (opcional)</label><input id="doc" name="documento">',
         [], "CPF solicitado no formulário"),
        ("", '<label for="doc">CPF</label><input id="doc" name="documento" required>',
         [], "CPF solicitado no formulário"),
        ("", '<label>Data de <strong>nascimento</strong><input name="data"></label>',
         ["Data de nascimento"], "Dados bloqueados solicitados no formulário: Data de nascimento"),
        ('<input name="numero_cpf">', "", [], "CPF solicitado no formulário"),
        ("", '<p>O CPF é dispensado.</p><input name="cpfoo"><input type="hidden" name="cpf">',
         [], None),
    ],
    ids=["optional-cpf", "required-cpf", "configured-data", "first-screen", "clean-form"],
)
def test_checks_each_form_before_advancing_and_preserves_review(
    empty_database, application_portals, selected_application,
    first_field, last_field, blocked_extra, reason,
):
    (listing_port, portal_port, _), redirects, pages, requests = application_portals
    portal_origin = f"http://127.0.0.1:{portal_port}"
    listing, screening, assessment, resume_cli = selected_application
    redirects[listing_port, "/vaga"] = f"{portal_origin}/formulario"
    pages[portal_port, "/formulario"] = (
        f'<form action="/preencher" method="post"><input name="nome">{first_field}</form>'
        '<a rel="next" href="/formulario/documentos">Continuar</a>'
    )
    pages[portal_port, "/formulario/documentos"] = (
        f'<form action="/enviar" method="post">{last_field}'
        '<input type="file" name="curriculo"><button>Enviar</button></form>'
    )
    app_options = {
        "source_readers": {JobSource.LINKEDIN_JOBS: lambda: [listing]},
        "profile_screening": screening,
        "application_page_reader": read_http_application_page,
    }
    settings = Settings(
        enabled_sources=[JobSource.LINKEDIN_JOBS],
        blocked_data=["RG", "CPF", *blocked_extra],
        authorized_destinations=[portal_origin],
        requirements=[],
        preferences=[],
    )
    with TestClient(create_app(**app_options)) as client:
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        result = client.post("/coletas", follow_redirects=True)
        assert result.status_code == 200, result.text
        panel = result.text

    expected_requests = [(listing_port, "GET", "/vaga"), (portal_port, "GET", "/formulario")]
    if not first_field:
        expected_requests.append((portal_port, "GET", "/formulario/documentos"))
    assert requests == expected_requests

    if reason is None:
        assert "Nenhuma vaga aguardando análise." in panel
        return

    assert panel.count(reason) == 1
    assert f'<a href="{listing.link}">{listing.title}</a>' in panel
    assert listing.company in panel
    with psycopg.connect(empty_database) as connection:
        assert connection.execute(
            "SELECT application_review_reason FROM candidatura.jobs WHERE external_id = %s",
            (listing.external_id,),
        ).fetchall() == [(reason,)]

    with TestClient(create_app(**app_options)) as client:
        assert client.get("/").text == panel
        assert client.post("/coletas", follow_redirects=True).text == panel
    assert requests == expected_requests
    assert assessment.call_count == 1
    assert resume_cli.call_count == 2


def test_checks_destination_before_opening_next_form_screen(application_portals, selected_application):
    (listing_port, portal_port, outside_port), redirects, pages, requests = application_portals
    portal_origin = f"http://127.0.0.1:{portal_port}"
    outside_origin = f"http://127.0.0.1:{outside_port}"
    listing, screening, _, _ = selected_application
    redirects[listing_port, "/vaga"] = f"{portal_origin}/formulario"
    pages[portal_port, "/formulario"] = (
        f'<a rel="next" href="{outside_origin}/documentos">Continuar</a>'
    )
    settings = Settings(
        enabled_sources=[JobSource.LINKEDIN_JOBS],
        blocked_data=["RG", "CPF"],
        authorized_destinations=[portal_origin],
        requirements=[],
        preferences=[],
    )
    with TestClient(create_app(
        source_readers={JobSource.LINKEDIN_JOBS: lambda: [listing]},
        profile_screening=screening,
        application_page_reader=read_http_application_page,
    )) as client:
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        result = client.post("/coletas", follow_redirects=True)
        assert result.status_code == 200, result.text
        assert f"Destino de candidatura não autorizado: {outside_origin}" in result.text
    assert requests == [(listing_port, "GET", "/vaga"), (portal_port, "GET", "/formulario")]
