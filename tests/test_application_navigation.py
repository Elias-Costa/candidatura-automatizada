import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from email import policy
from email.parser import BytesParser
from html import escape, unescape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Event, Thread
from unittest.mock import Mock

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import collection, profile_screening, resume_generation
from app.application_navigation import (
    ApplicationNavigationError,
    read_http_application_page,
    read_http_redirect,
    submit_simulated_application,
)
from app.collection import SourceJob
from app.main import create_app
from app.profile_screening import ProfileAssessment, ProfileScreening
from app.resume_generation import ResumeDraft, ResumeReview
from app.settings import JobSource, Settings, write_settings


@pytest.fixture
def application_posts():
    return {}


@pytest.fixture
def application_portals(application_posts):
    requests = []
    redirects = {}
    pages = {}
    responses = {}

    class PortalHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            route = (self.server.server_port, self.path)
            requests.append((self.server.server_port, "GET", self.path))
            if route in redirects:
                self.send_response(302)
                self.send_header("Location", redirects[route])
                self.end_headers()
                return

            status, headers = responses.get(route, (HTTPStatus.OK, {}))
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            markup = pages.get(route, '<form action="/enviar" method="post"><input name="nome"></form>')
            self.wfile.write(markup.encode("utf-8"))

        def do_POST(self) -> None:
            route = (self.server.server_port, self.path)
            requests.append((route[0], self.command, route[1]))
            if respond := application_posts.get(route):
                respond(self)
                return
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
        yield ports, redirects, pages, responses, requests


@pytest.fixture
def selected_application(empty_database, monkeypatch, application_portals):
    monkeypatch.setenv("DATABASE_URL", empty_database)
    (listing_port, _, _), _, _, _, _ = application_portals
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
    (listing_port, first_port, second_port), redirects, _, _, requests = application_portals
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
    (listing_port, portal_port, _), redirects, pages, _, requests = application_portals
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
        application_answers=[{"question": "CPF", "answer": "Resposta fictícia"}],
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


@pytest.mark.parametrize(
    ("question", "field", "answer"),
    [
        (
            "Qual é sua pretensão salarial?",
            '<label for="salary">Qual é sua pretensão salarial?</label><input id="salary" type="number" required>',
            "7000",
        ),
        (
            "Você pode trabalhar aos sábados?",
            '<label>Você pode trabalhar aos <strong>sábados?</strong><select required>'
            '<option value="">Escolha</option><option>Sim</option></select></label>',
            "Sim",
        ),
    ],
    ids=["salary", "availability"],
)
@pytest.mark.parametrize("configured", [False, True], ids=["missing", "configured"])
def test_checks_required_answers_and_continues_other_applications(
    empty_database, application_portals, selected_application, question, field, answer, configured,
):
    (listing_port, portal_port, _), redirects, pages, _, requests = application_portals
    portal_origin = f"http://127.0.0.1:{portal_port}"
    listing, screening, assessment, resume_cli = selected_application
    other_listing = listing.model_copy(update={
        "external_id": "backend-2", "link": f"http://127.0.0.1:{listing_port}/outra-vaga",
    })
    resume_cli.side_effect = list(resume_cli.side_effect) * 2
    redirects[listing_port, "/vaga"] = f"{portal_origin}/formulario"
    redirects[listing_port, "/outra-vaga"] = f"{portal_origin}/outro-formulario"
    pages[portal_port, "/formulario"] = (
        f'<form action="/preencher" method="post">{field}</form>'
        '<a rel="next" href="/revisar">Continuar</a>'
    )
    pages[portal_port, "/outro-formulario"] = (
        f'<form action="/preencher" method="post">{field.replace(" required", "")}</form>'
        '<a rel="next" href="/outra-revisao">Continuar</a>'
    )
    app_options = {
        "source_readers": {JobSource.LINKEDIN_JOBS: lambda: [listing, other_listing]},
        "profile_screening": screening,
        "application_page_reader": read_http_application_page,
    }
    settings = Settings(
        enabled_sources=[JobSource.LINKEDIN_JOBS],
        blocked_data=["RG", "CPF"],
        authorized_destinations=[portal_origin],
        requirements=[],
        preferences=[],
        application_answers=[{"question": question.upper(), "answer": answer}] if configured else [],
    )
    visits = [(listing_port, "GET", "/vaga"), (portal_port, "GET", "/formulario")]
    if configured:
        visits.append((portal_port, "GET", "/revisar"))
    other_visits = [
        (listing_port, "GET", "/outra-vaga"),
        (portal_port, "GET", "/outro-formulario"),
        (portal_port, "GET", "/outra-revisao"),
    ]
    reason = f"Pergunta obrigatória sem resposta: {question}"

    with TestClient(create_app(**app_options)) as client:
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        result = client.post("/coletas", follow_redirects=True)
        assert result.status_code == 200, result.text
        assert result.text.count(reason) == (0 if configured else 1)
        if not configured:
            assert f'<a href="{listing.link}">{listing.title}</a>' in result.text
    assert requests == [*visits, *other_visits]

    with TestClient(create_app(**app_options)) as client:
        assert client.get("/").text == result.text
        assert client.post("/coletas", follow_redirects=True).text == result.text
    assert requests == [*visits, *other_visits, *(visits if configured else []), *other_visits]
    assert assessment.call_count == (4 if configured else 3)
    assert resume_cli.call_count == 4
    with psycopg.connect(empty_database) as connection:
        assert connection.execute(
            "SELECT external_id, application_review_reason FROM candidatura.jobs ORDER BY external_id"
        ).fetchall() == [
            (listing.external_id, None if configured else reason), (other_listing.external_id, None),
        ]


