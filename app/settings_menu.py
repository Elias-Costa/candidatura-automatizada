from datetime import UTC, datetime
from html import escape
from pathlib import Path
from string import Template

from fastapi import APIRouter, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError

from app.candidate_profile import (
    MAX_PROFILE_REQUEST_BYTES,
    ProfileConflictError,
    ProfileInputError,
    ProfileUpdate,
    read_profile,
    save_profile,
)
from app.review_queue import job_query, read_recommended_jobs, read_review_jobs
from app.settings import JobSource, PublicationPeriod, Settings, read_settings, write_settings
from app.triage import criteria_keys
from app.web_ui import action_notice, portal_links

router = APIRouter()
menu_template = Template(Path(__file__).with_name("settings.html").read_text(encoding="utf-8"))


def _criteria_options(options: list[str] | None, active: list[str]) -> str:
    selected = criteria_keys(active)
    labels = criteria_keys((options or []) + active)
    entries = []
    for key, label in labels.items():
        label = escape(label)
        checked = " checked" if key in selected else ""
        entries.append(
            f'<li class="criterion"><label class="check-option">'
            f'<input type="checkbox" value="{label}"{checked}> <span>{label}</span></label>'
            f'<button type="button" data-remove-criterion aria-label="Remover critério {label}">Remover</button></li>'
        )
    return "".join(entries)


def _job_list(jobs: list[str], empty: str) -> str:
    return f'<ul class="job-list" role="list">{"".join(jobs)}</ul>' if jobs else empty


def _job_card(source: JobSource, external_id: str, title: str, company: str, reason: str, links: str) -> str:
    query = escape(job_query(source, external_id))
    return (
        f'<li><h3 class="job-title"><a href="/historico/vaga?{query}">{escape(title)}</a></h3>'
        f'<p class="meta">{escape(company)} · {escape(source.value)}</p>'
        f'<p class="job-reason">{escape(reason)}</p>{links}</li>'
    )


def render_panel(request: Request, *, notice: str = "", status_code: int = 200) -> HTMLResponse:
    database_url = request.app.state.database_url
    settings = read_settings(database_url)
    profile = read_profile(database_url)
    screening = request.app.state.profile_screening or profile.screening()
    now = datetime.now(UTC)
    period = settings.publication_period
    window = (period.cutoff(now), now, screening.revision if screening else None)
    portfolio_url = escape(str(profile.portfolio_url)) if profile.portfolio_url else ""
    portfolio_link = (
        f'<p><a href="{portfolio_url}">Abrir portfólio</a></p>' if portfolio_url else ""
    )
    resume_entries = [
        f'<li><label class="check-option"><input type="checkbox" name="remove-resume" value="{resume.id}">'
        f'<span>Remover {escape(resume.name)}</span></label></li>'
        for resume in profile.resumes
    ]
    source_options = []
    source_readers = request.app.state.source_readers
    for source in sorted(JobSource, key=lambda source: source not in source_readers):
        label = escape(source.value)
        checked = " checked" if source in settings.enabled_sources else ""
        integration = "<small>Coleta disponível</small>" if source in source_readers else ""
        source_options.append(
            f'<label class="check-option"><input type="checkbox" name="enabled_sources" '
            f'value="{label}"{checked}> <span>{label}{integration}</span></label>'
        )

    period_options = []
    for option in PublicationPeriod:
        selected = " selected" if option == period else ""
        period_options.append(f'<option value="{option.value}"{selected}>{option.label}</option>')

    review_items = [
        _job_card(job.source, job.external_id, job.title, job.company, job.triage_reason, portal_links(job.link))
        for job in read_review_jobs(database_url, *window)
    ]
    recommended_items = [
        _job_card(job.source, job.external_id, job.title, job.company, job.reason, portal_links(job.link, job.application_link))
        for job in read_recommended_jobs(database_url, list(criteria_keys(settings.preferences)), *window)
    ]
    empty_recommendations = "<p>Nenhuma vaga recomendada.</p>"
    return HTMLResponse(
        menu_template.substitute(
            source_options="\n".join(source_options),
            publication_period_options="\n".join(period_options),
            publication_period_label=period.label,
            saved_settings_notice="Configurações salvas." if request.query_params.get("configuracoes") == "salvas" else "",
            requirements=_criteria_options(settings.requirement_options, settings.requirements),
            preferences=_criteria_options(settings.preference_options, settings.preferences),
            profile_revision=profile.revision,
            selection_condition=escape(profile.selection_condition),
            portfolio_url=portfolio_url,
            portfolio_link=portfolio_link,
            resumes=f'<ul class="profile-resumes" role="list">{"".join(resume_entries)}</ul>'
            if resume_entries else "",
            profile_notice='<p class="notice" role="status">Perfil salvo.</p>'
            if request.query_params.get("perfil") == "salvo" else "",
            profile_action="" if screening else '<a href="#perfil">Preencha seu perfil para buscar vagas</a>',
            search_disabled="" if screening else ' disabled aria-describedby="search-help"',
            collection_notice=notice,
            review_queue=_job_list(review_items, '<p class="empty-state">Nenhuma vaga aguardando análise.</p>'),
            recommendations=_job_list(recommended_items, f'<div class="empty-state">{empty_recommendations}</div>'),
        ),
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def settings_menu(request: Request) -> HTMLResponse:
    result = request.query_params.get("busca")
    notice = ""
    if result == "concluida":
        notice = action_notice("Busca concluída.", "Confira as recomendações e as vagas para analisar abaixo.")
    elif result == "sem-fontes":
        notice = action_notice(
            "Nenhuma fonte consultada.",
            "Habilite uma fonte com coleta disponível nas configurações, salve e busque novamente.",
            warning=True,
        )
    return render_panel(request, notice=notice)


@router.put("/api/configuracoes", status_code=status.HTTP_204_NO_CONTENT)
def save_settings(request: Request, settings: Settings) -> Response:
    write_settings(request.app.state.database_url, settings)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/api/perfil", status_code=status.HTTP_204_NO_CONTENT)
async def update_profile(request: Request) -> Response:
    def error(field: str, message: str, code: int = 422) -> JSONResponse:
        return JSONResponse({"field": field, "message": message}, status_code=code)

    raw_body = bytearray()
    async for chunk in request.stream():
        if len(raw_body) + len(chunk) > MAX_PROFILE_REQUEST_BYTES:
            return error("resumes", "Envie menos arquivos de cada vez.", 413)
        raw_body.extend(chunk)
    try:
        update = ProfileUpdate.model_validate_json(raw_body)
    except ValidationError as invalid:
        field = invalid.errors(include_input=False)[0]["loc"]
        if field and field[0] == "portfolio_url":
            return error("portfolio-url", "Informe um link válido que comece com https:// ou http://.")
        if field and field[0] == "selection_condition":
            return error("selection-condition", "Escreva a regra usada para recomendar vagas.")
        return error("resumes", "Confira os arquivos. O limite de cada PDF é 10 MB.")
    try:
        await run_in_threadpool(save_profile, request.app.state.database_url, update)
    except ProfileInputError as invalid:
        return error(invalid.field, str(invalid))
    except ProfileConflictError as conflict:
        return error("", str(conflict), 409)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
