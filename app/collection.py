from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from psycopg.rows import dict_row
from pydantic import AwareDatetime, BaseModel, Field

from app.profile_screening import PreparedSearch, ProfileScreening, assess_profile, read_or_prepare_search
from app.settings import JobSource, Settings, read_settings
from app.triage import REMOTE_CRITERION, WorkMode, assess_criteria, criteria_keys, explicit_work_mode, screen_job


class SourceJob(BaseModel):
    external_id: str
    title: str
    company: str
    description: str
    link: str
    application_link: str | None = None
    work_mode: WorkMode | None = None
    published_at: AwareDatetime | None = None
    expires_at: AwareDatetime | None = Field(default=None, exclude=True)


class ExpiredListing(BaseModel):
    external_id: str
    expires_at: AwareDatetime


type SourceReader = Callable[[], Iterable[SourceJob | ExpiredListing]]


class CollectedJob(SourceJob):
    source: JobSource
    collected_at: datetime
    listing_revision: int = Field(default=1, exclude=True)


class CollectionResult(BaseModel):
    queried_sources: list[JobSource]
    new_jobs: list[CollectedJob]
    eligible_jobs: list[CollectedJob]
    recommended_jobs: list[CollectedJob]


class CollectionContext(TypedDict):
    database_url: str
    source_readers: Mapping[JobSource, SourceReader]
    profile_screening: ProfileScreening
    started_at: datetime


class CollectionState(TypedDict, total=False):
    settings: Settings
    prepared_profile: PreparedSearch
    listings: list[tuple[JobSource, SourceJob]]
    expired_listings: list[tuple[JobSource, ExpiredListing]]
    requirements: dict[str, str]
    preferences: dict[str, str]
    queried_sources: list[JobSource]
    new_jobs: list[CollectedJob]
    eligible_jobs: list[CollectedJob]
    screening_jobs: list[CollectedJob]
    recommended_jobs: list[CollectedJob]


def _prepare_search(_state: CollectionState, runtime: Runtime[CollectionContext]) -> CollectionState:
    settings = read_settings(runtime.context["database_url"])
    if not set(settings.enabled_sources).intersection(runtime.context["source_readers"]):
        return {"settings": settings}
    return {
        "settings": settings,
        "prepared_profile": read_or_prepare_search(
            runtime.context["database_url"], runtime.context["profile_screening"],
        ),
    }


def _read_sources(state: CollectionState, runtime: Runtime[CollectionContext]) -> CollectionState:
    settings = state["settings"]
    enabled_sources = set(settings.enabled_sources)
    started_at = runtime.context["started_at"]
    cutoff = settings.publication_period.cutoff(started_at)
    queried_sources = []
    listings = []
    expired_listings = []
    for source, read_source in runtime.context["source_readers"].items():
        if source in enabled_sources:
            queried_sources.append(source)
            for job in read_source():
                if isinstance(job, ExpiredListing):
                    expired_listings.append((source, job))
                elif job.published_at is not None and cutoff <= job.published_at <= started_at:
                    listings.append((source, job))

    return {
        "queried_sources": queried_sources,
        "listings": listings,
        "expired_listings": expired_listings,
        "requirements": criteria_keys(settings.requirements),
        "preferences": criteria_keys(settings.preferences),
    }


def _screen_listing(job: SourceJob, state: CollectionState) -> tuple[str, str | None, list[str]]:
    requirements = state["requirements"]
    preferences = state["preferences"]
    status, reason = screen_job(
        job.work_mode,
        remote_required=REMOTE_CRITERION in requirements,
        remote_preferred=REMOTE_CRITERION in preferences,
    )
    matched = [REMOTE_CRITERION] if job.work_mode == WorkMode.REMOTE else []
    if status == "discarded":
        return status, reason, matched

    criteria = {key: label for key, label in (preferences | requirements).items() if key != REMOTE_CRITERION}
    assessments = assess_criteria(
        job.model_dump(include={"title", "company", "description", "work_mode"}, mode="json"), criteria
    )
    mandatory = {key: item for key, item in assessments.items() if key in requirements}
    failed = [f"{requirements[key]} — {item.reason}" for key, item in mandatory.items() if item.status == "unmet"]
    if failed:
        return "discarded", " ".join(failed), matched
    unknown = [f"{requirements[key]} — {item.reason}" for key, item in mandatory.items() if item.status == "unknown"]
    if status == "awaiting_review" and reason:
        unknown.insert(0, reason)
    if unknown:
        return "awaiting_review", " ".join(unknown), matched

    matched.extend(key for key, item in assessments.items() if key in preferences and item.status == "met")
    reasons = [f"{requirements[key]} — {item.reason}" for key, item in mandatory.items()]
    if reason:
        reasons.insert(0, reason)
    return "ready_for_screening", " ".join(reasons) or None, matched


