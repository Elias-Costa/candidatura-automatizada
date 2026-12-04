import json
import re
from html import unescape

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


def _menu_answers(markup: str) -> list[dict[str, str]]:
    match = re.search(r'id="application-answers" data-answers="([^"]*)"', markup)
    assert match is not None
    return json.loads(unescape(match[1]))


def test_settings_menu_preserves_edits_after_restart(
    empty_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    initial_settings = {
        "enabled_sources": ["LinkedIn Jobs", "Programathor"],
        "blocked_data": ["RG", "CPF"],
        "authorized_destinations": [],
        "requirements": [],
        "preferences": [],
    }
    edited_settings = {
        "enabled_sources": ["Programathor"],
        "blocked_data": ["RG", "CPF", "CNH"],
        "authorized_destinations": ["https://www.linkedin.com"],
        "requirements": ["Trabalho remoto"],
        "preferences": ["Equipe de P&D", "Horário flexível"],
        "application_answers": [
            {"question": "Qual é sua pretensão salarial?", "answer": "R$ 7.000"},
            {"question": "Você pode trabalhar aos sábados?", "answer": "Somente das 8h às 12h."},
        ],
    }

    with TestClient(create_app()) as client:
        initial_menu = client.get("/")
        assert initial_menu.status_code == 200
        assert initial_menu.text.count('name="enabled_sources"') == 12
        assert " checked>" not in initial_menu.text
        assert 'name="blocked_data">RG\nCPF</textarea>' in initial_menu.text
        assert 'name="authorized_destinations"></textarea>' in initial_menu.text
        assert _menu_answers(initial_menu.text) == []

        assert client.put("/api/configuracoes", json=initial_settings).status_code == 204
        enabled_menu = client.get("/").text
        assert 'value="LinkedIn Jobs" checked' in enabled_menu
        assert 'value="Programathor" checked' in enabled_menu
        assert 'name="authorized_destinations"></textarea>' in enabled_menu

        assert client.put("/api/configuracoes", json=edited_settings).status_code == 204

        invalid_settings = {**edited_settings, "enabled_sources": ["Fonte desconhecida"]}
        assert client.put("/api/configuracoes", json=invalid_settings).status_code == 422

        for invalid_answer in [
            {"question": "QUAL É SUA PRETENSÃO SALARIAL?", "answer": "Outra resposta"},
            {"question": "Pode viajar?", "answer": "  "},
        ]:
            invalid_settings = {
                **edited_settings, "application_answers": [*edited_settings["application_answers"], invalid_answer],
            }
            assert client.put("/api/configuracoes", json=invalid_settings).status_code == 422

    with TestClient(create_app()) as client:
        restarted_menu = client.get("/")
        assert restarted_menu.status_code == 200
        assert restarted_menu.text.count(" checked>") == 1
        assert 'value="Programathor" checked' in restarted_menu.text
        assert 'value="LinkedIn Jobs">' in restarted_menu.text
        assert 'name="blocked_data">RG\nCPF\nCNH</textarea>' in restarted_menu.text
        assert (
            'name="authorized_destinations">https://www.linkedin.com</textarea>'
            in restarted_menu.text
        )
        assert 'name="requirements">Trabalho remoto</textarea>' in restarted_menu.text
        assert (
            'name="preferences">Equipe de P&amp;D\nHorário flexível</textarea>'
            in restarted_menu.text
        )
        assert _menu_answers(restarted_menu.text) == edited_settings["application_answers"]

        previous_format = {key: value for key, value in edited_settings.items() if key != "application_answers"}
        assert client.put("/api/configuracoes", json=previous_format).status_code == 204
        assert _menu_answers(client.get("/").text) == edited_settings["application_answers"]

        assert client.put("/api/configuracoes", json={**edited_settings, "application_answers": []}).status_code == 204
        assert _menu_answers(client.get("/").text) == []
