import re
from datetime import datetime
from urllib.parse import urlencode

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.settings import JobSource


class ReviewJob(BaseModel):
    source: JobSource
    external_id: str
    title: str
    company: str
    link: str
    triage_reason: str


class RecommendedJob(BaseModel):
    source: JobSource
    external_id: str
    title: str
    company: str
    link: str
    application_link: str | None
    reason: str


def job_query(source: JobSource, external_id: str) -> str:
    return urlencode({"source": source.value, "external_id": external_id})


def is_openable_job_link(link: str) -> bool:
    return link.lower().startswith(("https://", "http://")) or bool(re.fullmatch(r"/(?!/)[^\s\\]+", link))


def read_review_jobs(
    database_url: str, cutoff: datetime, now: datetime, profile_revision: int | None
) -> list[ReviewJob]:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        rows = connection.execute(
            """
            SELECT jobs.source, jobs.external_id, jobs.title, jobs.company, jobs.link,
                   COALESCE(jobs.application_review_reason, jobs.triage_reason) AS triage_reason
            FROM candidatura.jobs AS jobs
            JOIN candidatura.profile_assessments AS assessment USING (source, external_id, listing_revision)
            WHERE jobs.manual_status IS NULL AND (
                (jobs.triage_status = 'awaiting_review'
                    AND NOT starts_with(jobs.triage_reason, 'Dados bloqueados solicitados no anúncio: '))
                OR jobs.application_review_reason IS NOT NULL
            )
              AND assessment.decision = 'selected'
              AND assessment.profile_revision IS NOT DISTINCT FROM %s
              AND jobs.published_at BETWEEN %s AND %s
              AND (jobs.expires_at IS NULL OR jobs.expires_at > statement_timestamp())
            ORDER BY jobs.collected_at DESC, jobs.source, jobs.external_id
            """,
            (profile_revision, cutoff, now),
        ).fetchall()
    return [ReviewJob.model_validate(row) for row in rows]


def read_recommended_jobs(
    database_url: str, preferences: list[str], cutoff: datetime, now: datetime, profile_revision: int | None
) -> list[RecommendedJob]:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        rows = connection.execute(
            """
            SELECT jobs.source, jobs.external_id, jobs.title, jobs.company, jobs.link,
                   jobs.application_link, assessment.reason
            FROM candidatura.jobs AS jobs
            JOIN candidatura.profile_assessments AS assessment USING (source, external_id, listing_revision)
            WHERE jobs.triage_status = 'ready_for_screening' AND assessment.decision = 'selected'
              AND assessment.profile_revision IS NOT DISTINCT FROM %s
              AND jobs.published_at BETWEEN %s AND %s
              AND jobs.manual_status IS NULL AND jobs.application_review_reason IS NULL
              AND jobs.application_closed_at IS NULL AND jobs.application_attempt_id IS NULL
              AND (jobs.expires_at IS NULL OR jobs.expires_at > statement_timestamp())
            ORDER BY (SELECT count(*) FROM unnest(jobs.matched_preferences) AS matched(criterion)
                      WHERE criterion = ANY(%s)) DESC,
                     jobs.collected_at DESC, jobs.source, jobs.external_id
            """,
            (profile_revision, cutoff, now, preferences),
        ).fetchall()
    return [RecommendedJob.model_validate(row) for row in rows]
