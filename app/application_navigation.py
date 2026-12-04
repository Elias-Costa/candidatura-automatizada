from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urljoin, urlsplit

import psycopg

from app.application_form import blocked_form_reason, question_key, read_form_markup
from app.settings import JobSource, read_settings


@dataclass(frozen=True)
class ApplicationPage:
    redirect: str | None = None
    field_labels: tuple[str, ...] = ()
    next_url: str | None = None
    closure_reason: str | None = None
    required_questions: tuple[str | None, ...] = ()


@dataclass(frozen=True)
class _ApplicationInspection:
    review_reason: str | None = None
    closure_reason: str | None = None


type ApplicationRedirectReader = Callable[[str], str | None]
type ApplicationPageReader = Callable[[str], ApplicationPage]

DEFAULT_PORTS = {"http": 80, "https": 443}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_NAVIGATION_STEPS = 10
INVALID_DESTINATION = "O redirecionamento não informou um destino HTTP ou HTTPS válido."


class ApplicationNavigationError(RuntimeError):
    pass


def _origin(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        hostname, port = parts.hostname, parts.port
        if parts.scheme not in DEFAULT_PORTS or not hostname or parts.username is not None:
            return None
        host = f"[{hostname}]" if ":" in hostname else hostname.encode("idna").decode("ascii")
    except ValueError:
        return None

    authority = host if port in (None, DEFAULT_PORTS[parts.scheme]) else f"{host}:{port}"
    return f"{parts.scheme}://{authority}"


def read_http_redirect(url: str) -> str | None:
    """Lê uma página com GET e devolve o Location sem segui-lo."""
    return _read_http_page(url, inspect_form=False).redirect


def read_http_application_page(url: str) -> ApplicationPage:
    """Lê a tela com GET, sem seguir redirecionamentos ou ações do formulário."""
    return _read_http_page(url, inspect_form=True)


def _read_http_page(url: str, *, inspect_form: bool) -> ApplicationPage:
    parts = urlsplit(url)
    connection_class = HTTPSConnection if parts.scheme == "https" else HTTPConnection
    target = parts.path or "/"
    if parts.query:
        target = f"{target}?{parts.query}"

    try:
        with closing(connection_class(parts.hostname, port=parts.port, timeout=5)) as connection:
            connection.request("GET", target)
            with closing(connection.getresponse()) as response:
                if response.status in REDIRECT_STATUSES and (location := response.getheader("Location")):
                    return ApplicationPage(redirect=location)
                # O portal simulado sinaliza o encerramento explicitamente.
                if (
                    inspect_form and response.status == HTTPStatus.GONE
                    and response.getheader("X-Job-Status") == "closed"
                ):
                    return ApplicationPage(
                        closure_reason="Vaga encerrada pelo portal (HTTP 410, X-Job-Status: closed)."
                    )
                if 200 <= response.status < 300:
                    if inspect_form and response.headers.get_content_type() == "text/html":
                        encoding = response.headers.get_content_charset() or "utf-8"
                        field_labels, required_questions, next_url = read_form_markup(
                            response.read().decode(encoding)
                        )
                        return ApplicationPage(
                            field_labels=field_labels, next_url=next_url, required_questions=required_questions
                        )
                    return ApplicationPage()
                raise ApplicationNavigationError(f"O portal respondeu com HTTP {response.status}.")
    except (OSError, HTTPException, LookupError, ValueError) as error:
        raise ApplicationNavigationError("Não foi possível abrir a página da candidatura.") from error


def _destination_review_reason(destination: str, authorized_destinations: list[str]) -> str | None:
    origin = _origin(destination)
    if origin is None:
        return INVALID_DESTINATION
    if origin not in map(_origin, authorized_destinations):
        return f"Destino de candidatura não autorizado: {origin}"
    return None


def _inspect_application(
    database_url: str, listing_url: str, read_page: ApplicationPageReader | ApplicationRedirectReader
) -> _ApplicationInspection:
    if _origin(listing_url) is None:
        raise ApplicationNavigationError("O anúncio precisa de um endereço HTTP ou HTTPS válido.")

    # A primeira leitura abre o anúncio da fonte, sem preencher ou enviar dados.
    current_url = listing_url
    for _ in range(MAX_NAVIGATION_STEPS + 1):
        result = read_page(current_url)
        page = result if isinstance(result, ApplicationPage) else ApplicationPage(redirect=result)
        if page.closure_reason is not None:
            return _ApplicationInspection(closure_reason=page.closure_reason)
        settings = read_settings(database_url)
        location = page.redirect
        if location is None:
            if reason := _destination_review_reason(current_url, settings.authorized_destinations):
                return _ApplicationInspection(review_reason=reason)
            if reason := blocked_form_reason(page.field_labels, settings.blocked_data):
                return _ApplicationInspection(review_reason=reason)
            answered_questions = {question_key(entry.question) for entry in settings.application_answers}
            for question in page.required_questions:
                if question is None:
                    return _ApplicationInspection(review_reason="Campo obrigatório sem identificação no formulário.")
                if question_key(question) not in answered_questions:
                    return _ApplicationInspection(review_reason=f"Pergunta obrigatória sem resposta: {question}")
            location = page.next_url
            if location is None:
                return _ApplicationInspection()
        try:
            current_url = urljoin(current_url, location)
        except ValueError:
            return _ApplicationInspection(review_reason=INVALID_DESTINATION)
        if reason := _destination_review_reason(current_url, settings.authorized_destinations):
            return _ApplicationInspection(review_reason=reason)
    raise ApplicationNavigationError("O portal excedeu o limite de navegação.")


def check_application_destination(
    database_url: str, source: JobSource, external_id: str,
    read_redirect: ApplicationRedirectReader | ApplicationPageReader,
) -> None:
    """Confere o portal e registra um encerramento ou a primeira pendência da vaga."""
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        # Serializa a verificação da vaga e preserva o resultado já registrado.
        candidate = connection.execute(
            """
            SELECT link FROM candidatura.jobs
            WHERE source = %s AND external_id = %s AND triage_status = 'ready_for_screening'
              AND application_review_reason IS NULL AND application_closed_at IS NULL
            FOR UPDATE
            """,
            (source, external_id),
        ).fetchone()
        if candidate is None:
            return

        ready = connection.execute(
            """
            SELECT 1 FROM candidatura.profile_assessments AS assessment
            JOIN candidatura.resume_versions AS resume USING (source, external_id)
            WHERE assessment.source = %s AND assessment.external_id = %s
              AND assessment.decision = 'selected' AND resume.fidelity_checked
            """,
            (source, external_id),
        ).fetchone()
        if ready is None:
            return

        [listing_url] = candidate
        inspection = _inspect_application(database_url, listing_url, read_redirect)
        if inspection.closure_reason is not None:
            connection.execute(
                """
                UPDATE candidatura.jobs
                SET application_closed_at = statement_timestamp(), application_closed_reason = %s
                WHERE source = %s AND external_id = %s
                """,
                (inspection.closure_reason, source, external_id),
            )
        elif inspection.review_reason is not None:
            connection.execute(
                """
                UPDATE candidatura.jobs SET application_review_reason = %s
                WHERE source = %s AND external_id = %s
                """,
                (inspection.review_reason, source, external_id),
            )
