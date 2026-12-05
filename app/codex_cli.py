import json
import os
import shutil
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from typing import TextIO, TypeVar
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError


ResponseModel = TypeVar("ResponseModel", bound=BaseModel)
AUTH_STORE = 'cli_auth_credentials_store="auto"'
CHATGPT_URL = 'chatgpt_base_url="https://chatgpt.com/backend-api/"'
ACCOUNT_CHECK_TIMEOUT = 10
ACCOUNT_CHECK_FAILED = "Não foi possível confirmar a franquia e os créditos pelo Codex CLI."
BROWSER_LOGIN_TIMEOUT = 300
BROWSER_LOGIN_FAILED = "Não foi possível conectar a conta do ChatGPT."
AUTH_AND_PROVIDER_OVERRIDES = {
    "CODEX_ACCESS_TOKEN",
    "CODEX_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
}


class CodexCliError(RuntimeError):
    """A chamada ao Codex CLI não produziu uma resposta utilizável."""


class CodexUsagePausedError(CodexCliError):
    """A chamada fica pendente até que a aplicação possa usar a franquia incluída."""


class CodexUsageLimitError(CodexUsagePausedError):
    """O Codex CLI informou que atingiu o limite de uso."""


class _CreditsSnapshot(BaseModel):
    has_credits: bool = Field(alias="hasCredits")
    unlimited: bool
    balance: str | None = None


class _RateLimits(BaseModel):
    credits: _CreditsSnapshot | None = None


class _AccountUsage(BaseModel):
    ordinary_usage_allowed: bool | None = Field(default=None, alias="ordinaryUsageAllowed")
    rate_limits: _RateLimits = Field(alias="rateLimits")

    def require_included_usage(self) -> None:
        if self.ordinary_usage_allowed is False:
            raise CodexUsageLimitError("A franquia incluída do Codex está indisponível no momento.")
        credits = self.rate_limits.credits
        if self.ordinary_usage_allowed is None or credits is None:
            raise CodexUsagePausedError(ACCOUNT_CHECK_FAILED)
        if credits.has_credits or credits.unlimited:
            raise CodexUsagePausedError("A execução está pausada porque a conta tem créditos disponíveis.")
        if credits.balance is not None:
            try:
                zero_balance = Decimal(credits.balance) == 0
            except InvalidOperation:
                zero_balance = False
            if not zero_balance:
                raise CodexUsagePausedError(
                    "A execução está pausada porque o saldo de créditos não foi confirmado como zero."
                )


def _read_rpc_lines(stream: TextIO, replies: Queue[str | None]) -> None:
    try:
        for line in stream:
            replies.put(line)
    finally:
        replies.put(None)


def _rpc_result(replies: Queue[str | None], request_id: int) -> dict:
    deadline = monotonic() + ACCOUNT_CHECK_TIMEOUT
    while (remaining := deadline - monotonic()) > 0:
        try:
            line = replies.get(timeout=remaining)
            if line is None:
                break
            reply = json.loads(line)
        except (Empty, json.JSONDecodeError):
            break
        if not isinstance(reply, dict):
            break
        if reply.get("id") == request_id:
            result = reply.get("result")
            if "error" not in reply and isinstance(result, dict):
                return result
            break
    raise CodexUsagePausedError(ACCOUNT_CHECK_FAILED)


@contextmanager
def _app_server(
    executable: str, directory: Path, env: dict[str, str]
) -> Iterator[tuple[Callable[[dict], None], Queue[str | None]]]:
    temporary_state = json.dumps(directory.as_posix())
    command = [
        executable, "app-server", "--listen", "stdio://", "-c", AUTH_STORE, "-c", CHATGPT_URL,
        "-c", f"sqlite_home={temporary_state}", "-c", f"log_dir={temporary_state}",
    ]
    replies: Queue[str | None] = Queue()
    with subprocess.Popen(
        command, cwd=directory, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
    ) as process:
        assert process.stdin is not None and process.stdout is not None
        stream = process.stdin
        reader = Thread(target=_read_rpc_lines, args=(process.stdout, replies), daemon=True)
        reader.start()

        def send(message: dict) -> None:
            stream.write(json.dumps(message) + "\n")
            stream.flush()

        try:
            send({"method": "initialize", "id": 1, "params": {
                "clientInfo": {"name": "candidatura_automatizada", "version": "1.0"},
            }})
            _rpc_result(replies, 1)
            send({"method": "initialized", "params": {}})
            yield send, replies
        finally:
            if process.poll() is None:
                process.kill()
            reader.join(timeout=1)


