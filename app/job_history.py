from datetime import datetime
from html import escape
from pathlib import Path
from string import Template
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.codex_cli import CodexCliError, CodexUsagePausedError
from app.collection import CollectedJob
from app.resume_generation import ResumeClaim, generate_resume, read_resume_version
from app.resume_pdf import render_resume_pdf
from app.review_queue import is_openable_job_link, job_query
from app.settings import JobSource

router = APIRouter()
history_template = Template(Path(__file__).with_name("history.html").read_text(encoding="utf-8"))

type ManualDecision = Literal["discarded", "completed"]
manual_results = {"discarded": "Descartada por você", "completed": "Candidatura concluída por você"}

class JobHistoryEntry(BaseModel):
    source: JobSource
    external_id: str
    title: str
    company: str


class JobHistory(JobHistoryEntry):
    link: str
    application_link: str | None
    description: str
    collected_at: datetime
    expired: bool
    triage_status: str
    triage_reason: str | None
    profile_decision: str | None
    profile_reason: str | None
    profile_is_current: bool
    review_reason: str | None
    application_closed_reason: str | None
    application_attempt_id: UUID | None
    application_started_at: datetime | None
    application_confirmed_at: datetime | None
    application_receipt: str | None
    manual_status: ManualDecision | None
    manual_decided_at: datetime | None
    resume_version_id: UUID | None
    resume_claims: list[ResumeClaim] | None
    resume_fidelity_checked: bool | None
    resume_usage_paused_at: datetime | None

    @property
    def checked_resume_claims(self) -> list[ResumeClaim] | None:
        return self.resume_claims if self.resume_fidelity_checked else None

    @property
    def result(self) -> str:
        if self.manual_status is not None:
            return manual_results[self.manual_status]
        if self.application_confirmed_at is not None:
            return "Enviada"
        if self.application_attempt_id is not None:
            return "Sem confirmação"
        if self.application_closed_reason is not None or self.expired:
            return "Vaga encerrada"
        if self.review_reason is not None:
            return "Aguardando análise"
        if self.triage_status == "discarded" or (self.profile_is_current and self.profile_decision == "discarded"):
            return "Descartada na triagem"
        return "Para analisar" if self.can_generate_resume else "Coletada"

    @property
    def can_generate_resume(self) -> bool:
        return (
            self.manual_status is None
            and self.triage_status == "ready_for_screening"
            and self.profile_decision == "selected"
            and self.profile_is_current
            and not self.expired
            and self.review_reason is None
            and self.application_attempt_id is None
            and self.application_closed_reason is None
        )


def read_job_history(database_url: str, source: JobSource, external_id: str) -> JobHistory | None:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        row = connection.execute(
            """
            SELECT jobs.source, jobs.external_id, jobs.title, jobs.company, jobs.link,
                   jobs.application_link, jobs.description, jobs.collected_at, jobs.triage_status, jobs.triage_reason,
                   (jobs.expires_at IS NOT NULL AND jobs.expires_at <= statement_timestamp()) AS expired,
                   assessment.decision AS profile_decision, assessment.reason AS profile_reason,
                   COALESCE(assessment.listing_revision = jobs.listing_revision, false) AS profile_is_current,
                   COALESCE(jobs.application_review_reason,
                       CASE WHEN jobs.triage_status = 'awaiting_review' THEN jobs.triage_reason
                            WHEN jobs.triage_status = 'ready_for_screening' AND assessment.decision = 'awaiting_review'
                              AND assessment.listing_revision = jobs.listing_revision THEN assessment.reason END
                   ) AS review_reason,
                   jobs.application_closed_reason, jobs.application_attempt_id,
                   jobs.application_started_at, jobs.application_confirmed_at, jobs.application_receipt,
                   jobs.manual_status, jobs.manual_decided_at,
                   jobs.resume_usage_paused_at,
                   resume.version_id AS resume_version_id, resume.claims AS resume_claims,
                   resume.fidelity_checked AS resume_fidelity_checked
            FROM candidatura.jobs AS jobs
            LEFT JOIN candidatura.profile_assessments AS assessment USING (source, external_id)
            LEFT JOIN candidatura.resume_versions AS resume
              ON resume.source = jobs.source AND resume.external_id = jobs.external_id
             AND (jobs.application_attempt_id IS NULL OR resume.version_id = jobs.application_resume_version_id)
            WHERE jobs.source = %s AND jobs.external_id = %s
            """,
            (source.value, external_id),
        ).fetchone()
    return JobHistory.model_validate(row) if row is not None else None