def test_checks_destination_before_opening_next_form_screen(application_portals, selected_application):
    (listing_port, portal_port, outside_port), redirects, pages, _, requests = application_portals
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


def test_stops_when_portal_closes_job_after_collection_and_preserves_history(
    empty_database, application_portals, selected_application,
):
    (listing_port, portal_port, _), redirects, _, responses, requests = application_portals
    portal_origin = f"http://127.0.0.1:{portal_port}"
    listing, screening, assessment, resume_cli = selected_application
    readers = {JobSource.LINKEDIN_JOBS: lambda: [listing]}
    redirects[listing_port, "/vaga"] = f"{portal_origin}/formulario"
    settings = Settings(
        enabled_sources=[JobSource.LINKEDIN_JOBS],
        blocked_data=["RG", "CPF"],
        authorized_destinations=[portal_origin],
        requirements=[],
        preferences=[],
    )
    history_sql = """
        SELECT collected_at, application_closed_at, application_closed_reason, application_review_reason
        FROM candidatura.jobs WHERE source = %s AND external_id = %s
    """
    identity = (JobSource.LINKEDIN_JOBS.value, listing.external_id)
    with TestClient(create_app(source_readers=readers)) as client:
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        collected = client.post("/api/coletas")
        assert collected.status_code == 200, collected.text
        assert [job["external_id"] for job in collected.json()["new_jobs"]] == [listing.external_id]
    with psycopg.connect(empty_database, autocommit=True) as connection:
        initial = connection.execute(history_sql, identity).fetchone()
        assert initial[1:] == (None, None, None)
        assert read_http_application_page(f"{portal_origin}/formulario").field_labels == ("nome",)

        responses[portal_port, "/formulario"] = (HTTPStatus.GONE, {})
        app_options = {
            "source_readers": readers,
            "profile_screening": screening,
            "application_page_reader": read_http_application_page,
        }
        with TestClient(create_app(**app_options)) as client:
            failed = client.post("/api/coletas")
            assert failed.status_code == 502, failed.text
            assert failed.json() == {"detail": "O portal respondeu com HTTP 410."}
            assert connection.execute(history_sql, identity).fetchone() == initial

            responses[portal_port, "/formulario"] = (HTTPStatus.GONE, {"X-Job-Status": "closed"})
            result = client.post("/api/coletas")
            assert result.status_code == 200, result.text
            assert result.json()["new_jobs"] == []

        closed = connection.execute(history_sql, identity).fetchone()
        assert closed[0] == initial[0]
        assert closed[1] >= closed[0]
        assert closed[2:] == ("Vaga encerrada pelo portal (HTTP 410, X-Job-Status: closed).", None)
        expected_visits = [
            (portal_port, "GET", "/formulario"),
            (listing_port, "GET", "/vaga"), (portal_port, "GET", "/formulario"),
            (listing_port, "GET", "/vaga"), (portal_port, "GET", "/formulario"),
        ]
        assert requests == expected_visits

        with TestClient(create_app(**app_options)) as client:
            assert connection.execute(history_sql, identity).fetchone() == closed
            repeated = client.post("/api/coletas")
            assert repeated.status_code == 200, repeated.text
            assert repeated.json()["new_jobs"] == repeated.json()["eligible_jobs"] == []
        assert connection.execute(history_sql, identity).fetchone() == closed
    assert requests == expected_visits
    assert assessment.call_count == 2
    assert resume_cli.call_count == 2


