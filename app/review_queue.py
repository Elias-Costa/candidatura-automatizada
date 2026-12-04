import re

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel


class ReviewJob(BaseModel):
    title: str
    company: str
    link: str
    triage_reason: str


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
            WHERE jobs.triage_status = 'awaiting_review' OR assessment.decision = 'awaiting_review'
               OR jobs.application_review_reason IS NOT NULL
            ORDER BY jobs.collected_at DESC, jobs.source, jobs.external_id
            """
        ).fetchall()
    return [ReviewJob.model_validate(row) for row in rows]
