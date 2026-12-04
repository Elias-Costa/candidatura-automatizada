from fastapi import FastAPI

from app.collection import SourceJob
from app.main import create_app
from app.settings import JobSource


def read_simulated_programathor() -> list[SourceJob]:
    return [
        SourceJob(
            external_id="simulada-001",
            title="Pessoa desenvolvedora Python",
            company="Empresa Fictícia",
            description="Vaga fictícia. Para se candidatar, informe o RG.",
            link="https://vagas.example/vagas/simulada-001",
        )
    ]


def create_simulated_app() -> FastAPI:
    return create_app(source_readers={JobSource.PROGRAMATHOR: read_simulated_programathor})
