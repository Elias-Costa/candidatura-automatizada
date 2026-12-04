import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel


class ReviewJob(BaseModel):
    title: str
    company: str
    link: str
    triage_reason: str


def read_review_jobs(database_url: str) -> list[ReviewJob]:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        rows = connection.execute(
            """
            SELECT jobs.title, jobs.company, jobs.link,
                   CASE WHEN jobs.triage_status = 'awaiting_review' THEN jobs.triage_reason
                        ELSE assessment.reason END AS triage_reason
            FROM candidatura.jobs AS jobs
            LEFT JOIN candidatura.profile_assessments AS assessment USING (source, external_id)
            WHERE jobs.triage_status = 'awaiting_review' OR assessment.decision = 'awaiting_review'
            ORDER BY jobs.collected_at DESC, jobs.source, jobs.external_id
            """
        ).fetchall()
    return [ReviewJob.model_validate(row) for row in rows]