@pytest.mark.parametrize("status", [HTTPStatus.NOT_FOUND, HTTPStatus.SERVICE_UNAVAILABLE])
def test_http_error_without_closure_signal_still_raises_navigation_error(application_portals, status):
    (_, portal_port, _), _, _, responses, requests = application_portals
    responses[portal_port, "/formulario"] = (status, {})

    with pytest.raises(ApplicationNavigationError, match=f"O portal respondeu com HTTP {status.value}"):
        read_http_application_page(f"http://127.0.0.1:{portal_port}/formulario")

    assert requests == [(portal_port, "GET", "/formulario")]


SUBMISSION_FORM = (
    '<form action="/enviar" method="post" enctype="multipart/form-data">'
    '<label>Apresentação <textarea name="apresentacao" required></textarea></label>'
    '<label>Currículo <input type="file" name="curriculo" required></label></form>'
)


@pytest.fixture
def submission_portal(application_portals, selected_application):
    (listing_port, portal_port, _), redirects, pages, _, _ = application_portals
    portal_origin = f"http://127.0.0.1:{portal_port}"
    listing, screening, _, _ = selected_application
    redirects[listing_port, "/vaga"] = f"{portal_origin}/formulario"
    pages[portal_port, "/formulario"] = (
        '<form><label>Pretensão salarial <input name="salario" required></label></form>'
        '<a rel="next" href="/revisar">Continuar</a>'
    )
    pages[portal_port, "/revisar"] = SUBMISSION_FORM
    settings = Settings(
        enabled_sources=[JobSource.LINKEDIN_JOBS], blocked_data=["RG", "CPF"],
        authorized_destinations=[portal_origin], requirements=[], preferences=[],
        application_answers=[
            {"question": "PRETENSÃO SALARIAL", "answer": "R$ 8.000"},
            {"question": "Apresentação", "answer": "Experiência com APIs."},
        ],
    )
    options = {
        "source_readers": {JobSource.LINKEDIN_JOBS: lambda: [listing]},
        "profile_screening": screening,
        "application_page_reader": read_http_application_page,
        "application_submitter": submit_simulated_application,
    }
    return options, settings


def attempt_history(database_url, external_id):
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            """
            SELECT application_attempt_id, application_resume_version_id, application_started_at,
                   application_confirmed_at, application_receipt
            FROM candidatura.jobs WHERE source = %s AND external_id = %s
            """,
            (JobSource.LINKEDIN_JOBS, external_id),
        ).fetchone()


