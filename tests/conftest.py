import os
from base64 import b64encode
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Thread
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from reportlab.pdfgen import canvas

from app import profile_screening
from app.profile_screening import PreparedSearch, ProfileScreening, prepare_profile


@pytest.fixture(autouse=True)
def simulated_profile_preparation(monkeypatch):
    def prepare(screening: ProfileScreening) -> PreparedSearch:
        return PreparedSearch(focus=screening.selection_condition, evidence=list(screening.evidence))

    monkeypatch.setattr(profile_screening, "prepare_profile", prepare)
    return prepare_profile


@pytest.fixture
def pdf_resume():
    def make_pdf(name: str, *lines: str) -> dict[str, str]:
        buffer = BytesIO()
        pdf = canvas.Canvas(buffer)
        for index, line in enumerate(lines):
            pdf.drawString(36, 800 - 18 * index, line)
        pdf.showPage()
        pdf.save()
        return {"name": name, "data": b64encode(buffer.getvalue()).decode("ascii")}

    return make_pdf


@pytest.fixture
def screening(monkeypatch: pytest.MonkeyPatch) -> ProfileScreening:
    evidence = "Implementei integrações na Empresa Fictícia."
    monkeypatch.setattr(
        profile_screening, "run_codex", lambda _prompt, model: model(
            decision="discarded", reason="Perfil fictício para testar a coleta.", evidence=[evidence],
        ),
    )
    return ProfileScreening(selection_condition="Experiência com a função da vaga.", evidence=(evidence,))


@pytest.fixture
def downgrade_profile_schema():
    def downgrade(connection: psycopg.Connection) -> None:
        connection.execute("DROP TABLE candidatura.candidate_profile")
        connection.execute("ALTER TABLE candidatura.profile_assessments DROP COLUMN profile_revision")
        connection.execute(
            "ALTER TABLE candidatura.settings DROP COLUMN requirement_options, DROP COLUMN preference_options, "
            "DROP COLUMN publication_period"
        )
        connection.execute("ALTER TABLE candidatura.jobs DROP COLUMN published_at")
        connection.execute("DELETE FROM candidatura.schema_migrations WHERE version >= 18")

    return downgrade


@pytest.fixture
def empty_database() -> Iterator[str]:
    maintenance_url = os.environ.get("TEST_DATABASE_URL")
    if not maintenance_url:
        pytest.fail("Defina TEST_DATABASE_URL para o PostgreSQL local de teste.")

    database_name = f"candidatura_teste_{uuid4().hex}"
    identifier = sql.Identifier(database_name)
    with psycopg.connect(maintenance_url, autocommit=True, connect_timeout=5) as connection:
        connection.execute(
            sql.SQL("CREATE DATABASE {} WITH TEMPLATE template0").format(identifier)
        )
        try:
            yield make_conninfo(maintenance_url, dbname=database_name)
        finally:
            connection.execute(sql.SQL("DROP DATABASE {}").format(identifier))


@pytest.fixture
def simulated_portal() -> Iterator[tuple[str, list[tuple[str, str]]]]:
    requests = []
    listing_path = "/vaga?origem=teste&id=1"

    class PortalHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(("GET", self.path))
            self.send_response(200 if self.path == listing_path else 404)
            self.end_headers()
            self.wfile.write(b"<h1>Vaga no portal simulado</h1>")

        def do_POST(self) -> None:
            requests.append(("POST", self.path))
            self.send_response(204)
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), PortalHandler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{listing_path}", requests
        finally:
            server.shutdown()
            thread.join()
