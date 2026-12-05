from html import escape

from fastapi import Request

from app.review_queue import is_openable_job_link


def accepts_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "")


def portal_links(link: str, application_link: str | None = None) -> str:
    links = []
    if is_openable_job_link(link):
        links.append(f'<a href="{escape(link)}">Abrir anúncio</a>')
    if application_link and application_link != link and is_openable_job_link(application_link):
        links.append(f'<a href="{escape(application_link)}">Abrir candidatura</a>')
    return f'<div class="actions portal-links">{"".join(links)}</div>' if links else ""


def action_notice(title: str, detail: str = "", *, warning: bool = False) -> str:
    style = "notice warning" if warning else "notice"
    explanation = f"<p>{escape(detail)}</p>" if detail else ""
    return (
        f'<div id="resultado-da-acao" class="{style}" tabindex="-1">'
        f'<p><strong>{escape(title)}</strong></p>{explanation}</div>'
    )
