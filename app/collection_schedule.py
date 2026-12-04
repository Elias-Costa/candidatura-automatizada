import asyncio
import logging
import os
import re
from collections.abc import Callable
from datetime import datetime, time
from typing import Literal

import psycopg
from fastapi.concurrency import run_in_threadpool
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.codex_cli import CodexUsagePausedError
from app.collection import CollectionResult
from app.settings import JobSource


logger = logging.getLogger(__name__)
type RunStatus = Literal["started", "completed", "paused", "failed"]


class DailyCollectionRun(BaseModel):
    started_at: datetime
    status: RunStatus
    queried_sources: list[JobSource] | None
    new_job_count: int | None


def read_daily_time() -> time | None:
    value = os.environ.get("CANDIDATURA_DAILY_COLLECTION_TIME")
    if value is None:
        return None
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise RuntimeError("Use HH:MM em CANDIDATURA_DAILY_COLLECTION_TIME.")
    return time.fromisoformat(value)


def local_now() -> datetime:
    return datetime.now().astimezone()


def run_daily_collection(
    database_url: str, started_at: datetime, collect: Callable[[], CollectionResult]
) -> None:
    local_date = started_at.date()
    # Confirma a reserva antes de chamar o fluxo, inclusive com mais de um processo da API.
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        claimed = connection.execute(
            """
            INSERT INTO candidatura.daily_collections (local_date, started_at)
            VALUES (%s, %s)
            ON CONFLICT (local_date) DO NOTHING
            RETURNING local_date
            """,
            (local_date, started_at),
        ).fetchone()
    if claimed is None:
        return

    queried_sources = None
    new_job_count = None
    try:
        result = collect()
    except CodexUsagePausedError:
        status = "paused"
    except Exception:
        logger.exception("Falha na varredura agendada de %s", local_date)
        status = "failed"
    else:
        status = "completed"
        queried_sources = [source.value for source in result.queried_sources]
        new_job_count = len(result.new_jobs)

    with psycopg.connect(database_url, connect_timeout=5) as connection:
        connection.execute(
            """
            UPDATE candidatura.daily_collections
            SET status = %s, queried_sources = %s, new_job_count = %s
            WHERE local_date = %s
            """,
            (status, queried_sources, new_job_count, local_date),
        )


async def wait_for_daily_collections(
    database_url: str,
    daily_time: time,
    collect: Callable[[], CollectionResult],
    stopped: asyncio.Event,
) -> None:
    last_date = None
    while not stopped.is_set():
        now = local_now()
        if now.date() != last_date and time(now.hour, now.minute) == daily_time:
            try:
                await run_in_threadpool(run_daily_collection, database_url, now, collect)
            except psycopg.Error:
                logger.exception("Falha ao registrar a varredura agendada no PostgreSQL")
            else:
                last_date = now.date()

        try:
            await asyncio.wait_for(stopped.wait(), timeout=1)
        except TimeoutError:
            pass


def read_last_daily_collection(database_url: str) -> DailyCollectionRun | None:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        row = connection.execute(
            """
            SELECT started_at, status, queried_sources, new_job_count
            FROM candidatura.daily_collections
            ORDER BY local_date DESC
            LIMIT 1
            """
        ).fetchone()
    return DailyCollectionRun.model_validate(row) if row is not None else None
