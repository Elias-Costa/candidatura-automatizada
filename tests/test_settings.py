import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import read_settings


def test_settings_menu_preserves_edits_after_restart(
    empty_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    initial_settings = {
        "enabled_sources": ["LinkedIn Jobs", "Programathor"],
        "authorized_destinations": [],
        "requirements": [],
        "preferences": [],
    }
    edited_settings = {
        "enabled_sources": ["Programathor"],
        "publication_period": "15d",
        "authorized_destinations": ["https://www.linkedin.com"],
        "requirements": ["Trabalho remoto"],
        "preferences": ["Horário flexível"],
        "requirement_options": ["Trabalho remoto"],
        "preference_options": ["Equipe de P&D", "Horário flexível"],
        "application_answers": [
            {"question": "Qual é sua pretensão salarial?", "answer": "R$ 7.000"},
            {"question": "Você pode trabalhar aos sábados?", "answer": "Somente das 8h às 12h."},
        ],
    }

    with TestClient(create_app()) as client:
        initial_menu = client.get("/")
        assert initial_menu.status_code == 200
        assert initial_menu.text.count('name="enabled_sources"') == 12
        assert '<option value="7d" selected>Últimos 7 dias</option>' in initial_menu.text
        assert " checked>" not in initial_menu.text
        assert initial_menu.text.count('value="Trabalho remoto"') == 2
        assert "Filtro de dados no anúncio" not in initial_menu.text
        assert 'name="authorized_destinations"' not in initial_menu.text
        assert "Respostas a perguntas obrigatórias" not in initial_menu.text

        assert client.put("/api/configuracoes", json=initial_settings).status_code == 204
        enabled_menu = client.get("/").text
        assert 'value="LinkedIn Jobs" checked' in enabled_menu
        assert 'value="Programathor" checked' in enabled_menu

        assert client.put("/api/configuracoes", json=edited_settings).status_code == 204

        invalid_settings = {**edited_settings, "enabled_sources": ["Fonte desconhecida"]}
        assert client.put("/api/configuracoes", json=invalid_settings).status_code == 422
        assert client.put("/api/configuracoes", json={**edited_settings, "publication_period": "90d"}).status_code == 422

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
        assert '<option value="15d" selected>Últimos 15 dias</option>' in restarted_menu.text
        assert restarted_menu.text.count(" checked>") == 3
        assert 'value="Programathor" checked' in restarted_menu.text
        assert 'value="LinkedIn Jobs">' in restarted_menu.text
        assert 'value="Trabalho remoto" checked' in restarted_menu.text
        assert restarted_menu.text.count('value="Trabalho remoto"') == 1
        assert 'value="Equipe de P&amp;D">' in restarted_menu.text
        assert 'value="Horário flexível" checked' in restarted_menu.text
        panel_settings = {
            key: value for key, value in edited_settings.items()
            if key not in {"application_answers", "authorized_destinations", "publication_period"}
        }
        assert client.put("/api/configuracoes", json=panel_settings).status_code == 204
        assert read_settings(empty_database).model_dump(mode="json") == edited_settings

        assert client.put("/api/configuracoes", json={**edited_settings, "application_answers": []}).status_code == 204
        assert read_settings(empty_database).application_answers == []