def test_sends_only_the_checked_resume_of_the_released_job_and_preserves_the_receipt(
    empty_database, application_portals, application_posts, selected_application, submission_portal,
):
    (listing_port, portal_port, _), redirects, pages, _, requests = application_portals
    listing, screening, assessment, resume_cli = selected_application
    options, settings = submission_portal
    second_evidence = "Documentei a migração do catálogo."
    second_job = listing.model_copy(update={
        "external_id": "catalogo-2", "title": "Pessoa desenvolvedora de catálogo",
        "description": "Experiência com documentação de migrações.",
        "link": f"http://127.0.0.1:{listing_port}/outra-vaga",
    })
    options["profile_screening"] = screening.model_copy(update={"evidence": (*screening.evidence, second_evidence)})
    options["source_readers"][JobSource.LINKEDIN_JOBS] = lambda: [listing, second_job]
    resume_cli.side_effect = [
        *resume_cli.side_effect,
        ResumeDraft(claims=[{"text": second_evidence, "evidence": second_evidence}]),
        ResumeReview(reviews=[{"number": 1, "faithful": True}]),
    ]
    redirects[listing_port, "/outra-vaga"] = f"http://127.0.0.1:{portal_port}/outro-formulario"
    pages[portal_port, "/outro-formulario"] = SUBMISSION_FORM.replace(
        '<label>Currículo', '<label>CPF (opcional) <input name="documento"></label><label>Currículo'
    )
    received = []

    def confirm(handler):
        body = handler.rfile.read(int(handler.headers["Content-Length"]))
        content_type = handler.headers["Content-Type"].encode("ascii")
        multipart = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type + b"\r\n\r\n" + body
        )
        received.append((list(multipart.iter_parts()), attempt_history(empty_database, listing.external_id)))
        handler.send_response(HTTPStatus.CREATED)
        handler.send_header("X-Application-Receipt", "recebimento-001")
        handler.end_headers()

    application_posts[portal_port, "/enviar"] = confirm
    with TestClient(create_app(**options)) as client:
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        response = client.post("/coletas", follow_redirects=True)
        assert response.status_code == 200, response.text
        assert "CPF solicitado no formulário" in response.text
        versions = [
            client.get(
                "/api/curriculos", params={"source": JobSource.LINKEDIN_JOBS, "external_id": job.external_id}
            ).json()
            for job in (listing, second_job)
        ]

    version, other_version = versions
    assert version["fidelity_checked"] and other_version["fidelity_checked"]
    assert version["version_id"] != other_version["version_id"]
    [(parts, pending)] = received
    submitted_fields = {
        part.get_param("name", header="Content-Disposition"): part.get_payload(decode=True).decode("utf-8")
        for part in parts
    }
    assert submitted_fields == {
        "salario": "R$ 8.000", "apresentacao": "Experiência com APIs.",
        "curriculo": version["claims"][0]["text"] + "\n",
    }
    [attachment] = [part for part in parts if part.get_filename() is not None]
    assert attachment.get_filename() == "curriculo.txt"
    assert other_version["claims"][0]["text"] not in attachment.get_content()
    assert pending[0] is not None and str(pending[1]) == version["version_id"]
    assert pending[2] is not None and pending[3:] == (None, None)
    confirmed = attempt_history(empty_database, listing.external_id)
    assert confirmed[:3] == pending[:3]
    assert confirmed[3] >= confirmed[2] and confirmed[4] == "recebimento-001"
    assert attempt_history(empty_database, second_job.external_id) == (None,) * 5

    with TestClient(create_app(**options)) as client:
        repeated = client.post("/api/coletas")
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["new_jobs"] == repeated.json()["eligible_jobs"] == []
    assert attempt_history(empty_database, listing.external_id) == confirmed
    assert [visit for visit in requests if visit[1] == "POST"] == [(portal_port, "POST", "/enviar")]
    assert assessment.call_count == 2 and resume_cli.call_count == 4


@pytest.mark.parametrize("drop_response", [False, True], ids=["missing-receipt", "lost-response"])
def test_portal_receipt_is_required_and_unconfirmed_submission_stays_saved_on_restart(
    empty_database, application_portals, application_posts, selected_application, submission_portal, drop_response,
):
    (_, portal_port, _), _, _, _, requests = application_portals
    listing, _, _, _ = selected_application
    options, settings = submission_portal
    received = []

    def receive(handler):
        received.append(handler.rfile.read(int(handler.headers["Content-Length"])))
        if not drop_response:
            handler.send_response(HTTPStatus.CREATED)
            handler.end_headers()

    application_posts[portal_port, "/enviar"] = receive
    with TestClient(create_app(**options)) as client:
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        response = client.post("/api/coletas")
        assert response.status_code == 502, response.text
        assert "O portal não confirmou" in response.json()["detail"]

    pending = attempt_history(empty_database, listing.external_id)
    assert all(value is not None for value in pending[:3]) and pending[3:] == (None, None)
    with TestClient(create_app(**options)) as client:
        repeated = client.post("/api/coletas")
        assert repeated.status_code == 200, repeated.text
        assert repeated.json() == {
            "queried_sources": [JobSource.LINKEDIN_JOBS], "new_jobs": [], "eligible_jobs": [],
        }
    assert attempt_history(empty_database, listing.external_id) == pending
    assert len(received) == 1 and received[0]
    assert [visit for visit in requests if visit[1] == "POST"] == [(portal_port, "POST", "/enviar")]


