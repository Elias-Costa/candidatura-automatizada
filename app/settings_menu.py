from datetime import time
from html import escape
from pathlib import Path
from string import Template

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import HTMLResponse

from app.collection_schedule import read_last_daily_collection
from app.review_queue import job_query, read_recommended_jobs, read_review_jobs
from app.settings import JobSource, Settings, read_settings, write_settings
from app.triage import criteria_keys
from app.web_ui import action_notice, portal_links

router = APIRouter()
menu_template = Template(Path(__file__).with_name("settings.html").read_text(encoding="utf-8"))


def _daily_collection_summary(database_url: str, daily_time: time | None) -> str:
    schedule = (
        f"Horário diário às {daily_time:%H:%M} no fuso da máquina."
        if daily_time is not None else "Agendamento desativado."
    )
    last_run = read_last_daily_collection(database_url)
    if last_run is None:
        return f"<p>{schedule}</p><p>Nenhuma varredura agendada registrada.</p>"

    started_at = last_run.started_at.astimezone().strftime("%d/%m/%Y às %H:%M")
    messages = {
        "started": "Execução sem resultado registrado.",
        "paused": "Pausada pelas condições de uso do Codex.",
        "failed": "Falha durante a varredura. Consulte o registro da aplicação.",
    }
    if last_run.status == "completed":
        count = last_run.new_job_count
        jobs = "1 vaga nova" if count == 1 else f"{count} vagas novas"
        sources = ", ".join(last_run.queried_sources or [])
        source_summary = (
            f"Fontes consultadas — {escape(sources)}" if sources else "Nenhuma fonte consultada."
        )
        result = (
            f"<p>Varredura concluída com {jobs}.</p><p>{source_summary}</p>"
        )
    else:
        result = f"<p>{messages[last_run.status]}</p>"
    return f"<p>{schedule}</p><p>Último disparo em {started_at}.</p>{result}"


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
    # Leia o resultado antes das vagas para que uma varredura concluída já apareça nas listas.
    daily_collection = _daily_collection_summary(database_url, request.app.state.daily_collection_time)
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

    review_items = [
        _job_card(job.source, job.external_id, job.title, job.company, job.triage_reason, portal_links(job.link))
        for job in read_review_jobs(database_url)
    ]
    recommended_items = [
        _job_card(job.source, job.external_id, job.title, job.company, job.reason, portal_links(job.link, job.application_link))
        for job in read_recommended_jobs(database_url, list(criteria_keys(settings.preferences)))
    ]
    empty_recommendations = "<p>Nenhuma vaga recomendada.</p>"
    if request.app.state.profile_screening is None:
        empty_recommendations += "<p>Configure o perfil local para receber recomendações por aderência.</p>"

    return HTMLResponse(
        menu_template.substitute(
            source_options="\n".join(source_options),
            filter_blocked_data_checked=" checked" if settings.filter_blocked_data else "",
            blocked_data=escape("\n".join(settings.blocked_data)),
            requirements=escape("\n".join(settings.requirements)),
            preferences=escape("\n".join(settings.preferences)),
            daily_collection=daily_collection,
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
