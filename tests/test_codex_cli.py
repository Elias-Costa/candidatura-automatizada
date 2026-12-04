import json
import subprocess
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict

from app import codex_cli


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cargo: str
    evidencia: str


PROMPT = (
    "Vaga fictícia: Pessoa desenvolvedora Python. "
    "Perfil fictício: Desenvolveu uma API em Python. "
    "Copie o cargo e o trecho do perfil que cita Python."
)
VALID_OUTPUT = {
    "cargo": "Pessoa desenvolvedora Python",
    "evidencia": "Desenvolveu uma API em Python.",
}


@pytest.fixture
def simulate_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    executable = str(tmp_path / "codex.exe")
    monkeypatch.setattr(codex_cli.shutil, "which", lambda _: executable)

    def simulate(
        *,
        answer: str | None = json.dumps(VALID_OUTPUT),
        login: str = "Logged in using ChatGPT",
        login_code: int = 0,
        exit_code: int = 0,
        times_out: bool = False,
        events: str = "",
    ) -> list[list[str]]:
        calls = []

        def run(command, *, cwd, env, input, capture_output, encoding, errors, timeout):
            calls.append(command)
            assert command[0] == executable
            assert capture_output and encoding == "utf-8" and timeout > 0
            for name in ("CODEX_ACCESS_TOKEN", "CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
                assert name not in env
            if command[-2:] == ["login", "status"]:
                assert input == ""
                return subprocess.CompletedProcess(command, login_code, "", f"warning\n{login}\n")

            assert command[-1] == "-"
            assert input == PROMPT
            assert "--ignore-user-config" in command
            assert "--ephemeral" in command
            assert "--json" in command
            assert command[command.index("--sandbox") + 1] == "read-only"
            assert command[command.index("-a") + 1] == "never"
            assert calls[0][2] == command[command.index("-c") + 1]
            schema = Path(command[command.index("--output-schema") + 1])
            output = Path(command[command.index("--output-last-message") + 1])
            assert schema.parent == output.parent == cwd
            assert json.loads(schema.read_text(encoding="utf-8")) == Evidence.model_json_schema()
            if times_out:
                raise subprocess.TimeoutExpired(command, timeout)
            if answer is not None:
                output.write_text(answer, encoding="utf-8")
            return subprocess.CompletedProcess(command, exit_code, events, "")

        monkeypatch.setattr(codex_cli.subprocess, "run", run)
        return calls

    return simulate


def test_returns_typed_answer_from_the_fake_cli(simulate_cli, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")
    monkeypatch.setenv("CODEX_API_KEY", "chave-ficticia")
    monkeypatch.setenv("CODEX_ACCESS_TOKEN", "token-ficticio")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example")
    calls = simulate_cli()

    assert codex_cli.run_codex(PROMPT, Evidence) == Evidence(**VALID_OUTPUT)
    assert len(calls) == 2
    output = Path(calls[1][calls[1].index("--output-last-message") + 1])
    assert not output.parent.exists()


@pytest.mark.parametrize("answer", ["texto", '{"cargo": 123}', '{"cargo": 123, "evidencia": "x"}'])
def test_rejects_invalid_answer_from_the_fake_cli(simulate_cli, answer: str):
    simulate_cli(answer=answer)

    with pytest.raises(codex_cli.CodexCliError, match="esquema esperado"):
        codex_cli.run_codex(PROMPT, Evidence)


def test_rejects_missing_answer_from_the_fake_cli(simulate_cli):
    simulate_cli(answer=None)

    with pytest.raises(codex_cli.CodexCliError, match="arquivo de resposta"):
        codex_cli.run_codex(PROMPT, Evidence)


def test_rejects_even_a_valid_answer_if_the_fake_cli_fails(simulate_cli):
    calls = simulate_cli(exit_code=1)

    with pytest.raises(codex_cli.CodexCliError, match="código 1"):
        codex_cli.run_codex(PROMPT, Evidence)
    assert len(calls) == 2


@pytest.mark.parametrize("message", [
    "You’ve hit your usage limit. Try again later.",
    "You've hit your usage limit for the selected model. Try again later.",
])
def test_reports_usage_exhaustion_from_the_failed_turn(simulate_cli, message: str):
    event = json.dumps({"type": "turn.failed", "error": {"message": message}})
    simulate_cli(exit_code=1, events='{"type":"turn.started"}\n' + event)

    with pytest.raises(codex_cli.CodexUsageLimitError, match="franquia de uso está esgotada"):
        codex_cli.run_codex(PROMPT, Evidence)


def test_keeps_transient_errors_distinct_from_usage_exhaustion(simulate_cli):
    events = "\n".join([
        "log auxiliar",
        'null',
        '{"type":"item.completed","item":{"type":"agent_message","text":"You’ve hit your usage limit."}}',
        '{"type":"turn.failed","error":{"message":"exceeded retry limit, last status: 429"}}',
    ])
    simulate_cli(exit_code=1, events=events)

    with pytest.raises(codex_cli.CodexCliError, match="código 1") as error:
        codex_cli.run_codex(PROMPT, Evidence)
    assert type(error.value) is codex_cli.CodexCliError


def test_interrupts_when_the_fake_cli_times_out(simulate_cli):
    calls = simulate_cli(times_out=True)

    with pytest.raises(codex_cli.CodexCliError, match="tempo limite"):
        codex_cli.run_codex(PROMPT, Evidence)
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("login", "exit_code"),
    [("Logged in using an API key", 0), ("Not logged in", 1)],
)
def test_requires_chatgpt_login_before_sending_the_prompt(simulate_cli, login: str, exit_code: int):
    calls = simulate_cli(login=login, login_code=exit_code)

    with pytest.raises(codex_cli.CodexCliError, match="conta ChatGPT"):
        codex_cli.run_codex(PROMPT, Evidence)
    assert len(calls) == 1