def _description_list(*fields: tuple[str, str | None]) -> str:
    items = "".join(
        f"<dt>{label}</dt><dd>{escape(value)}</dd>" for label, value in fields if value is not None
    )
    return f"<dl>{items}</dl>" if items else ""


def _timestamp(value: datetime | None) -> str | None:
    return value.isoformat(sep=" ", timespec="seconds") if value is not None else None


def _render_history(title: str, content: str) -> HTMLResponse:
    return HTMLResponse(
        history_template.substitute(title=escape(title), content=content),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/historico", response_class=HTMLResponse, include_in_schema=False)
def history_index(request: Request) -> HTMLResponse:
    with psycopg.connect(request.app.state.database_url, connect_timeout=5, row_factory=dict_row) as connection:
        rows = connection.execute(
            """
            SELECT source, external_id, title, company, manual_status
            FROM candidatura.jobs
            ORDER BY collected_at DESC, source, external_id
            """
        ).fetchall()

    if not rows:
        return _render_history("Histórico de vagas", "<p>Nenhuma vaga coletada.</p>")

    entries = []
    for row in rows:
        job = JobHistoryEntry.model_validate(row)
        query = job_query(job.source, job.external_id)
        result = manual_results.get(row["manual_status"])
        entries.append(
            f'<li><a href="/historico/vaga?{escape(query)}">{escape(job.title)}</a>'
            f'<p>{escape(job.company)} · {escape(job.source.value)}</p>'
            + (f"<p>{result}</p>" if result else "")
            + "</li>"
        )
    return _render_history("Histórico de vagas", '<ul class="jobs">' + "".join(entries) + "</ul>")


@router.get("/historico/vaga", response_class=HTMLResponse, include_in_schema=False)
def history_detail(request: Request, source: JobSource, external_id: str) -> HTMLResponse:
    job = read_job_history(request.app.state.database_url, source, external_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Vaga não encontrada no histórico.")

    openable = is_openable_job_link(job.link)
    query = escape(job_query(job.source, job.external_id))
    origin = _description_list(
        ("Empresa", job.company),
        ("Fonte", job.source.value),
        ("Link do anúncio", job.link if not openable else None),
        ("Coleta", _timestamp(job.collected_at)),
    )
    if openable:
        origin += f'<p><a href="{escape(job.link)}">Abrir anúncio</a></p>'
    if job.application_link and is_openable_job_link(job.application_link):
        origin += f'<p><a href="{escape(job.application_link)}">Abrir candidatura</a></p>'
    selection = _description_list(
        ("Triagem", job.triage_reason if job.triage_reason != job.review_reason else None),
        ("Motivo da seleção", job.profile_reason if job.profile_is_current and job.profile_decision == "selected" else None),
        ("Motivo do descarte", job.profile_reason if job.profile_is_current and job.profile_decision == "discarded" else None),
        ("Avaliação anterior do perfil", job.profile_reason if not job.profile_is_current else None),
    )
    outcome = _description_list(
        ("Situação", job.result),
        ("Decisão registrada em", _timestamp(job.manual_decided_at)),
        ("Motivo da análise", job.review_reason),
        ("Motivo do encerramento", job.application_closed_reason),
        ("Tentativa", str(job.application_attempt_id) if job.application_attempt_id is not None else None),
        ("Início do envio", _timestamp(job.application_started_at)),
        ("Confirmação do portal", _timestamp(job.application_confirmed_at)),
        ("Comprovante", job.application_receipt),
    )
    resume = "<p>Nenhuma versão registrada.</p>"
    if job.resume_version_id is not None:
        version_label = "Versão vinculada à tentativa" if job.application_attempt_id else "Versão preparada"
        claims = "".join(
            f"<li><p>{escape(claim.text)}</p>{_description_list(('Trecho de evidência', claim.evidence))}</li>"
            for claim in job.resume_claims or []
        )
        resume = _description_list((version_label, str(job.resume_version_id))) + f"<ul>{claims}</ul>"
        if job.checked_resume_claims:
            resume += (
                f'<p><a href="/historico/vaga/curriculo?{query}">Baixar currículo conferido (PDF)</a></p>'
            )
    can_request_resume = job.can_generate_resume and not job.checked_resume_claims and request.app.state.profile_screening
    if job.resume_usage_paused_at is not None:
        label = "Pausa anterior pelo Codex" if job.checked_resume_claims else "Geração pausada pelo Codex"
        resume += _description_list((label, _timestamp(job.resume_usage_paused_at)))
        if can_request_resume:
            resume += "<p>Quando o uso do Codex voltar a estar disponível, solicite a geração novamente.</p>"
    actions = []
    if can_request_resume:
        actions.append(
            f'<form action="/historico/vaga/curriculo?{query}" method="post">'
            '<button type="submit">Gerar currículo personalizado</button></form>'
        )
    if job.manual_status is None:
        for decision, label in (("discarded", "Descartar"), ("completed", "Marcar como candidatura concluída")):
            actions.append(
                f'<form action="/historico/vaga/decisao?{query}&amp;decision={decision}" method="post">'
                f'<button type="submit">{label}</button></form>'
            )
    action_section = (
        '<section><h2>Decisão sobre a vaga</h2><div class="actions">' + "".join(actions) + "</div></section>"
        if actions else ""
    )

    return _render_history(
        job.title,
        '<p><a href="/historico">Voltar ao histórico</a></p>'
        f"<section><h2>Origem</h2>{origin}</section>"
        f'<section><h2>Descrição</h2><p class="job-description">{escape(job.description)}</p></section>'
        + (f"<section><h2>Triagem e seleção</h2>{selection}</section>" if selection else "")
        + f"<section><h2>Currículo</h2>{resume}</section>"
        + f"<section><h2>Resultado da candidatura</h2>{outcome}</section>"
        + action_section,
    )


@router.post("/historico/vaga/decisao", include_in_schema=False)
def decide_job(request: Request, source: JobSource, external_id: str, decision: ManualDecision) -> RedirectResponse:
    with psycopg.connect(request.app.state.database_url, connect_timeout=5) as connection:
        result = connection.execute(
            """
            UPDATE candidatura.jobs
            SET manual_status = %s, manual_decided_at = COALESCE(manual_decided_at, statement_timestamp())
            WHERE source = %s AND external_id = %s AND (manual_status IS NULL OR manual_status = %s)
            """,
            (decision, source.value, external_id, decision),
        )
        if result.rowcount == 0:
            exists = connection.execute(
                "SELECT 1 FROM candidatura.jobs WHERE source = %s AND external_id = %s",
                (source.value, external_id),
            ).fetchone()
            if exists is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Vaga não encontrada no histórico.")
            raise HTTPException(status.HTTP_409_CONFLICT, detail="A vaga já tem uma decisão registrada.")
    return RedirectResponse(
        f"/historico/vaga?{job_query(source, external_id)}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/historico/vaga/curriculo", include_in_schema=False)
def request_resume(request: Request, source: JobSource, external_id: str) -> RedirectResponse:
    database_url = request.app.state.database_url
    screening = request.app.state.profile_screening
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        row = connection.execute(
            "SELECT * FROM candidatura.jobs WHERE source = %s AND external_id = %s",
            (source.value, external_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Vaga não encontrada no histórico.")
    if screening is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Configure o perfil para gerar o currículo.")
    job = CollectedJob.model_validate(row)
    try:
        generate_resume(database_url, job, screening.evidence)
    except CodexUsagePausedError as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)) from error
    except CodexCliError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=str(error)) from error
    version = read_resume_version(database_url, source, external_id)
    if version is None or not version.fidelity_checked:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A vaga precisa estar entre as recomendações ativas.")
    return RedirectResponse(
        f"/historico/vaga?{job_query(source, external_id)}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.get("/historico/vaga/curriculo", response_class=Response, include_in_schema=False)
def download_checked_resume(request: Request, source: JobSource, external_id: str) -> Response:
    job = read_job_history(request.app.state.database_url, source, external_id)
    if job is None or not job.checked_resume_claims:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Currículo conferido não encontrado para a vaga.")

    return Response(
        render_resume_pdf(job.checked_resume_claims),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="curriculo-{job.resume_version_id}.pdf"',
            "Cache-Control": "no-store",
        },
    )