def test_panel_reconstructs_each_application_after_restart(
    empty_database, application_portals, application_posts, selected_application, submission_portal,
):
    (listing_port, portal_port, _), redirects, pages, _, requests = application_portals
    listing, screening, assessment, resume_cli = selected_application
    options, settings = submission_portal
    under_review = listing.model_copy(update={
        "external_id": "analise&cpf", "title": "Pessoa desenvolvedora de catálogos & APIs",
        "link": f"http://127.0.0.1:{listing_port}/vaga-em-analise",
    })
    unconfirmed = listing.model_copy(update={
        "external_id": "envio-sem-confirmacao", "title": "Pessoa desenvolvedora Python",
        "link": f"http://127.0.0.1:{listing_port}/vaga-sem-confirmacao",
    })
    jobs = [listing, under_review, unconfirmed]
    options["source_readers"][JobSource.LINKEDIN_JOBS] = lambda: jobs
    claims = ["Desenvolvi APIs em Python.", "Implementei APIs em Python.", "Desenvolvi APIs internas em Python."]
    resume_cli.side_effect = [
        response for claim in claims for response in (
            ResumeDraft(claims=[{"text": claim, "evidence": screening.evidence[0]}]),
            ResumeReview(reviews=[{"number": 1, "faithful": True}]),
        )
    ]
    portal_origin = f"http://127.0.0.1:{portal_port}"
    redirects[listing_port, "/vaga-em-analise"] = f"{portal_origin}/revisar-cpf"
    redirects[listing_port, "/vaga-sem-confirmacao"] = f"{portal_origin}/revisar-sem-confirmacao"
    pages[portal_port, "/revisar-cpf"] = SUBMISSION_FORM.replace(
        '<label>Currículo', '<label>CPF (opcional) <input name="documento"></label><label>Currículo'
    )
    pages[portal_port, "/revisar-sem-confirmacao"] = SUBMISSION_FORM.replace(
        'action="/enviar"', 'action="/enviar-sem-confirmacao"'
    )
    received = {}
    receipt = "recebimento<&>017"

    def confirm(handler):
        received[handler.path] = handler.rfile.read(int(handler.headers["Content-Length"]))
        handler.send_response(HTTPStatus.CREATED)
        handler.send_header("X-Application-Receipt", receipt)
        handler.end_headers()

    def lose_confirmation(handler):
        received[handler.path] = handler.rfile.read(int(handler.headers["Content-Length"]))

    application_posts[portal_port, "/enviar"] = confirm
    application_posts[portal_port, "/enviar-sem-confirmacao"] = lose_confirmation
    with TestClient(create_app(**options)) as client:
        assert "Nenhuma vaga coletada." in client.get("/historico").text
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        failed_collection = client.post("/api/coletas")
        assert failed_collection.status_code == 502
        assert "O portal não confirmou" in failed_collection.json()["detail"]

    sent_attempt = attempt_history(empty_database, listing.external_id)
    unconfirmed_attempt = attempt_history(empty_database, unconfirmed.external_id)
    assert claims[0].encode() in received["/enviar"]
    assert claims[2].encode() in received["/enviar-sem-confirmacao"]

    with TestClient(create_app(**options)) as client:
        panel = client.get("/")
        [history_href] = re.findall(r'<a href="([^"]+)">Histórico de vagas</a>', panel.text)
        history = client.get(history_href)
        assert history.status_code == 200
        links = {
            unescape(title): unescape(href)
            for href, title in re.findall(r'<a href="(/historico/vaga\?[^"]+)">([^<]+)</a>', history.text)
        }
        assert links.keys() == {job.title for job in jobs}
        sent, pending, uncertain = [client.get(links[job.title]) for job in jobs]
        assert [response.status_code for response in (sent, pending, uncertain)] == [200, 200, 200]
        assert client.get(
            "/historico/vaga", params={"source": JobSource.LINKEDIN_JOBS, "external_id": "inexistente"},
        ).status_code == 404

        assert f"<dt>Fonte</dt><dd>{JobSource.LINKEDIN_JOBS}</dd>" in sent.text
        assert f"<dt>Link do anúncio</dt><dd>{escape(listing.link)}</dd>" in sent.text
        assert f"<dt>Motivo da seleção</dt><dd>{assessment.return_value.reason}</dd>" in sent.text
        assert f"<dt>Versão vinculada à tentativa</dt><dd>{sent_attempt[1]}</dd>" in sent.text
        assert f"<li>{claims[0]}</li>" in sent.text
        assert f"<dt>Tentativa</dt><dd>{sent_attempt[0]}</dd>" in sent.text
        assert "<dt>Situação</dt><dd>Enviada</dd>" in sent.text
        assert f"<dt>Comprovante</dt><dd>{escape(receipt)}</dd>" in sent.text

        assert f"<h1>{escape(under_review.title)}</h1>" in pending.text
        assert "<dt>Situação</dt><dd>Aguardando análise</dd>" in pending.text
        assert "<dt>Motivo da análise</dt><dd>CPF solicitado no formulário</dd>" in pending.text
        assert "<dt>Tentativa</dt>" not in pending.text

        assert "<dt>Situação</dt><dd>Sem confirmação</dd>" in uncertain.text
        assert f"<dt>Tentativa</dt><dd>{unconfirmed_attempt[0]}</dd>" in uncertain.text
        assert f"<dt>Versão vinculada à tentativa</dt><dd>{unconfirmed_attempt[1]}</dd>" in uncertain.text
        assert "<dt>Comprovante</dt>" not in uncertain.text

        repeated = client.post("/api/coletas")
        assert repeated.status_code == 200
        assert repeated.json()["new_jobs"] == repeated.json()["eligible_jobs"] == []
        for job, previous in zip(jobs, (sent, pending, uncertain)):
            assert client.get(links[job.title]).text == previous.text

    assert [visit for visit in requests if visit[1] == "POST"] == [
        (portal_port, "POST", "/enviar"), (portal_port, "POST", "/enviar-sem-confirmacao"),
    ]