def _read_account_usage(executable: str, directory: Path, env: dict[str, str]) -> _AccountUsage:
    try:
        with _app_server(executable, directory, env) as (send, replies):
            send({"method": "account/rateLimits/read", "id": 2, "params": {"excludeResetCreditDetails": True}})
            result = _rpc_result(replies, 2)
        return _AccountUsage.model_validate(result, strict=True)
    except (OSError, ValidationError):
        raise CodexUsagePausedError(ACCOUNT_CHECK_FAILED) from None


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


def find_codex() -> str | None:
    return shutil.which("codex.exe" if os.name == "nt" else "codex")


def _codex_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in AUTH_AND_PROVIDER_OVERRIDES
    }


def _has_chatgpt_login(executable: str, directory: Path, env: dict[str, str]) -> bool:
    login = _run(
        [executable, "-c", AUTH_STORE, "login", "status"],
        directory=directory,
        env=env,
        timeout=ACCOUNT_CHECK_TIMEOUT,
    )
    login_lines = (login.stdout + "\n" + login.stderr).splitlines()
    return login.returncode == 0 and "Logged in using ChatGPT" in login_lines


def has_chatgpt_login(executable: str) -> bool:
    with TemporaryDirectory(prefix="candidatura-codex-") as directory:
        return _has_chatgpt_login(executable, Path(directory), _codex_env())


def browser_chatgpt_login(executable: str, ready: Callable[[str], None], stopping: Event) -> None:
    try:
        with TemporaryDirectory(prefix="candidatura-codex-") as directory:
            with _app_server(executable, Path(directory), _codex_env()) as (send, replies):
                send({"method": "account/login/start", "id": 2, "params": {"type": "chatgpt"}})
                result = _rpc_result(replies, 2)
                auth_url, login_id = result.get("authUrl"), result.get("loginId")
                if result.get("type") != "chatgpt" or not isinstance(login_id, str) or not login_id:
                    raise CodexCliError(BROWSER_LOGIN_FAILED)
                if not isinstance(auth_url, str):
                    raise CodexCliError(BROWSER_LOGIN_FAILED)
                parsed_url = urlsplit(auth_url)
                if (
                    parsed_url.scheme != "https"
                    or parsed_url.hostname not in {"auth.openai.com", "chatgpt.com"}
                    or parsed_url.username is not None
                    or parsed_url.port not in {None, 443}
                ):
                    raise CodexCliError(BROWSER_LOGIN_FAILED)
                ready(auth_url)
                _wait_for_browser_login(replies, login_id, stopping)
    except (OSError, ValueError, CodexUsagePausedError):
        raise CodexCliError(BROWSER_LOGIN_FAILED) from None


def _wait_for_browser_login(replies: Queue[str | None], login_id: str, stopping: Event) -> None:
    deadline = monotonic() + BROWSER_LOGIN_TIMEOUT
    while not stopping.is_set() and (remaining := deadline - monotonic()) > 0:
        try:
            line = replies.get(timeout=min(1, remaining))
        except Empty:
            continue
        if line is None:
            break
        message = json.loads(line)
        if not isinstance(message, dict) or message.get("method") != "account/login/completed":
            continue
        params = message.get("params")
        if not isinstance(params, dict) or params.get("loginId") != login_id:
            continue
        if params.get("success") is True:
            return
        break
    raise CodexCliError(BROWSER_LOGIN_FAILED)


def run_codex(prompt: str, response_model: type[ResponseModel]) -> ResponseModel:
    """Executa uma tarefa e devolve apenas a resposta validada."""
    executable = find_codex()
    if executable is None:
        raise CodexCliError("Coloque o executável do Codex CLI oficial no PATH.")

    env = _codex_env()
    with TemporaryDirectory(prefix="candidatura-codex-") as temp_directory:
        directory = Path(temp_directory)
        if not _has_chatgpt_login(executable, directory, env):
            raise CodexCliError("Entre no Codex CLI oficial com a conta ChatGPT.")

        schema = directory / "schema.json"
        output = directory / "response.json"
        schema.write_text(json.dumps(response_model.model_json_schema()), encoding="utf-8")
        _read_account_usage(executable, directory, env).require_included_usage()
        result = _run(
            [
                executable,
                "-a", "never",
                "exec",
                "--ignore-user-config",
                "-c", AUTH_STORE,
                "-c", CHATGPT_URL,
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
