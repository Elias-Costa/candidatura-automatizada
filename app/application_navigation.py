from collections.abc import Callable
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urljoin, urlsplit

import psycopg

from app.settings import JobSource, read_settings


type ApplicationRedirectReader = Callable[[str], str | None]

DEFAULT_PORTS = {"http": 80, "https": 443}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 10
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
                    return location
                if 200 <= response.status < 300:
                    return None
                raise ApplicationNavigationError(f"O portal respondeu com HTTP {response.status}.")
    except (OSError, HTTPException, ValueError) as error:
        raise ApplicationNavigationError("Não foi possível abrir a página da candidatura.") from error


def _review_reason(database_url: str, destination: str) -> str | None:
    origin = _origin(destination)
    if origin is None:
        return INVALID_DESTINATION
    settings = read_settings(database_url)
    if origin not in map(_origin, settings.authorized_destinations):
        return f"Destino de candidatura não autorizado: {origin}"
    return None


def _inspect_redirects(
    database_url: str, listing_url: str, read_redirect: ApplicationRedirectReader
) -> str | None:
    if _origin(listing_url) is None:
        raise ApplicationNavigationError("O anúncio precisa de um endereço HTTP ou HTTPS válido.")

    # A primeira leitura abre o anúncio da fonte, sem preencher ou enviar dados.
    current_url = listing_url
    for _ in range(MAX_REDIRECTS + 1):
        location = read_redirect(current_url)
        if location is None:
            return _review_reason(database_url, current_url)
        try:
            current_url = urljoin(current_url, location)
        except ValueError:
            return INVALID_DESTINATION
        if reason := _review_reason(database_url, current_url):
            return reason
    raise ApplicationNavigationError("O portal excedeu o limite de redirecionamentos.")


def check_application_destination(
    database_url: str, source: JobSource, external_id: str, read_redirect: ApplicationRedirectReader
) -> None:
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        # Serializa a verificação da vaga e preserva uma pendência já registrada.
        candidate = connection.execute(
            """
            SELECT link FROM candidatura.jobs
            WHERE source = %s AND external_id = %s AND triage_status = 'ready_for_screening'
              AND application_review_reason IS NULL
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
        if reason := _inspect_redirects(database_url, listing_url, read_redirect):
            connection.execute(
                """
                UPDATE candidatura.jobs SET application_review_reason = %s
                WHERE source = %s AND external_id = %s
                """,
                (reason, source, external_id),
            )