def test_overlapping_collections_send_at_most_once_when_the_portal_disconnects(
    empty_database, application_portals, application_posts, selected_application, submission_portal, monkeypatch,
):
    (_, portal_port, _), _, _, _, requests = application_portals
    listing, _, _, _ = selected_application
    options, settings = submission_portal
    both_ready_to_check = Barrier(2, timeout=10)
    other_check_finished = Event()
    check_destination = collection.check_application_destination
    received = []

    def check_in_parallel(*args, **kwargs):
        # As duas coletas já selecionaram a vaga antes de qualquer tentativa.
        both_ready_to_check.wait()
        check_destination(*args, **kwargs)
        other_check_finished.set()

    def receive_without_reply(handler):
        body = handler.rfile.read(int(handler.headers["Content-Length"]))
        pending = attempt_history(empty_database, listing.external_id)
        finished_before_disconnect = other_check_finished.wait(timeout=3)
        received.append((body, pending, finished_before_disconnect))

    monkeypatch.setattr(collection, "check_application_destination", check_in_parallel)
    application_posts[portal_port, "/enviar"] = receive_without_reply

    with (
        TestClient(create_app(**options)) as first,
        TestClient(create_app(**options)) as second,
        ThreadPoolExecutor(max_workers=2) as workers,
    ):
        assert first.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        futures = [workers.submit(client.post, "/api/coletas") for client in (first, second)]
        responses = [future.result(timeout=15) for future in futures]

    assert sorted(response.status_code for response in responses) == [200, 502]
    [failed] = [response for response in responses if response.status_code == 502]
    assert "O portal não confirmou" in failed.json()["detail"]
    [(body, pending, finished_before_disconnect)] = received
    assert body
    assert finished_before_disconnect
    assert all(value is not None for value in pending[:3]) and pending[3:] == (None, None)
    assert attempt_history(empty_database, listing.external_id) == pending
    assert [visit for visit in requests if visit[1] == "POST"] == [(portal_port, "POST", "/enviar")]


def test_checks_form_action_authorization_before_registering_an_attempt(
    empty_database, application_portals, selected_application, submission_portal,
):
    (_, portal_port, refused_port), _, pages, _, requests = application_portals
    listing, _, _, _ = selected_application
    options, settings = submission_portal
    refused_origin = f"http://127.0.0.1:{refused_port}"
    pages[portal_port, "/revisar"] = SUBMISSION_FORM.replace("/enviar", f"{refused_origin}/enviar")

    with TestClient(create_app(**options)) as client:
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        response = client.post("/coletas", follow_redirects=True)
        assert response.status_code == 200, response.text
        assert f"Destino de candidatura não autorizado: {refused_origin}" in response.text

    assert all(port != refused_port and method == "GET" for port, method, _ in requests)
    assert attempt_history(empty_database, listing.external_id) == (None,) * 5


def test_applies_latest_blocked_data_to_previous_form_screens_before_sending(
    empty_database, application_portals, selected_application, submission_portal,
):
    (_, portal_port, _), _, _, _, requests = application_portals
    listing, _, _, _ = selected_application
    options, settings = submission_portal

    def read_page(url):
        if url == f"http://127.0.0.1:{portal_port}/revisar":
            write_settings(empty_database, settings.model_copy(update={"blocked_data": ["Pretensão salarial"]}))
        return read_http_application_page(url)

    options["application_page_reader"] = read_page
    with TestClient(create_app(**options)) as client:
        assert client.put("/api/configuracoes", json=settings.model_dump(mode="json")).status_code == 204
        response = client.post("/coletas", follow_redirects=True)
        assert response.status_code == 200, response.text
        assert "Dados bloqueados solicitados no formulário: Pretensão salarial" in response.text

    assert (portal_port, "GET", "/revisar") in requests
    assert all(method == "GET" for _, method, _ in requests)
    assert attempt_history(empty_database, listing.external_id) == (None,) * 5
