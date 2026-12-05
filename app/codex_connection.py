from threading import Event, Lock, Thread
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from app import codex_cli


class ConnectionState(BaseModel):
    status: Literal["unavailable", "disconnected", "starting", "awaiting_browser", "connected", "error"]
    auth_url: str | None = None


class ConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CodexConnection:
    def __init__(self) -> None:
        self._lock = Lock()
        self._stopping = Event()
        self._thread: Thread | None = None
        self._auth_url: str | None = None
        self._failed = False

    def status(self) -> ConnectionState:
        with self._lock:
            if self._thread is not None:
                return self._pending()
            return self._check(codex_cli.find_codex())

    def start(self) -> ConnectionState:
        with self._lock:
            if self._thread is not None:
                return self._pending()
            executable = codex_cli.find_codex()
            current = self._check(executable)
            if executable is None or current.status == "connected":
                return current
            self._failed = False
            self._thread = Thread(target=self._authenticate, args=(executable,), daemon=True)
            self._thread.start()
            return self._pending()

    def close(self) -> None:
        self._stopping.set()
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join()

    def _check(self, executable: str | None) -> ConnectionState:
        if executable is None:
            return ConnectionState(status="unavailable")
        try:
            if codex_cli.has_chatgpt_login(executable):
                return ConnectionState(status="connected")
        except (OSError, codex_cli.CodexCliError):
            return ConnectionState(status="error")
        return ConnectionState(status="error" if self._failed else "disconnected")

    def _pending(self) -> ConnectionState:
        if self._auth_url is None:
            return ConnectionState(status="starting")
        return ConnectionState(status="awaiting_browser", auth_url=self._auth_url)

    def _remember_url(self, url: str) -> None:
        with self._lock:
            self._auth_url = url

    def _authenticate(self, executable: str) -> None:
        failed = False
        try:
            codex_cli.browser_chatgpt_login(executable, self._remember_url, self._stopping)
        except codex_cli.CodexCliError:
            failed = True
        finally:
            with self._lock:
                self._failed = failed
                self._auth_url = None
                self._thread = None


router = APIRouter(prefix="/api/codex", include_in_schema=False)


def _local_connection(request: Request, response: Response) -> CodexConnection:
    origin = f"{request.url.scheme}://{request.url.netloc}"
    if (
        request.url.hostname not in {"localhost", "127.0.0.1", "::1"}
        or request.headers.get("origin", origin) != origin
    ):
        raise HTTPException(403, detail="Abra o painel local para conectar a conta do ChatGPT.")
    response.headers["Cache-Control"] = "no-store"
    return request.app.state.codex_connection


@router.get("")
def connection_status(request: Request, response: Response) -> ConnectionState:
    return _local_connection(request, response).status()


@router.post("/conectar")
def connect(request: Request, response: Response, _body: ConnectRequest) -> ConnectionState:
    return _local_connection(request, response).start()
