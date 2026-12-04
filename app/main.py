import asyncio
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from functools import partial

import psycopg
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from app.application_navigation import (
    ApplicationNavigationError,
    ApplicationPageReader,
    ApplicationRedirectReader,
    ApplicationSubmitter,
)
from app.codex_cli import CodexCliError, CodexUsageLimitError
from app.collection import CollectionResult, SourceReader, collect_jobs
from app.collection_schedule import read_daily_time, wait_for_daily_collections
from app.database import initialize_database, read_schema_version
from app.job_history import router as job_history
from app.public_sources import SourceReadError, read_remote_ok, read_we_work_remotely
from app.profile_screening import ProfileScreening
from app.resume_generation import ResumeVersion, read_resume_version
from app.settings import JobSource
from app.settings_menu import router as settings_menu


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("Defina DATABASE_URL para iniciar a aplicação.")

    daily_time = read_daily_time()
    await run_in_threadpool(initialize_database, database_url)
    app.state.database_url = database_url
    app.state.daily_collection_time = daily_time
    if daily_time is None:
        yield
        return

    stopped = asyncio.Event()
    scheduler = asyncio.create_task(
        wait_for_daily_collections(database_url, daily_time, partial(_collect, app), stopped)
    )
    try:
        yield
    finally:
        stopped.set()
        await scheduler


def health(request: Request) -> dict[str, str | int]:
    try:
        version = read_schema_version(request.app.state.database_url)
    except psycopg.Error as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Não foi possível consultar o esquema no PostgreSQL.",
        ) from error

    if version is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="O esquema do banco ainda não foi inicializado.",
        )

    return {"status": "ok", "schema_version": version}


def _collect(app: FastAPI) -> CollectionResult:
    return collect_jobs(
        app.state.database_url,
        app.state.source_readers,
        profile_screening=app.state.profile_screening,
        application_redirect_reader=app.state.application_redirect_reader,
        application_page_reader=app.state.application_page_reader,
        application_submitter=app.state.application_submitter,
    )


def run_collection(request: Request) -> CollectionResult:
    try:
        return _collect(request.app)
    except CodexUsageLimitError as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)) from error
    except (CodexCliError, ApplicationNavigationError, SourceReadError) as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=str(error)) from error


def collect_from_panel(request: Request) -> RedirectResponse:
    run_collection(request)
    return RedirectResponse("/#vagas-para-analisar", status_code=status.HTTP_303_SEE_OTHER)


def get_resume_version(request: Request, source: JobSource, external_id: str) -> ResumeVersion:
    version = read_resume_version(request.app.state.database_url, source, external_id)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Versão do currículo não encontrada.")
    return version


def create_app(
    *,
    source_readers: Mapping[JobSource, SourceReader] | None = None,
    profile_screening: ProfileScreening | None = None,
    application_redirect_reader: ApplicationRedirectReader | None = None,
    application_page_reader: ApplicationPageReader | None = None,
    application_submitter: ApplicationSubmitter | None = None,
) -> FastAPI:
    app = FastAPI(title="Candidatura automatizada", lifespan=lifespan)
    app.state.source_readers = dict(source_readers or {})
    app.state.profile_screening = profile_screening
    app.state.application_redirect_reader = application_redirect_reader
    app.state.application_page_reader = application_page_reader
    app.state.application_submitter = application_submitter
    app.add_api_route("/health", health, methods=["GET"])
    app.add_api_route("/api/coletas", run_collection, methods=["POST"])
    app.add_api_route("/api/curriculos", get_resume_version, methods=["GET"])
    app.add_api_route("/coletas", collect_from_panel, methods=["POST"], include_in_schema=False)
    app.include_router(settings_menu)
    app.include_router(job_history)
    return app


app = create_app(source_readers={
    JobSource.REMOTE_OK: read_remote_ok,
    JobSource.WE_WORK_REMOTELY: read_we_work_remotely,
})
