from html import escape
from pathlib import Path
from string import Template

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import HTMLResponse

from app.settings import JobSource, Settings, read_settings, write_settings

router = APIRouter()
menu_template = Template(Path(__file__).with_name("settings.html").read_text(encoding="utf-8"))


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def settings_menu(request: Request) -> HTMLResponse:
    settings = read_settings(request.app.state.database_url)
    source_options = []
    for source in JobSource:
        label = escape(source.value)
        checked = " checked" if source in settings.enabled_sources else ""
        source_options.append(
            f'<label><input type="checkbox" name="enabled_sources" '
            f'value="{label}"{checked}> {label}</label>'
        )

    return HTMLResponse(
        menu_template.substitute(
            source_options="\n".join(source_options),
            blocked_data=escape("\n".join(settings.blocked_data)),
            authorized_destinations=escape("\n".join(settings.authorized_destinations)),
            requirements=escape("\n".join(settings.requirements)),
            preferences=escape("\n".join(settings.preferences)),
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.put("/api/configuracoes", status_code=status.HTTP_204_NO_CONTENT)
def save_settings(request: Request, settings: Settings) -> Response:
    write_settings(request.app.state.database_url, settings)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