def _triage_and_store(
    state: CollectionState, runtime: Runtime[CollectionContext]
) -> CollectionState:
    if not state["listings"] and not state["expired_listings"]:
        return {"new_jobs": [], "eligible_jobs": [], "screening_jobs": []}

    new_jobs = []
    screening_by_id = {}
    preference_keys = state["preferences"].keys()
    screening = runtime.context["profile_screening"]
    with psycopg.connect(
        runtime.context["database_url"], connect_timeout=5, row_factory=dict_row
    ) as connection:
        frozen = connection.execute(
            """
            SELECT source, external_id FROM candidatura.jobs WHERE source = ANY(%s)
              AND (manual_status IS NOT NULL OR application_review_reason IS NOT NULL
                   OR application_closed_at IS NOT NULL OR application_attempt_id IS NOT NULL)
            """,
            ([source.value for source in state["queried_sources"]],),
        ).fetchall()
        frozen_ids = {(row["source"], row["external_id"]) for row in frozen}
        connection.commit()

        evaluated = []
        for source, job in state["listings"]:
            if (source, job.external_id) in frozen_ids or (job.expires_at and job.expires_at <= datetime.now(UTC)):
                continue
            if job.work_mode is None:
                job = job.model_copy(update={"work_mode": explicit_work_mode(job.description)})
            triage_status, reason, matched = _screen_listing(job, state)
            evaluated.append({
                "source": source.value,
                **job.model_dump(mode="json"),
                "expires_at": job.expires_at,
                "triage_status": triage_status,
                "triage_reason": reason,
                "matched_preferences": matched,
                "profile_revision": screening.revision,
            })

        for source, listing in state["expired_listings"]:
            connection.execute(
                """
                UPDATE candidatura.jobs SET expires_at = %s WHERE source = %s AND external_id = %s
                """,
                (listing.expires_at, source.value, listing.external_id),
            )

        for values in evaluated:
            row = connection.execute(
                """
                INSERT INTO candidatura.jobs (
                    source, external_id, title, company, description, link, application_link, work_mode,
                    expires_at, published_at, triage_status, triage_reason, matched_preferences
                ) VALUES (
                    %(source)s, %(external_id)s, %(title)s, %(company)s, %(description)s, %(link)s, %(application_link)s,
                    %(work_mode)s, %(expires_at)s, %(published_at)s, %(triage_status)s, %(triage_reason)s,
                    %(matched_preferences)s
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
                    SET title = %(title)s, company = %(company)s, description = %(description)s,
                        link = %(link)s, application_link = %(application_link)s,
                        work_mode = %(work_mode)s, expires_at = %(expires_at)s, published_at = %(published_at)s,
                        matched_preferences = %(matched_preferences)s,
                        listing_revision = listing_revision + CASE
                            WHEN (title, company, description, work_mode) IS DISTINCT FROM
                                 (%(title)s, %(company)s, %(description)s, %(work_mode)s) THEN 1 ELSE 0 END,
                        triage_status = %(triage_status)s,
                        triage_reason = %(triage_reason)s
                    WHERE source = %(source)s AND external_id = %(external_id)s
                      AND jobs.manual_status IS NULL
                      AND jobs.application_review_reason IS NULL
                      AND jobs.application_closed_at IS NULL
                      AND jobs.application_attempt_id IS NULL
                    RETURNING jobs.*, EXISTS (
                        SELECT 1 FROM candidatura.profile_assessments AS assessment
                        WHERE assessment.source = jobs.source AND assessment.external_id = jobs.external_id
                          AND assessment.listing_revision = jobs.listing_revision
                          AND assessment.profile_revision IS NOT DISTINCT FROM %(profile_revision)s
                          AND assessment.decision = 'awaiting_review'
                    ) AS profile_review_pending
                    """,
                    values,
                ).fetchone()

            identity = (values["source"], values["external_id"])
            if (
                row is not None and row["triage_status"] in {"ready_for_screening", "awaiting_review"}
                and not row.get("profile_review_pending")
            ):
                score = len(preference_keys & set(row["matched_preferences"]))
                screening_by_id[identity] = (CollectedJob.model_validate(row), score, row["triage_status"])
            else:
                screening_by_id.pop(identity, None)

    ranked_jobs = sorted(screening_by_id.values(), key=lambda item: item[1], reverse=True)
    return {
        "new_jobs": new_jobs,
        "eligible_jobs": [job for job, _score, status in ranked_jobs if status == "ready_for_screening"],
        "screening_jobs": [job for job, _score, _status in ranked_jobs],
    }


