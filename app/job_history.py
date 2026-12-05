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

from app.candidate_profile import current_screening
from app.codex_cli import CodexCliError, CodexUsagePausedError
from app.collection import CollectedJob
from app.resume_generation import ResumeClaim, generate_resume, read_resume_version
from app.resume_pdf import render_resume_pdf
from app.review_queue import is_openable_job_link, job_query
from app.settings import JobSource
from app.web_ui import accepts_html, action_notice, portal_links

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
    published_at: datetime | None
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
        if self.profile_is_current and self.profile_decision == "awaiting_review":
            return "Aderência indeterminada"
        return "Recomendada" if self.can_generate_resume else "Coletada"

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
                   jobs.application_link, jobs.description, jobs.collected_at, jobs.published_at,
                   jobs.triage_status, jobs.triage_reason,
                   (jobs.expires_at IS NOT NULL AND jobs.expires_at <= statement_timestamp()) AS expired,
                   assessment.decision AS profile_decision, assessment.reason AS profile_reason,
                   COALESCE(assessment.listing_revision = jobs.listing_revision, false) AS profile_is_current,
                   COALESCE(jobs.application_review_reason,
                       CASE WHEN jobs.triage_status = 'awaiting_review' AND assessment.decision = 'selected'
                              AND assessment.listing_revision = jobs.listing_revision THEN jobs.triage_reason END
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


def _render_history(
    title: str, content: str, *, intro: str = "", current: bool = False, status_code: int = 200
) -> HTMLResponse:
    return HTMLResponse(
        history_template.substitute(
            title=escape(title),
            intro=intro or f'<h1 class="page-heading">{escape(title)}</h1>',
            content=content,
            history_current=' aria-current="page"' if current else "",
        ),
        status_code=status_code,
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
        return _render_history(
            "Histórico de vagas",
            '<div class="empty-state"><p>Nenhuma vaga coletada.</p>'
            '<a class="action-link" href="/">Ir ao painel</a></div>',
            current=True,
        )

    entries = []
    for row in rows:
        job = JobHistoryEntry.model_validate(row)
        query = job_query(job.source, job.external_id)
        result = manual_results.get(row["manual_status"])
        entries.append(
            f'<li><h2 class="job-title"><a href="/historico/vaga?{escape(query)}">{escape(job.title)}</a></h2>'
            f'<p class="meta">{escape(job.company)} · {escape(job.source.value)}</p>'
            + (f'<p class="job-status">{result}</p>' if result else "")
            + "</li>"
        )
    return _render_history(
        "Histórico de vagas", f'<ul class="job-list" role="list">{"".join(entries)}</ul>', current=True
    )


@router.get("/historico/vaga", response_class=HTMLResponse, include_in_schema=False)
def history_detail(request: Request, source: JobSource, external_id: str) -> HTMLResponse:
    job = read_job_history(request.app.state.database_url, source, external_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Vaga não encontrada no histórico.")
    return _render_job_detail(request, job)


def _render_job_detail(
    request: Request, job: JobHistory, *, notice: str = "", status_code: int = 200
) -> HTMLResponse:
    query = escape(job_query(job.source, job.external_id))
    resume_shortcut = (
        '<a class="action-link" href="#curriculo">Ir para currículo</a>'
        if job.can_generate_resume or job.resume_version_id is not None else ""
    )
    intro = (
        '<a class="back-link" href="/historico">Voltar ao histórico</a>'
        f'<div class="job-header"><h1>{escape(job.title)}</h1>'
        f'<p class="meta">{escape(job.company)} · {escape(job.source.value)}</p>'
        f'{portal_links(job.link, job.application_link)}{resume_shortcut}</div>'
    )
    origin = _description_list(
        ("Publicação", _timestamp(job.published_at)),
        ("Coleta", _timestamp(job.collected_at)),
        ("Link do anúncio", job.link if not is_openable_job_link(job.link) else None),
    )
    selection = _description_list(
        ("Triagem", job.triage_reason if job.triage_reason != job.review_reason else None),
        ("Motivo da seleção", job.profile_reason if job.profile_is_current and job.profile_decision == "selected" else None),
        ("Motivo do descarte", job.profile_reason if job.profile_is_current and job.profile_decision == "discarded" else None),
        ("Motivo da aderência indeterminada", job.profile_reason
         if job.profile_is_current and job.profile_decision == "awaiting_review" else None),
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
    can_request_resume = job.can_generate_resume and not job.checked_resume_claims and current_screening(request)
    resume = "<p>Nenhuma versão registrada.</p>"
    if job.resume_version_id is not None:
        version_label = "Versão vinculada à tentativa" if job.application_attempt_id else "Versão preparada"
        claims = "".join(
            f"<li><p>{escape(claim.text)}</p>{_description_list(('Trecho de evidência', claim.evidence))}</li>"
            for claim in job.resume_claims or []
        )
        resume = _description_list((version_label, str(job.resume_version_id)))
        if job.checked_resume_claims:
            resume += (
                f'<div class="actions"><a href="/historico/vaga/curriculo?{query}">Baixar currículo conferido (PDF)</a></div>'
            )
        if claims:
            resume += f'<ul class="resume-evidence">{claims}</ul>'
    if job.resume_usage_paused_at is not None:
        label = "Pausa anterior pelo Codex" if job.checked_resume_claims else "Geração pausada pelo Codex"
        resume += f'<div class="description-group">{_description_list((label, _timestamp(job.resume_usage_paused_at)))}</div>'
        if can_request_resume:
            resume += "<p>Quando o uso do Codex voltar a estar disponível, solicite a geração novamente.</p>"
    if can_request_resume:
        resume += (
            f'<div class="actions"><form action="/historico/vaga/curriculo?{query}" method="post" '
            'data-pending="Gerando e conferindo o currículo…" data-status="resume-status">'
            '<button type="submit" class="primary">Gerar currículo personalizado</button></form></div>'
            '<p id="resume-status" class="live-status" role="status"></p>'
        )
    elif job.can_generate_resume and not job.checked_resume_claims:
        resume += '<p><a href="/#perfil">Preencha seu perfil</a> para gerar um currículo personalizado.</p>'

    decision_controls = ""
    if job.manual_status is None:
        decision_controls = (
            '<p class="hint description-group">Registre a conclusão depois de se candidatar no portal.</p>'
            '<div class="actions">'
            f'<form action="/historico/vaga/decisao?{query}&amp;decision=completed" method="post">'
            '<button type="submit">Marcar como candidatura concluída</button></form>'
            f'<form action="/historico/vaga/decisao?{query}&amp;decision=discarded" method="post">'
            '<button type="submit" class="destructive">Descartar</button></form></div>'
        )

    return _render_history(
        job.title,
        f'{notice}<div class="stack">'
        '<section id="resultado" class="panel" tabindex="-1" aria-labelledby="result-title">'
        f'<h2 id="result-title">Situação da vaga</h2>{outcome}{decision_controls}</section>'
        '<div class="layout"><div class="stack">'
        f'<section class="panel"><h2>Descrição</h2><p class="job-description">{escape(job.description)}</p></section>'
        + (f'<section class="panel"><h2>Triagem e seleção</h2>{selection}</section>' if selection else "")
        + '</div><div class="stack">'
        + '<section class="panel" id="curriculo" tabindex="-1" aria-labelledby="resume-title">'
        + f'<h2 id="resume-title">Currículo</h2>{resume}</section>'
        + f'<section class="panel"><h2>Origem</h2>{origin}</section></div></div></div>',
        intro=intro,
        status_code=status_code,
    )


def _job_action_error(
    request: Request, source: JobSource, external_id: str, code: int, title: str, detail: str
) -> HTMLResponse:
    if not accepts_html(request):
        raise HTTPException(code, detail=detail)

    notice = action_notice(title, detail, warning=True)
    job = read_job_history(request.app.state.database_url, source, external_id)
    if job is None:
        return _render_history(
            "Vaga indisponível",
            f'{notice}<a class="back-link" href="/historico">Voltar ao histórico</a>',
            status_code=code,
        )
    return _render_job_detail(request, job, notice=notice, status_code=code)


@router.post("/historico/vaga/decisao", include_in_schema=False, response_model=None)
def decide_job(
    request: Request, source: JobSource, external_id: str, decision: ManualDecision
) -> HTMLResponse | RedirectResponse:
    exists = None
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
    if result.rowcount == 0:
        code, detail = (
            (status.HTTP_404_NOT_FOUND, "Vaga não encontrada no histórico.")
            if exists is None else (status.HTTP_409_CONFLICT, "A vaga já tem uma decisão registrada.")
        )
        return _job_action_error(request, source, external_id, code, "Decisão não registrada.", detail)
    fragment = "#resultado" if accepts_html(request) else ""
    return RedirectResponse(
        f"/historico/vaga?{job_query(source, external_id)}{fragment}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/historico/vaga/curriculo", include_in_schema=False, response_model=None)
def request_resume(request: Request, source: JobSource, external_id: str) -> HTMLResponse | RedirectResponse:
    database_url = request.app.state.database_url
    screening = current_screening(request)
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        row = connection.execute(
            "SELECT * FROM candidatura.jobs WHERE source = %s AND external_id = %s",
            (source.value, external_id),
        ).fetchone()
    if row is None:
        return _job_action_error(
            request, source, external_id, status.HTTP_404_NOT_FOUND,
            "Currículo indisponível.", "Vaga não encontrada no histórico.",
        )
    if screening is None:
        return _job_action_error(
            request, source, external_id, status.HTTP_409_CONFLICT,
            "Currículo indisponível.", "Configure o perfil para gerar o currículo.",
        )
    job = CollectedJob.model_validate(row)
    try:
        generate_resume(database_url, job, screening.evidence)
    except CodexUsagePausedError as error:
        return _job_action_error(
            request, source, external_id, status.HTTP_503_SERVICE_UNAVAILABLE,
            "Geração do currículo pausada.", str(error),
        )
    except CodexCliError as error:
        return _job_action_error(
            request, source, external_id, status.HTTP_502_BAD_GATEWAY,
            "Falha ao gerar o currículo.", str(error),
        )
    version = read_resume_version(database_url, source, external_id)
    if version is None or not version.fidelity_checked:
        return _job_action_error(
            request, source, external_id, status.HTTP_409_CONFLICT,
            "Currículo indisponível.", "A vaga precisa estar entre as recomendações ativas.",
        )
    fragment = "#curriculo" if accepts_html(request) else ""
    return RedirectResponse(
        f"/historico/vaga?{job_query(source, external_id)}{fragment}", status_code=status.HTTP_303_SEE_OTHER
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
