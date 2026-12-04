import os
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo


@pytest.fixture(autouse=True)
def clear_local_profile_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CANDIDATURA_PROFILE_FILE", raising=False)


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
