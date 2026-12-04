from collections.abc import Callable, Iterable, Mapping
from datetime import datetime

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.settings import JobSource, read_settings


class SourceJob(BaseModel):
    external_id: str
    title: str
    company: str
    description: str
    link: str


type SourceReader = Callable[[], Iterable[SourceJob]]


class CollectedJob(SourceJob):
    source: JobSource
    collected_at: datetime


class CollectionResult(BaseModel):
    queried_sources: list[JobSource]
    new_jobs: list[CollectedJob]


def collect_jobs(
    database_url: str, source_readers: Mapping[JobSource, SourceReader]
) -> CollectionResult:
    enabled_sources = set(read_settings(database_url).enabled_sources)
    queried_sources = []
    listings = []
    for source, read_source in source_readers.items():
        if source in enabled_sources:
            queried_sources.append(source)
            listings.extend((source, job) for job in read_source())

    new_jobs = []
    if listings:
        with psycopg.connect(
            database_url, connect_timeout=5, row_factory=dict_row
        ) as connection:
            for source, job in listings:
                row = connection.execute(
                    """
                    INSERT INTO candidatura.jobs (
                        source, external_id, title, company, description, link
                    ) VALUES (
                        %(source)s, %(external_id)s, %(title)s, %(company)s, %(description)s, %(link)s
                    )
                    ON CONFLICT (source, external_id) DO NOTHING
                    RETURNING source, external_id, title, company, description, link, collected_at
                    """,
                    {"source": source.value, **job.model_dump()},
                ).fetchone()
                if row is not None:
                    new_jobs.append(CollectedJob.model_validate(row))

    return CollectionResult(queried_sources=queried_sources, new_jobs=new_jobs)
