from enum import StrEnum

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict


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


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled_sources: list[JobSource]
    blocked_data: list[str]
    authorized_destinations: list[str]
    requirements: list[str]
    preferences: list[str]


def read_settings(database_url: str) -> Settings:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        row = connection.execute(
            """
            SELECT enabled_sources, blocked_data, authorized_destinations,
                   requirements, preferences
            FROM candidatura.settings
            WHERE singleton
            """
        ).fetchone()

    if row is None:
        raise RuntimeError("As configurações ainda não foram inicializadas.")
    return Settings.model_validate(row)


def write_settings(database_url: str, settings: Settings) -> None:
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        result = connection.execute(
            """
            UPDATE candidatura.settings
            SET enabled_sources = %(enabled_sources)s,
                blocked_data = %(blocked_data)s,
                authorized_destinations = %(authorized_destinations)s,
                requirements = %(requirements)s,
                preferences = %(preferences)s
            WHERE singleton
            """,
            settings.model_dump(mode="json"),
        )
        if result.rowcount != 1:
            raise RuntimeError("As configurações ainda não foram inicializadas.")
