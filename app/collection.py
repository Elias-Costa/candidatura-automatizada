from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.application_navigation import (
    ApplicationPageReader,
    ApplicationRedirectReader,
    ApplicationSubmitter,
    check_application_destination,
)
from app.profile_screening import ProfileScreening, assess_profile
from app.resume_generation import generate_resume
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
    profile_screening: ProfileScreening | None
    application_page_reader: ApplicationPageReader | ApplicationRedirectReader | None
    application_submitter: ApplicationSubmitter | None


class CollectionState(TypedDict, total=False):
    listings: list[tuple[JobSource, SourceJob]]
    blocked_data: list[str]
    remote_required: bool
    remote_preferred: bool
    queried_sources: list[JobSource]
    new_jobs: list[CollectedJob]
    eligible_jobs: list[CollectedJob]
    selected_jobs: list[CollectedJob]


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
                    UPDATE candidatura.jobs AS jobs
                    SET work_mode = %(work_mode)s, triage_status = %(triage_status)s,
                        triage_reason = %(triage_reason)s
                    WHERE source = %(source)s AND external_id = %(external_id)s
                      AND triage_status IN ('pending', 'ready_for_screening', 'discarded')
                      AND jobs.application_review_reason IS NULL
                      AND jobs.application_closed_at IS NULL
                      AND jobs.application_attempt_id IS NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM candidatura.profile_assessments AS assessment
                          WHERE assessment.source = jobs.source AND assessment.external_id = jobs.external_id
                            AND assessment.decision = 'awaiting_review'
                      )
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


def _screen_profiles(state: CollectionState, runtime: Runtime[CollectionContext]) -> CollectionState:
    screening = runtime.context["profile_screening"]
    if screening is None:
        return {"selected_jobs": []}

    selected_jobs = []
    for job in state["eligible_jobs"]:
        assessment = assess_profile(job, screening)
        with psycopg.connect(runtime.context["database_url"], connect_timeout=5) as connection:
            # Confere a elegibilidade atual, pois outra coleta pode ocorrer durante a chamada ao CLI.
            result = connection.execute(
                """
                INSERT INTO candidatura.profile_assessments AS stored (
                    source, external_id, decision, reason, evidence
                )
                SELECT source, external_id, %(decision)s, %(reason)s, %(evidence)s
                FROM candidatura.jobs
                WHERE source = %(source)s AND external_id = %(external_id)s
                  AND triage_status = 'ready_for_screening'
                  AND application_review_reason IS NULL
                  AND application_closed_at IS NULL
                  AND application_attempt_id IS NULL
                FOR UPDATE
                ON CONFLICT (source, external_id) DO UPDATE
                SET decision = EXCLUDED.decision, reason = EXCLUDED.reason, evidence = EXCLUDED.evidence
                WHERE stored.decision <> 'awaiting_review'
                """,
                {"source": job.source.value, "external_id": job.external_id, **assessment.model_dump()},
            )
            if result.rowcount == 1 and assessment.decision == "selected":
                selected_jobs.append(job)
    return {"selected_jobs": selected_jobs}


def _generate_resumes(state: CollectionState, runtime: Runtime[CollectionContext]) -> CollectionState:
    screening = runtime.context["profile_screening"]
    if screening is not None:
        for job in state["selected_jobs"]:
            generate_resume(runtime.context["database_url"], job, screening.evidence)
    return {}


def _check_applications(
    state: CollectionState, runtime: Runtime[CollectionContext]
) -> CollectionState:
    read_page = runtime.context["application_page_reader"]
    if read_page is not None:
        for job in state["selected_jobs"]:
            check_application_destination(
                runtime.context["database_url"], job.source, job.external_id, read_page,
                submit_application=runtime.context["application_submitter"],
            )
    return {}


builder = StateGraph(CollectionState, context_schema=CollectionContext)
builder.add_node("collect", _read_sources)
builder.add_node("triage", _triage_and_store)
builder.add_node("profile_screening", _screen_profiles)
builder.add_node("resume_generation", _generate_resumes)
builder.add_node("application_destination", _check_applications)
builder.add_edge(START, "collect")
builder.add_edge("collect", "triage")
builder.add_edge("triage", "profile_screening")
builder.add_edge("profile_screening", "resume_generation")
builder.add_edge("resume_generation", "application_destination")
builder.add_edge("application_destination", END)
collection_graph = builder.compile()


def collect_jobs(
    database_url: str,
    source_readers: Mapping[JobSource, SourceReader],
    *,
    profile_screening: ProfileScreening | None = None,
    application_redirect_reader: ApplicationRedirectReader | None = None,
    application_page_reader: ApplicationPageReader | None = None,
    application_submitter: ApplicationSubmitter | None = None,
) -> CollectionResult:
    state = collection_graph.invoke(
        {},
        context={
            "database_url": database_url,
            "source_readers": source_readers,
            "profile_screening": profile_screening,
            "application_page_reader": (
                application_page_reader if application_page_reader is not None
                else application_redirect_reader
            ),
            "application_submitter": application_submitter,
        },
    )
    return CollectionResult(
        queried_sources=state["queried_sources"],
        new_jobs=state["new_jobs"],
        eligible_jobs=state["eligible_jobs"],
    )
