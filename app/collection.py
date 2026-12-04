from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.settings import JobSource, read_settings
from app.triage import blocked_data_reason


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


class CollectionContext(TypedDict):
    database_url: str
    source_readers: Mapping[JobSource, SourceReader]


class CollectionState(TypedDict, total=False):
    listings: list[tuple[JobSource, SourceJob]]
    blocked_data: list[str]
    queried_sources: list[JobSource]
    new_jobs: list[CollectedJob]


def _read_sources(_state: CollectionState, runtime: Runtime[CollectionContext]) -> CollectionState:
    settings = read_settings(runtime.context["database_url"])
    enabled_sources = set(settings.enabled_sources)
    queried_sources = []
    listings = []
    for source, read_source in runtime.context["source_readers"].items():
        if source in enabled_sources:
            queried_sources.append(source)
            listings.extend((source, job) for job in read_source())

    return {
        "queried_sources": queried_sources,
        "listings": listings,
        "blocked_data": settings.blocked_data,
    }


def _triage_and_store(
    state: CollectionState, runtime: Runtime[CollectionContext]
) -> CollectionState:
    if not state["listings"]:
        return {"new_jobs": []}

    new_jobs = []
    with psycopg.connect(
        runtime.context["database_url"], connect_timeout=5, row_factory=dict_row
    ) as connection:
        for source, job in state["listings"]:
            reason = blocked_data_reason(job.description, state["blocked_data"])
            triage_status = "awaiting_review" if reason else "ready_for_screening"
            values = {
                "source": source.value,
                **job.model_dump(),
                "triage_status": triage_status,
                "triage_reason": reason,
            }
            row = connection.execute(
                """
                INSERT INTO candidatura.jobs (
                    source, external_id, title, company, description, link, triage_status, triage_reason
                ) VALUES (
                    %(source)s, %(external_id)s, %(title)s, %(company)s, %(description)s, %(link)s,
                    %(triage_status)s, %(triage_reason)s
                )
                ON CONFLICT (source, external_id) DO NOTHING
                RETURNING source, external_id, title, company, description, link, collected_at
                """,
                values,
            ).fetchone()
            if row is not None:
                new_jobs.append(CollectedJob.model_validate(row))
            else:
                connection.execute(
                    """
                    UPDATE candidatura.jobs
                    SET triage_status = %(triage_status)s, triage_reason = %(triage_reason)s
                    WHERE source = %(source)s AND external_id = %(external_id)s
                      AND (triage_status = 'pending' OR (
                          triage_status = 'ready_for_screening' AND %(triage_status)s = 'awaiting_review'
                      ))
                    """,
                    values,
                )

    return {"new_jobs": new_jobs}


builder = StateGraph(CollectionState, context_schema=CollectionContext)
builder.add_node("collect", _read_sources)
builder.add_node("triage", _triage_and_store)
builder.add_edge(START, "collect")
builder.add_edge("collect", "triage")
builder.add_edge("triage", END)
collection_graph = builder.compile()


def collect_jobs(
    database_url: str, source_readers: Mapping[JobSource, SourceReader]
) -> CollectionResult:
    state = collection_graph.invoke(
        {}, context={"database_url": database_url, "source_readers": source_readers}
    )
    return CollectionResult(queried_sources=state["queried_sources"], new_jobs=state["new_jobs"])
