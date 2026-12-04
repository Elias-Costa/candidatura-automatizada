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
            SELECT title, company, link, triage_reason
            FROM candidatura.jobs
            WHERE triage_status = 'awaiting_review'
            ORDER BY collected_at DESC, source, external_id
            """
        ).fetchall()
    return [ReviewJob.model_validate(row) for row in rows]
