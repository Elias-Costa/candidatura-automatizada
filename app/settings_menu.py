import json
import re
from datetime import time
from html import escape
from pathlib import Path
from string import Template

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import HTMLResponse

from app.collection_schedule import read_last_daily_collection
from app.review_queue import read_review_jobs
from app.settings import JobSource, Settings, read_settings, write_settings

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
        "paused": "Pausada por limite de uso do Codex.",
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


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def settings_menu(request: Request) -> HTMLResponse:
    database_url = request.app.state.database_url
    settings = read_settings(database_url)
    source_options = []
    for source in JobSource:
        label = escape(source.value)
        checked = " checked" if source in settings.enabled_sources else ""
        source_options.append(
            f'<label><input type="checkbox" name="enabled_sources" '
            f'value="{label}"{checked}> {label}</label>'
        )

    review_items = []
    for job in read_review_jobs(database_url):
        title = escape(job.title)
        if job.link.lower().startswith(("https://", "http://")) or re.fullmatch(
            r"/(?!/)[^\s\\]+", job.link
        ):
            title = f'<a href="{escape(job.link)}">{title}</a>'
        review_items.append(
            f"<li><h3>{title}</h3><p>{escape(job.company)}</p>"
            f"<p>{escape(job.triage_reason)}</p></li>"
        )
    review_queue = (
        f'<ul class="review-list">{"".join(review_items)}</ul>'
        if review_items
        else '<p class="empty-state">Nenhuma vaga aguardando análise.</p>'
    )

    return HTMLResponse(
        menu_template.substitute(
            source_options="\n".join(source_options),
            blocked_data=escape("\n".join(settings.blocked_data)),
            authorized_destinations=escape("\n".join(settings.authorized_destinations)),
            requirements=escape("\n".join(settings.requirements)),
            preferences=escape("\n".join(settings.preferences)),
            application_answers=escape(json.dumps(
                [entry.model_dump() for entry in settings.application_answers], ensure_ascii=False
            )),
            daily_collection=_daily_collection_summary(
                database_url, request.app.state.daily_collection_time
            ),
            review_queue=review_queue,
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.put("/api/configuracoes", status_code=status.HTTP_204_NO_CONTENT)
def save_settings(request: Request, settings: Settings) -> Response:
    write_settings(request.app.state.database_url, settings)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
