from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.settings import JobSource, read_settings
from app.triage import WorkMode, has_remote_work_criterion, screen_job


class SourceJob(BaseModel):
    external_id: str
    title: str
    company: str
    description: str
    link: str
    work_mode: WorkMode | None = None


type SourceReader = Callable[[], Iterable[SourceJob]]


class CollectedJob(SourceJob):
    source: JobSource
    collected_at: datetime


class CollectionResult(BaseModel):
    queried_sources: list[JobSource]
    new_jobs: list[CollectedJob]
    eligible_jobs: list[CollectedJob]


class CollectionContext(TypedDict):
    database_url: str
    source_readers: Mapping[JobSource, SourceReader]


class CollectionState(TypedDict, total=False):
    listings: list[tuple[JobSource, SourceJob]]
    blocked_data: list[str]
    remote_required: bool
    remote_preferred: bool
    queried_sources: list[JobSource]
    new_jobs: list[CollectedJob]
    eligible_jobs: list[CollectedJob]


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
        "remote_required": has_remote_work_criterion(settings.requirements),
        "remote_preferred": has_remote_work_criterion(settings.preferences),
    }


def _triage_and_store(
    state: CollectionState, runtime: Runtime[CollectionContext]
) -> CollectionState:
    if not state["listings"]:
        return {"new_jobs": [], "eligible_jobs": []}

    new_jobs = []
    eligible_by_id = {}
    with psycopg.connect(
        runtime.context["database_url"], connect_timeout=5, row_factory=dict_row
    ) as connection:
        for source, job in state["listings"]:
            triage_status, reason = screen_job(
                job.description,
                job.work_mode,
                state["blocked_data"],
                remote_required=state["remote_required"],
                remote_preferred=state["remote_preferred"],
            )
            values = {
                "source": source.value,
                **job.model_dump(mode="json"),
                "triage_status": triage_status,
                "triage_reason": reason,
            }
            row = connection.execute(
                """
                INSERT INTO candidatura.jobs (
                    source, external_id, title, company, description, link, work_mode,
                    triage_status, triage_reason
                ) VALUES (
                    %(source)s, %(external_id)s, %(title)s, %(company)s, %(description)s, %(link)s,
                    %(work_mode)s, %(triage_status)s, %(triage_reason)s
                )
                ON CONFLICT (source, external_id) DO NOTHING
                RETURNING *
                """,
                values,
            ).fetchone()
            if row is not None:
                new_jobs.append(CollectedJob.model_validate(row))
            else:
                row = connection.execute(
                    """
                    UPDATE candidatura.jobs
                    SET work_mode = %(work_mode)s, triage_status = %(triage_status)s,
                        triage_reason = %(triage_reason)s
                    WHERE source = %(source)s AND external_id = %(external_id)s
                      AND triage_status IN ('pending', 'ready_for_screening', 'discarded')
                    RETURNING *
                    """,
                    values,
                ).fetchone()

            identity = (source, job.external_id)
            if row is not None and row["triage_status"] == "ready_for_screening":
                eligible_by_id[identity] = CollectedJob.model_validate(row)
            else:
                eligible_by_id.pop(identity, None)

    eligible_jobs = list(eligible_by_id.values())
    if state["remote_preferred"]:
        eligible_jobs.sort(key=lambda job: job.work_mode != WorkMode.REMOTE)
    return {"new_jobs": new_jobs, "eligible_jobs": eligible_jobs}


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
    return CollectionResult(
        queried_sources=state["queried_sources"],
        new_jobs=state["new_jobs"],
        eligible_jobs=state["eligible_jobs"],
    )
