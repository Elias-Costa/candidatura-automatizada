import json
from io import StringIO
from queue import Queue
from subprocess import CompletedProcess, PIPE, DEVNULL
from threading import Event
from time import monotonic, sleep
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app import codex_cli, main


AUTH_URL = "https://auth.openai.com/oauth/authorize?state=ficticio"


@pytest.fixture
def local_app(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "database-for-route-tests")
    monkeypatch.setattr(main, "initialize_database", lambda _url: None)
    return main.create_app()


@pytest.fixture
def fake_login(monkeypatch):
    executable = "codex-ficticio.exe"
    monkeypatch.setattr(codex_cli, "find_codex", lambda: executable)
    signed_in = Event()
    requests = []
    replies = []

    def status(command, **kwargs):
        assert command == [executable, "-c", codex_cli.AUTH_STORE, "login", "status"]
        assert not codex_cli.AUTH_AND_PROVIDER_OVERRIDES.intersection(kwargs["env"])
        return CompletedProcess(
            command, 0 if signed_in.is_set() else 1,
            "Logged in using ChatGPT\n" if signed_in.is_set() else "Not logged in\n", "",
        )

    def install_server(*, auth_url=AUTH_URL):
        def start(command, **kwargs):
            assert command[:2] == [executable, "app-server"]
            assert codex_cli.AUTH_STORE in command and codex_cli.CHATGPT_URL in command
            assert (kwargs["stdin"], kwargs["stdout"], kwargs["stderr"]) == (PIPE, PIPE, DEVNULL)
            assert not codex_cli.AUTH_AND_PROVIDER_OVERRIDES.intersection(kwargs["env"])
            inbox = Queue()
            inbox.put('{"id":1,"result":{}}\n')
            inbox.put(json.dumps({
                "id": 2, "result": {"type": "chatgpt", "loginId": "login-ficticio", "authUrl": auth_url},
            }) + "\n")
            process = MagicMock()
            process.stdin = StringIO()
            process.stdout = iter(inbox.get, None)
            process.poll.return_value = None
            process.kill.side_effect = lambda: inbox.put(None)
            process.__enter__.return_value = process
            process.__exit__.side_effect = lambda *_: requests.append([
                json.loads(line) for line in process.stdin.getvalue().splitlines()
            ])
            replies.append(inbox)
            return process

        monkeypatch.setattr(codex_cli.subprocess, "Popen", start)

    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")
    monkeypatch.setenv("CODEX_ACCESS_TOKEN", "token-ficticio")
    monkeypatch.setattr(codex_cli.subprocess, "run", status)
    install_server()
    return signed_in, requests, replies, install_server


def _wait_for(client, expected):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = client.get("/api/codex")
        assert response.status_code == 200, response.text
        state = response.json()
        if state["status"] == expected:
            return state
        sleep(0.01)
    pytest.fail(f"Esperava {expected}. Último estado: {state}")


def _notify(inbox, success, login_id="login-ficticio"):
    inbox.put(json.dumps({
        "method": "account/login/completed",
        "params": {"loginId": login_id, "success": success, "error": None},
    }) + "\n")


def test_connects_from_local_panel_and_reuses_the_cli_login_after_restart(local_app, fake_login):
    signed_in, requests, replies, _ = fake_login
    with TestClient(local_app, base_url="http://127.0.0.1:8000") as client:
        response = client.get("/api/codex")
        assert response.json() == {"status": "disconnected", "auth_url": None}
        assert response.headers["cache-control"] == "no-store"
        started = client.post("/api/codex/conectar", json={})
        assert started.json()["status"] == "starting"
        assert started.headers["cache-control"] == "no-store"
        assert _wait_for(client, "awaiting_browser") == {"status": "awaiting_browser", "auth_url": AUTH_URL}

        _notify(replies[0], False, login_id="outro-login")
        assert client.post("/api/codex/conectar", json={}).json()["auth_url"] == AUTH_URL
        assert len(replies) == 1
        signed_in.set()
        _notify(replies[0], True)
        assert _wait_for(client, "connected")["auth_url"] is None
        assert [message["method"] for message in requests[0]] == [
            "initialize", "initialized", "account/login/start",
        ]
        assert requests[0][-1]["params"] == {"type": "chatgpt"}

    with TestClient(local_app, base_url="http://localhost:8000") as client:
        assert client.get("/api/codex").json()["status"] == "connected"
        assert client.post("/api/codex/conectar", json={}).json()["status"] == "connected"
    assert len(replies) == 1


def test_failed_login_can_be_retried_and_closing_the_app_stops_the_pending_cli(local_app, fake_login):
    _, requests, replies, _ = fake_login
    with TestClient(local_app, base_url="http://localhost") as client:
        client.post("/api/codex/conectar", json={})
        _wait_for(client, "awaiting_browser")
        _notify(replies[0], False)
        assert _wait_for(client, "error")["auth_url"] is None
        client.post("/api/codex/conectar", json={})
        _wait_for(client, "awaiting_browser")
    assert len(requests) == 2


def test_missing_cli_and_external_connections(local_app, monkeypatch):
    monkeypatch.setattr(codex_cli, "find_codex", lambda: None)
    with TestClient(local_app, base_url="http://127.0.0.1:8000") as client:
        assert client.get("/api/codex").json() == {"status": "unavailable", "auth_url": None}
        assert client.post("/api/codex/conectar", json={}).json()["status"] == "unavailable"
        assert client.post("/api/codex/conectar", json={"password": "ficticia"}).status_code == 422
        external = client.post("/api/codex/conectar", json={}, headers={"Origin": "https://externo.example"})
        assert external.status_code == 403
        assert client.get("/api/codex", headers={"Host": "externo.example"}).status_code == 403


def test_rejects_an_authentication_url_outside_the_official_domains(local_app, fake_login):
    _, _, _, install_server = fake_login
    install_server(auth_url="https://externo.example/login")
    with TestClient(local_app, base_url="http://localhost") as client:
        client.post("/api/codex/conectar", json={})
        assert _wait_for(client, "error")["auth_url"] is None
