import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypeVar

from pydantic import BaseModel, ValidationError


ResponseModel = TypeVar("ResponseModel", bound=BaseModel)
AUTH_STORE = 'cli_auth_credentials_store="auto"'
AUTH_AND_PROVIDER_OVERRIDES = {
    "CODEX_ACCESS_TOKEN",
    "CODEX_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
}


class CodexCliError(RuntimeError):
    """A chamada ao Codex CLI não produziu uma resposta utilizável."""


class CodexUsageLimitError(CodexCliError):
    """O Codex CLI informou que atingiu o limite de uso."""


def _usage_limit_reported(events: str) -> bool:
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict) or event.get("type") != "turn.failed":
            continue

        error = event.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        if isinstance(message, str) and message.replace("’", "'").startswith(
            ("You've hit your usage limit.", "You've hit your usage limit for ")
        ):
            return True
    return False


def _run(
    command: list[str], *, directory: Path, env: dict[str, str], timeout: int, stdin: str = ""
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=directory,
            env=env,
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise CodexCliError("O Codex CLI excedeu o tempo limite.") from None
    except OSError:
        raise CodexCliError("Não foi possível executar o Codex CLI.") from None


def run_codex(prompt: str, response_model: type[ResponseModel]) -> ResponseModel:
    """Executa uma tarefa e devolve apenas a resposta validada."""
    executable = shutil.which("codex.exe" if os.name == "nt" else "codex")
    if executable is None:
        raise CodexCliError("Coloque o executável do Codex CLI oficial no PATH.")

    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in AUTH_AND_PROVIDER_OVERRIDES
    }
    with TemporaryDirectory(prefix="candidatura-codex-") as temp_directory:
        directory = Path(temp_directory)
        # Verifica o mesmo armazenamento de login que será usado no exec.
        login = _run(
            [executable, "-c", AUTH_STORE, "login", "status"],
            directory=directory,
            env=env,
            timeout=10,
        )
        login_lines = (login.stdout + "\n" + login.stderr).splitlines()
        if login.returncode != 0 or "Logged in using ChatGPT" not in login_lines:
            raise CodexCliError("Entre no Codex CLI oficial com a conta ChatGPT.")

        schema = directory / "schema.json"
        output = directory / "response.json"
        schema.write_text(json.dumps(response_model.model_json_schema()), encoding="utf-8")
        result = _run(
            [
                executable,
                "-a", "never",
                "exec",
                "--ignore-user-config",
                "-c", AUTH_STORE,
                "--sandbox", "read-only",
                "--ephemeral",
                "--skip-git-repo-check",
                "--json",
                "--output-schema", str(schema),
                "--output-last-message", str(output),
                "-",
            ],
            directory=directory,
            env=env,
            timeout=180,
            stdin=prompt,
        )
        if result.returncode:
            if _usage_limit_reported(result.stdout):
                raise CodexUsageLimitError("O Codex CLI informou que a franquia de uso está esgotada.")
            raise CodexCliError(f"O Codex CLI terminou com código {result.returncode}.")

        try:
            return response_model.model_validate_json(output.read_bytes(), strict=True)
        except OSError:
            raise CodexCliError("O Codex CLI não entregou um arquivo de resposta legível.") from None
        except ValidationError:
            raise CodexCliError("A resposta do Codex CLI não corresponde ao esquema esperado.") from None
