from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from psycopg.rows import dict_row
from pydantic import AwareDatetime, BaseModel, Field

from app.profile_screening import ProfileScreening, assess_profile
from app.settings import JobSource, read_settings
from app.triage import REMOTE_CRITERION, WorkMode, assess_criteria, criteria_keys, screen_job


class SourceJob(BaseModel):
    external_id: str
    title: str
    company: str
    description: str
    link: str
    application_link: str | None = None
    work_mode: WorkMode | None = None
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


class CollectionState(TypedDict, total=False):
    listings: list[tuple[JobSource, SourceJob]]
    expired_listings: list[tuple[JobSource, ExpiredListing]]
    requirements: dict[str, str]
    preferences: dict[str, str]
    queried_sources: list[JobSource]
    new_jobs: list[CollectedJob]
    eligible_jobs: list[CollectedJob]
    recommended_jobs: list[CollectedJob]


def _read_sources(_state: CollectionState, runtime: Runtime[CollectionContext]) -> CollectionState:
    settings = read_settings(runtime.context["database_url"])
    enabled_sources = set(settings.enabled_sources)
    queried_sources = []
    listings = []
    expired_listings = []
    for source, read_source in runtime.context["source_readers"].items():
        if source in enabled_sources:
            queried_sources.append(source)
            for job in read_source():
                if isinstance(job, ExpiredListing):
                    expired_listings.append((source, job))
                else:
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
    if status != "ready_for_screening":
        return status, reason, matched

    criteria = {key: label for key, label in (preferences | requirements).items() if key != REMOTE_CRITERION}
    assessments = assess_criteria(
        job.model_dump(include={"title", "company", "description", "work_mode"}, mode="json"), criteria
    )
    mandatory = {key: item for key, item in assessments.items() if key in requirements}
    for result, status in (("unmet", "discarded"), ("unknown", "awaiting_review")):
        issues = [f"{requirements[key]} — {item.reason}" for key, item in mandatory.items() if item.status == result]
        if issues:
            return status, " ".join(issues), matched

    matched.extend(key for key, item in assessments.items() if key in preferences and item.status == "met")
    reasons = [f"{requirements[key]} — {item.reason}" for key, item in mandatory.items()]
    if reason:
        reasons.insert(0, reason)
    return "ready_for_screening", " ".join(reasons) or None, matched


def _triage_and_store(
    state: CollectionState, runtime: Runtime[CollectionContext]
) -> CollectionState:
    if not state["listings"] and not state["expired_listings"]:
        return {"new_jobs": [], "eligible_jobs": []}

    new_jobs = []
    eligible_by_id = {}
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
                    expires_at, triage_status, triage_reason, matched_preferences
                ) VALUES (
                    %(source)s, %(external_id)s, %(title)s, %(company)s, %(description)s, %(link)s, %(application_link)s,
                    %(work_mode)s, %(expires_at)s, %(triage_status)s, %(triage_reason)s, %(matched_preferences)s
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
                        work_mode = %(work_mode)s, expires_at = %(expires_at)s,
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
            if row is not None and row["triage_status"] == "ready_for_screening" and not row.get("profile_review_pending"):
                score = len(preference_keys & set(row["matched_preferences"]))
                eligible_by_id[identity] = (CollectedJob.model_validate(row), score)
            else:
                eligible_by_id.pop(identity, None)

    ranked_jobs = sorted(eligible_by_id.values(), key=lambda item: item[1], reverse=True)
    eligible_jobs = [job for job, _score in ranked_jobs]
    return {"new_jobs": new_jobs, "eligible_jobs": eligible_jobs}


def _screen_profiles(state: CollectionState, runtime: Runtime[CollectionContext]) -> CollectionState:
    screening = runtime.context["profile_screening"]
    recommended_jobs = []
    for job in state["eligible_jobs"]:
        assessment = assess_profile(job, screening)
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
                  AND triage_status = 'ready_for_screening'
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
                    "listing_revision": job.listing_revision, **assessment.model_dump(),
                },
            )
            if result.rowcount == 1 and assessment.decision == "selected":
                recommended_jobs.append(job)
    return {"recommended_jobs": recommended_jobs}


builder = StateGraph(CollectionState, context_schema=CollectionContext)
builder.add_node("collect", _read_sources)
builder.add_node("triage", _triage_and_store)
builder.add_node("profile_screening", _screen_profiles)
builder.add_edge(START, "collect")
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
        },
    )
    return CollectionResult(
        queried_sources=state["queried_sources"],
        new_jobs=state["new_jobs"],
        eligible_jobs=state["eligible_jobs"],
        recommended_jobs=state["recommended_jobs"],
    )