def _screen_profiles(state: CollectionState, runtime: Runtime[CollectionContext]) -> CollectionState:
    screening = runtime.context["profile_screening"]
    recommended_jobs = []
    eligible_ids = {(job.source, job.external_id) for job in state["eligible_jobs"]}
    for job in state["screening_jobs"]:
        eligible = (job.source, job.external_id) in eligible_ids
        assessment = assess_profile(job, screening, state["prepared_profile"])
        with psycopg.connect(runtime.context["database_url"], connect_timeout=5) as connection:
            if screening.revision is not None and connection.execute(
                "SELECT 1 FROM candidatura.candidate_profile WHERE singleton AND revision = %s FOR SHARE",
                (screening.revision,),
            ).fetchone() is None:
                continue
            # Confere a elegibilidade atual, pois outra coleta pode ocorrer durante a chamada ao CLI.
            result = connection.execute(
                """
                INSERT INTO candidatura.profile_assessments AS stored (
                    source, external_id, decision, reason, evidence, listing_revision, profile_revision
                )
                SELECT source, external_id, %(decision)s, %(reason)s, %(evidence)s, listing_revision, %(profile_revision)s
                FROM candidatura.jobs
                WHERE source = %(source)s AND external_id = %(external_id)s
                  AND listing_revision = %(listing_revision)s
                  AND triage_status = %(triage_status)s
                  AND (expires_at IS NULL OR expires_at > statement_timestamp())
                  AND manual_status IS NULL
                  AND application_review_reason IS NULL
                  AND application_closed_at IS NULL
                  AND application_attempt_id IS NULL
                FOR UPDATE
                ON CONFLICT (source, external_id) DO UPDATE
                SET decision = EXCLUDED.decision, reason = EXCLUDED.reason, evidence = EXCLUDED.evidence,
                    listing_revision = EXCLUDED.listing_revision, profile_revision = EXCLUDED.profile_revision
                WHERE stored.decision <> 'awaiting_review'
                    OR stored.listing_revision <> EXCLUDED.listing_revision
                    OR stored.profile_revision IS DISTINCT FROM EXCLUDED.profile_revision
                """,
                {
                    "source": job.source.value, "external_id": job.external_id,
                    "profile_revision": screening.revision,
                    "triage_status": "ready_for_screening" if eligible else "awaiting_review",
                    "listing_revision": job.listing_revision, **assessment.model_dump(),
                },
            )
            if result.rowcount == 1 and eligible and assessment.decision == "selected":
                recommended_jobs.append(job)
    return {"recommended_jobs": recommended_jobs}


builder = StateGraph(CollectionState, context_schema=CollectionContext)
builder.add_node("prepare_search", _prepare_search)
builder.add_node("collect", _read_sources)
builder.add_node("triage", _triage_and_store)
builder.add_node("profile_screening", _screen_profiles)
builder.add_edge(START, "prepare_search")
builder.add_edge("prepare_search", "collect")
builder.add_edge("collect", "triage")
builder.add_edge("triage", "profile_screening")
builder.add_edge("profile_screening", END)
collection_graph = builder.compile()


def collect_jobs(
    database_url: str,
    source_readers: Mapping[JobSource, SourceReader],
    *,
    profile_screening: ProfileScreening,
) -> CollectionResult:
    state = collection_graph.invoke(
        {},
        context={
            "database_url": database_url,
            "source_readers": source_readers,
            "profile_screening": profile_screening,
            "started_at": datetime.now(UTC),
        },
    )
    return CollectionResult(
        queried_sources=state["queried_sources"],
        new_jobs=state["new_jobs"],
        eligible_jobs=state["eligible_jobs"],
        recommended_jobs=state["recommended_jobs"],
    )
