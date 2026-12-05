from datetime import UTC, datetime
from html import escape

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from app.collection import SourceJob
from app.main import create_app
from app.settings import JobSource


SIMULATED_JOB_PATH = "/simulacao/vagas/simulada-001"
SIMULATED_PUBLISHED_AT = datetime.now(UTC)


def read_simulated_programathor() -> list[SourceJob]:
    return [
        SourceJob(
            external_id="simulada-001",
            title="Pessoa desenvolvedora Python",
            company="Empresa Fictícia",
            description="Vaga fictícia. Para se candidatar, informe o RG.",
            link=SIMULATED_JOB_PATH,
            published_at=SIMULATED_PUBLISHED_AT,
        )
    ]


def open_simulated_job() -> HTMLResponse:
    [job] = read_simulated_programathor()
    return HTMLResponse(
        f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(job.title)} · Portal simulado</title>
</head>
<body>
  <main>
    <p>Portal simulado</p>
    <h1>{escape(job.title)}</h1>
    <p>{escape(job.company)}</p>
    <p>{escape(job.description)}</p>
    <a href="/#vagas-para-analisar">Voltar para vagas para analisar</a>
  </main>
</body>
</html>"""
    )


def create_simulated_app() -> FastAPI:
    app = create_app(source_readers={JobSource.PROGRAMATHOR: read_simulated_programathor})
    app.add_api_route(SIMULATED_JOB_PATH, open_simulated_job, methods=["GET"], include_in_schema=False)
    return app
