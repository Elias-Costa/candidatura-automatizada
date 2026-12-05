from enum import StrEnum
from typing import Annotated
from unicodedata import normalize

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


class JobSource(StrEnum):
    LINKEDIN_JOBS = "LinkedIn Jobs"
    PROGRAMATHOR = "Programathor"
    GEEKHUNTER = "GeekHunter"
    GUPY = "Gupy"
    INDEED = "Indeed"
    APINFO = "APinfo"
    TRAMPOS = "Trampos"
    TECHJOBS = "TechJobs"
    WELLFOUND = "Wellfound"
    REMOTE_OK = "Remote OK"
    WE_WORK_REMOTELY = "We Work Remotely"
    REVELO = "Revelo"


type NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ApplicationAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: NonEmptyText
    answer: NonEmptyText


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled_sources: list[JobSource]
    authorized_destinations: list[str] = Field(default_factory=list)
    requirements: list[str]
    preferences: list[str]
    requirement_options: list[str] | None = None
    preference_options: list[str] | None = None
    application_answers: list[ApplicationAnswer] = Field(default_factory=list)

    @field_validator("application_answers")
    @classmethod
    def require_unique_questions(cls, answers: list[ApplicationAnswer]) -> list[ApplicationAnswer]:
        questions = {normalize("NFC", " ".join(entry.question.split()).casefold()) for entry in answers}
        if len(questions) != len(answers):
            raise ValueError("Cadastre uma única resposta por pergunta.")
        return answers


def read_settings(database_url: str) -> Settings:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        row = connection.execute(
            """
            SELECT enabled_sources, authorized_destinations, requirements, preferences,
                   requirement_options, preference_options, application_answers
            FROM candidatura.settings
            WHERE singleton
            """
        ).fetchone()

    if row is None:
        raise RuntimeError("As configurações ainda não foram inicializadas.")
    return Settings.model_validate(row)


def write_settings(database_url: str, settings: Settings) -> None:
    values = settings.model_dump(mode="json", exclude_unset=True)
    values.setdefault("authorized_destinations", None)
    values.setdefault("requirement_options", None)
    values.setdefault("preference_options", None)
    answers = values.get("application_answers")
    values["application_answers"] = Jsonb(answers) if answers is not None else None
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        result = connection.execute(
            """
            UPDATE candidatura.settings
            SET enabled_sources = %(enabled_sources)s,
                authorized_destinations = COALESCE(%(authorized_destinations)s, authorized_destinations),
                requirements = %(requirements)s,
                preferences = %(preferences)s,
                requirement_options = COALESCE(%(requirement_options)s, requirement_options),
                preference_options = COALESCE(%(preference_options)s, preference_options),
                application_answers = COALESCE(%(application_answers)s, application_answers)
            WHERE singleton
            """,
            values,
        )
        if result.rowcount != 1:
            raise RuntimeError("As configurações ainda não foram inicializadas.")
