import re
from urllib.parse import urlencode

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.settings import JobSource
from app.triage import WorkMode


class ReviewJob(BaseModel):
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


def read_review_jobs(database_url: str) -> list[ReviewJob]:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        rows = connection.execute(
            """
            SELECT jobs.title, jobs.company, jobs.link,
                   COALESCE(jobs.application_review_reason,
                       CASE WHEN jobs.triage_status = 'awaiting_review' THEN jobs.triage_reason
                            ELSE assessment.reason END) AS triage_reason
            FROM candidatura.jobs AS jobs
            LEFT JOIN candidatura.profile_assessments AS assessment USING (source, external_id)
            WHERE jobs.manual_status IS NULL AND (
                jobs.triage_status = 'awaiting_review' OR assessment.decision = 'awaiting_review'
                OR jobs.application_review_reason IS NOT NULL
            )
            ORDER BY jobs.collected_at DESC, jobs.source, jobs.external_id
            """
        ).fetchall()
    return [ReviewJob.model_validate(row) for row in rows]


def read_recommended_jobs(database_url: str, remote_preferred: bool) -> list[RecommendedJob]:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        rows = connection.execute(
            """
            SELECT jobs.source, jobs.external_id, jobs.title, jobs.company, jobs.link,
                   jobs.application_link, assessment.reason
            FROM candidatura.jobs AS jobs
            JOIN candidatura.profile_assessments AS assessment USING (source, external_id)
            WHERE jobs.triage_status = 'ready_for_screening' AND assessment.decision = 'selected'
              AND jobs.manual_status IS NULL AND jobs.application_review_reason IS NULL
              AND jobs.application_closed_at IS NULL AND jobs.application_attempt_id IS NULL
            ORDER BY CASE WHEN %s AND jobs.work_mode = %s THEN 0 ELSE 1 END,
                     jobs.collected_at DESC, jobs.source, jobs.external_id
            """,
            (remote_preferred, WorkMode.REMOTE.value),
        ).fetchall()
    return [RecommendedJob.model_validate(row) for row in rows]
