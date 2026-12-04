import re
from collections.abc import Iterator
from html import escape, unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock
from urllib.request import urlopen

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import JobSource
from app.simulated_sources import read_simulated_programathor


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


def test_panel_opens_the_pending_job_and_preserves_it_after_restart_and_collection(
    empty_database: str,
    monkeypatch: pytest.MonkeyPatch,
    simulated_portal: tuple[str, list[tuple[str, str]]],
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    link, portal_requests = simulated_portal
    [listing] = read_simulated_programathor()
    listing = listing.model_copy(update={"link": link, "company": "Pesquisa & Tecnologia"})
    eligible_listing = listing.model_copy(
        update={"external_id": "elegivel", "title": "Vaga elegível", "description": "Desenvolvimento web."}
    )
    enabled_reader = Mock(return_value=[listing, eligible_listing])
    disabled_reader = Mock(return_value=[])
    readers = {JobSource.PROGRAMATHOR: enabled_reader, JobSource.LINKEDIN_JOBS: disabled_reader}
    settings = {
        "enabled_sources": ["Programathor"],
        "blocked_data": ["RG", "CPF", "CNH"],
        "authorized_destinations": [],
        "requirements": [],
        "preferences": [],
    }

    with TestClient(create_app(source_readers=readers)) as client:
        panel = client.get("/")
        assert panel.status_code == 200
        assert "Nenhuma vaga aguardando análise." in panel.text
        [collection_action] = re.findall(r'<form action="([^"]+)" method="post">', panel.text)
        assert client.put("/api/configuracoes", json=settings).status_code == 204

        collected_panel = client.post(collection_action, follow_redirects=True)
        assert collected_panel.status_code == 200
        [redirect] = collected_panel.history
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/#vagas-para-analisar"
        assert "Vagas para analisar</h2>" in collected_panel.text
        assert "Vaga elegível" not in collected_panel.text
        assert "Pesquisa &amp; Tecnologia" in collected_panel.text
        assert "Dados bloqueados solicitados no anúncio: RG" in collected_panel.text
        [job_href] = re.findall(r'<h3><a href="([^"]+)">', collected_panel.text)
        assert job_href == escape(link)
        assert listing.title in collected_panel.text
        with urlopen(unescape(job_href), timeout=5) as response:
            assert response.status == 200
            assert b"Vaga no portal simulado" in response.read()
        enabled_reader.assert_called_once_with()

    history_query = "SELECT * FROM candidatura.jobs ORDER BY source, external_id"
    with psycopg.connect(empty_database) as connection:
        original_history = connection.execute(history_query).fetchall()
    assert len(original_history) == 2

    with TestClient(create_app(source_readers=readers)) as client:
        restarted_panel = client.get("/")
        assert restarted_panel.text == collected_panel.text
        repeated_panel = client.post(collection_action, follow_redirects=True)
        assert repeated_panel.status_code == 200
        assert repeated_panel.text == collected_panel.text

    with psycopg.connect(empty_database) as connection:
        assert connection.execute(history_query).fetchall() == original_history

    assert enabled_reader.call_count == 2
    disabled_reader.assert_not_called()
    assert portal_requests == [("GET", "/vaga?origem=teste&id=1")]
