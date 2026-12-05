from base64 import b64decode
from binascii import Error as Base64Error
from io import BytesIO
from uuid import UUID, uuid4

import psycopg
from fastapi import Request
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, HttpUrl
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.profile_screening import NonEmptyText, ProfileScreening


MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PROFILE_REQUEST_BYTES = 40 * 1024 * 1024


class ProfileInputError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        self.field = field
        super().__init__(message)


class ProfileConflictError(RuntimeError):
    pass


class ResumeUpload(BaseModel):
    name: NonEmptyText = Field(max_length=255)
    data: str = Field(max_length=4 * ((MAX_PDF_BYTES + 2) // 3))


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=0)
    selection_condition: NonEmptyText
    portfolio_url: HttpUrl | None = None
    remove_resumes: list[UUID] = Field(default_factory=list)
    new_resumes: list[ResumeUpload] = Field(default_factory=list)


class ProfileResume(BaseModel):
    id: UUID
    name: NonEmptyText
    evidence: tuple[NonEmptyText, ...] = Field(min_length=1)


class CandidateProfile(BaseModel):
    revision: int
    selection_condition: NonEmptyText
    portfolio_url: HttpUrl | None
    resumes: list[ProfileResume]

    def screening(self) -> ProfileScreening | None:
        if not self.resumes:
            return None
        return ProfileScreening(
            selection_condition=self.selection_condition,
            evidence=tuple(dict.fromkeys(line for resume in self.resumes for line in resume.evidence)),
            revision=self.revision,
        )


def read_profile(database_url: str) -> CandidateProfile:
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        row = connection.execute(
            """
            SELECT revision, selection_condition, portfolio_url, resumes
            FROM candidatura.candidate_profile WHERE singleton
            """
        ).fetchone()
    return CandidateProfile.model_validate(row)


def current_screening(request: Request) -> ProfileScreening | None:
    return request.app.state.profile_screening or read_profile(request.app.state.database_url).screening()


def _extract_resume(upload: ResumeUpload) -> ProfileResume:
    name = upload.name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name.lower().endswith(".pdf"):
        raise ProfileInputError("resumes", "Selecione arquivos no formato PDF.")
    try:
        contents = b64decode(upload.data, validate=True)
    except (Base64Error, ValueError):
        raise ProfileInputError("resumes", f"Não foi possível receber o arquivo {name}.") from None
    if len(contents) > MAX_PDF_BYTES:
        raise ProfileInputError("resumes", f"O arquivo {name} excede o limite de 10 MB.")
    if not contents.startswith(b"%PDF-"):
        raise ProfileInputError("resumes", f"O arquivo {name} precisa ser um PDF válido.")
    try:
        reader = PdfReader(BytesIO(contents))
        if reader.is_encrypted:
            raise ProfileInputError("resumes", f"Envie uma cópia de {name} sem proteção por senha.")
        evidence = tuple(dict.fromkeys(
            line
            for page in reader.pages
            for raw_line in page.extract_text().splitlines()
            if (line := " ".join(raw_line.replace("\x00", "").split()))
        ))
    except ProfileInputError:
        raise
    except (PyPdfError, OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        raise ProfileInputError("resumes", f"Não foi possível abrir o arquivo {name}.") from None
    if not evidence:
        raise ProfileInputError("resumes", f"O arquivo {name} precisa conter texto selecionável.")
    return ProfileResume(id=uuid4(), name=name, evidence=evidence)


def save_profile(database_url: str, update: ProfileUpdate) -> None:
    new_resumes = [_extract_resume(upload) for upload in update.new_resumes]
    with psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row) as connection:
        row = connection.execute(
            """
            SELECT revision, selection_condition, portfolio_url, resumes
            FROM candidatura.candidate_profile WHERE singleton FOR UPDATE
            """
        ).fetchone()
        profile = CandidateProfile.model_validate(row)
        if profile.revision != update.revision:
            raise ProfileConflictError("O perfil foi alterado. Recarregue a página antes de salvar.")
        removed_ids = set(update.remove_resumes)
        resumes = [resume for resume in profile.resumes if resume.id not in removed_ids] + new_resumes
        if not resumes:
            raise ProfileInputError("resumes", "Mantenha pelo menos um currículo em PDF com texto selecionável.")

        if (
            resumes == profile.resumes
            and update.selection_condition == profile.selection_condition
            and update.portfolio_url == profile.portfolio_url
        ):
            return
        connection.execute(
            """
            UPDATE candidatura.candidate_profile
            SET revision = revision + 1, selection_condition = %s, portfolio_url = %s, resumes = %s,
                prepared_search = CASE WHEN %s THEN NULL ELSE prepared_search END
            WHERE singleton
            """,
            (
                update.selection_condition,
                str(update.portfolio_url) if update.portfolio_url else None,
                Jsonb([resume.model_dump(mode="json") for resume in resumes]),
                resumes != profile.resumes or update.selection_condition != profile.selection_condition,
            ),
        )
