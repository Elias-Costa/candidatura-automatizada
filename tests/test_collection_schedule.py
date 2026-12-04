from datetime import datetime
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import collection_schedule
from app.application_navigation import read_http_application_page, submit_simulated_application
from app.main import create_app
from app.settings import JobSource
from app.simulated_sources import read_simulated_programathor


def wait_for_panel(client: TestClient, message: str) -> str:
    deadline = monotonic() + 8
    while True:
        panel = client.get("/").text
        if message in panel:
            return panel
        assert monotonic() < deadline, f"O painel não exibiu {message!r}."
        sleep(0.05)


def test_daily_schedule_shares_manual_triage_and_preserves_result_on_restart(
    empty_database: str,
    monkeypatch: pytest.MonkeyPatch,
    simulated_portal: tuple[str, list[tuple[str, str]]],
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    monkeypatch.setenv("CANDIDATURA_DAILY_COLLECTION_TIME", "09:00")
    now = datetime(2030, 12, 2, 8, 59).astimezone()
    monkeypatch.setattr(collection_schedule, "local_now", lambda: now)

    link, portal_requests = simulated_portal
    [listing] = read_simulated_programathor()
    enabled_reader = Mock(return_value=[listing.model_copy(update={"link": link})])
    disabled_reader = Mock(return_value=[])
    app_options = {
        "source_readers": {
            JobSource.PROGRAMATHOR: enabled_reader,
            JobSource.LINKEDIN_JOBS: disabled_reader,
        },
        "application_page_reader": read_http_application_page,
        "application_submitter": submit_simulated_application,
    }
    settings = {
        "enabled_sources": ["Programathor"],
        "blocked_data": ["RG", "CPF"],
        "authorized_destinations": [],
        "requirements": [],
        "preferences": [],
    }

    with TestClient(create_app(**app_options)) as client:
        assert client.put("/api/configuracoes", json=settings).status_code == 204
        panel = client.get("/").text
        assert "Horário diário às 09:00 no fuso da máquina." in panel
        assert "Nenhuma varredura agendada registrada." in panel
        enabled_reader.assert_not_called()

        now = now.replace(hour=9, minute=0)
        first_panel = wait_for_panel(client, "Varredura concluída com 1 vaga nova.")
        assert "Último disparo em 02/12/2030 às 09:00." in first_panel
        assert "Fontes consultadas — Programathor" in first_panel
        assert "Dados bloqueados solicitados no anúncio: RG" in first_panel
        enabled_reader.assert_called_once_with()

    restart_tick = Event()
    run_daily_collection = collection_schedule.run_daily_collection

    def observe_tick(*args):
        run_daily_collection(*args)
        restart_tick.set()

    monkeypatch.setattr(collection_schedule, "run_daily_collection", observe_tick)
    with TestClient(create_app(**app_options)) as client:
        assert restart_tick.wait(timeout=8)
        assert client.get("/").text == first_panel
        enabled_reader.assert_called_once_with()

        now = now.replace(day=3)
        second_panel = wait_for_panel(client, "Varredura concluída com 0 vagas novas.")
        assert "Último disparo em 03/12/2030 às 09:00." in second_panel
        assert "Fontes consultadas — Programathor" in second_panel
        assert second_panel.count("Dados bloqueados solicitados no anúncio: RG") == 1

    assert enabled_reader.call_count == 2
    disabled_reader.assert_not_called()
    assert portal_requests == []
    with psycopg.connect(empty_database) as connection:
        assert connection.execute(
            "SELECT count(*), count(application_attempt_id) FROM candidatura.jobs"
        ).fetchone() == (1, 0)
