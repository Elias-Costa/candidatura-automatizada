import json
import re
from html import escape, unescape
from unittest.mock import Mock
from urllib.request import urlopen

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import profile_screening
from app.main import create_app
from app.settings import JobSource
from app.simulated_sources import read_simulated_programathor
from app.triage import REMOTE_MODE_MISSING_REASON, WorkMode


def test_panel_opens_the_pending_job_and_preserves_it_after_restart_and_collection(
    empty_database: str,
    monkeypatch: pytest.MonkeyPatch,
    screening,
    simulated_portal: tuple[str, list[tuple[str, str]]],
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    link, portal_requests = simulated_portal
    [listing] = read_simulated_programathor()
    listing = listing.model_copy(update={"link": link, "company": "Pesquisa & Tecnologia"})
    eligible_listing = listing.model_copy(
        update={"external_id": "elegivel", "title": "Vaga elegível", "description": "Desenvolvimento web.", "work_mode": WorkMode.REMOTE}
    )

    def evaluate_profile(prompt, model):
        listing_data = json.loads(prompt.split("\n\n", 1)[1])["vaga"]
        return model(
            decision="selected" if listing_data["work_mode"] is None else "discarded",
            reason="Parecer de aderência da vaga fictícia.", evidence=list(screening.evidence),
        )

    monkeypatch.setattr(profile_screening, "run_codex", evaluate_profile)
    enabled_reader = Mock(return_value=[listing, eligible_listing])
    disabled_reader = Mock(return_value=[])
    readers = {JobSource.PROGRAMATHOR: enabled_reader, JobSource.LINKEDIN_JOBS: disabled_reader}
    settings = {
        "enabled_sources": ["Programathor"],
        "authorized_destinations": [],
        "requirements": ["Trabalho remoto"],
        "preferences": [],
    }

    with TestClient(create_app(source_readers=readers, profile_screening=screening)) as client:
        panel = client.get("/")
        assert panel.status_code == 200
        assert "Nenhuma vaga aguardando análise." in panel.text
        [collection_action] = re.findall(r'<form action="([^"]+)" method="post" ', panel.text)
        assert client.put("/api/configuracoes", json=settings).status_code == 204

        browser = {"Accept": "text/html"}
        collected_panel = client.post(collection_action, headers=browser, follow_redirects=True)
        assert collected_panel.status_code == 200
        [redirect] = collected_panel.history
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/?busca=concluida#resultado-da-acao"
        assert "Busca concluída." in collected_panel.text
        assert "Vagas para analisar</h2>" in collected_panel.text
        assert collected_panel.text.index('id="vagas-para-analisar"') < collected_panel.text.index('id="configuracoes"')
        assert "Vaga elegível" not in collected_panel.text
        assert "Pesquisa &amp; Tecnologia" in collected_panel.text
        assert REMOTE_MODE_MISSING_REASON in collected_panel.text
        [detail_href] = re.findall(r'<h3 class="job-title"><a href="([^"]+)">', collected_panel.text)
        detail = client.get(unescape(detail_href))
        assert detail.status_code == 200
        assert "Programathor" in detail.text
        assert REMOTE_MODE_MISSING_REASON in detail.text
        [job_href] = re.findall(r'<a href="([^"]+)">Abrir anúncio</a>', collected_panel.text)
        assert job_href == escape(link)
        assert listing.title in collected_panel.text
        with urlopen(unescape(job_href), timeout=5) as response:
            assert response.status == 200
            assert b"Vaga no portal simulado" in response.read()
        enabled_reader.assert_called_once_with()
        panel_after_collection = client.get("/").text

    history_query = "SELECT * FROM candidatura.jobs ORDER BY source, external_id"
    with psycopg.connect(empty_database) as connection:
        original_history = connection.execute(history_query).fetchall()
    assert len(original_history) == 2

    with TestClient(create_app(source_readers=readers, profile_screening=screening)) as client:
        restarted_panel = client.get("/")
        assert restarted_panel.text == panel_after_collection
        repeated_panel = client.post(collection_action, follow_redirects=True)
        assert repeated_panel.status_code == 200
        assert repeated_panel.text == panel_after_collection

    with psycopg.connect(empty_database) as connection:
        assert connection.execute(history_query).fetchall() == original_history

    assert enabled_reader.call_count == 2
    disabled_reader.assert_not_called()
    assert portal_requests == [("GET", "/vaga?origem=teste&id=1")]
