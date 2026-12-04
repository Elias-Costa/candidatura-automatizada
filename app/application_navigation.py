import re
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from itertools import zip_longest
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import psycopg

from app.application_form import blocked_form_reason, question_key, read_form_markup
from app.resume_generation import ResumeVersion
from app.settings import JobSource, read_settings


@dataclass(frozen=True)
class ApplicationPage:
    redirect: str | None = None
    field_labels: tuple[str, ...] = ()
    next_url: str | None = None
    closure_reason: str | None = None
    required_questions: tuple[str | None, ...] = ()
    required_field_names: tuple[str | None, ...] = ()
    submit_action: str | None = None


@dataclass(frozen=True)
class ApplicationSubmission:
    url: str
    fields: dict[str, str]


@dataclass(frozen=True)
class _ApplicationInspection:
    review_reason: str | None = None
    closure_reason: str | None = None
    submission: ApplicationSubmission | None = None


type ApplicationRedirectReader = Callable[[str], str | None]
type ApplicationPageReader = Callable[[str], ApplicationPage]
type ApplicationSubmitter = Callable[[ApplicationSubmission, ResumeVersion], str | None]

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


def _http_endpoint(url: str) -> tuple[HTTPConnection, str]:
    parts = urlsplit(url)
    connection_class = HTTPSConnection if parts.scheme == "https" else HTTPConnection
    target = parts.path or "/"
    if parts.query:
        target = f"{target}?{parts.query}"
    return connection_class(parts.hostname, port=parts.port, timeout=5), target


def _read_http_page(url: str, *, inspect_form: bool) -> ApplicationPage:
    try:
        endpoint, target = _http_endpoint(url)
        with closing(endpoint) as connection:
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
                        form = read_form_markup(response.read().decode(encoding))
                        return ApplicationPage(
                            field_labels=form.field_labels,
                            next_url=form.next_url,
                            required_questions=tuple(question for _, question in form.required_fields),
                            required_field_names=tuple(name for name, _ in form.required_fields),
                            submit_action=form.submit_action,
                        )
                    return ApplicationPage()
                raise ApplicationNavigationError(f"O portal respondeu com HTTP {response.status}.")
    except (OSError, HTTPException, LookupError, ValueError) as error:
        raise ApplicationNavigationError("Não foi possível abrir a página da candidatura.") from error


def submit_simulated_application(submission: ApplicationSubmission, resume: ResumeVersion) -> str | None:
    """Envia o formulário multipart do portal simulado e devolve seu comprovante explícito."""
    boundary = uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        for name, value in submission.fields.items()
    ]
    resume_text = "\n".join(claim.text for claim in resume.claims) + "\n"
    parts.extend((
        f'--{boundary}\r\nContent-Disposition: form-data; name="curriculo"; filename="curriculo.txt"\r\n'
        f"Content-Type: text/plain; charset=utf-8\r\n\r\n{resume_text}\r\n",
        f"--{boundary}--\r\n",
    ))
    try:
        endpoint, target = _http_endpoint(submission.url)
        with closing(endpoint) as connection:
            connection.request(
                "POST", target, "".join(parts).encode("utf-8"),
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            with closing(connection.getresponse()) as response:
                if response.status == HTTPStatus.CREATED:
                    return response.getheader("X-Application-Receipt")
    except (OSError, HTTPException, ValueError) as error:
        raise ApplicationNavigationError("O portal não confirmou o recebimento da candidatura.") from error
    return None


def _destination_review_reason(destination: str, authorized_destinations: list[str]) -> str | None:
    origin = _origin(destination)
    if origin is None:
        return INVALID_DESTINATION
    if origin not in map(_origin, authorized_destinations):
        return f"Destino de candidatura não autorizado: {origin}"
    return None


def _inspect_application(
    database_url: str, listing_url: str, read_page: ApplicationPageReader | ApplicationRedirectReader,
    *, prepare_submission: bool,
) -> _ApplicationInspection:
    if _origin(listing_url) is None:
        raise ApplicationNavigationError("O anúncio precisa de um endereço HTTP ou HTTPS válido.")

    # A primeira leitura abre o anúncio da fonte, sem preencher ou enviar dados.
    current_url = listing_url
    inspected_labels: list[str] = []
    inspected_questions: list[tuple[str | None, str | None]] = []
    for _ in range(MAX_NAVIGATION_STEPS + 1):
        result = read_page(current_url)
        page = result if isinstance(result, ApplicationPage) else ApplicationPage(redirect=result)
        if page.closure_reason is not None:
            return _ApplicationInspection(closure_reason=page.closure_reason)
        settings = read_settings(database_url)
        location = page.redirect
        fields: dict[str, str] = {}
        submitting = False
        if location is None:
            if reason := _destination_review_reason(current_url, settings.authorized_destinations):
                return _ApplicationInspection(review_reason=reason)
            labels = page.field_labels
            questions = list(zip_longest(page.required_questions, page.required_field_names))
            if prepare_submission:
                # Todas as respostas seguem no POST final. Reaplica as configurações às telas anteriores.
                inspected_labels.extend(labels)
                inspected_questions.extend(questions)
                labels = tuple(inspected_labels)
                questions = inspected_questions
            if reason := blocked_form_reason(labels, settings.blocked_data):
                return _ApplicationInspection(review_reason=reason)
            answers = {question_key(entry.question): entry.answer for entry in settings.application_answers}
            for question, name in questions:
                if question is None:
                    return _ApplicationInspection(review_reason="Campo obrigatório sem identificação no formulário.")
                answer = answers.get(question_key(question))
                if answer is None:
                    return _ApplicationInspection(review_reason=f"Pergunta obrigatória sem resposta: {question}")
                if prepare_submission:
                    if not name or name == "curriculo" or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                        raise ApplicationNavigationError("O formulário não informou um nome de campo compatível.")
                    if fields.setdefault(name, answer) != answer:
                        raise ApplicationNavigationError("O formulário reutilizou um nome para respostas diferentes.")
            location = page.next_url
            if location is None:
                location = page.submit_action if prepare_submission else None
                if not location:
                    return _ApplicationInspection()
                submitting = True
        try:
            current_url = urljoin(current_url, location)
        except ValueError:
            return _ApplicationInspection(review_reason=INVALID_DESTINATION)
        if reason := _destination_review_reason(current_url, settings.authorized_destinations):
            return _ApplicationInspection(review_reason=reason)
        if submitting:
            return _ApplicationInspection(submission=ApplicationSubmission(current_url, fields))
    raise ApplicationNavigationError("O portal excedeu o limite de navegação.")


def check_application_destination(
    database_url: str, source: JobSource, external_id: str,
    read_redirect: ApplicationRedirectReader | ApplicationPageReader,
    *, submit_application: ApplicationSubmitter | None = None,
) -> None:
    """Confere o portal e registra a pendência, o encerramento ou a tentativa de envio."""
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        # Serializa a verificação da vaga e preserva o resultado já registrado.
        candidate = connection.execute(
            """
            SELECT link FROM candidatura.jobs
            WHERE source = %s AND external_id = %s AND triage_status = 'ready_for_screening'
              AND application_review_reason IS NULL AND application_closed_at IS NULL
              AND application_attempt_id IS NULL
            FOR UPDATE
            """,
            (source, external_id),
        ).fetchone()
        if candidate is None:
            return

        ready = connection.execute(
            """
            SELECT resume.version_id, resume.claims FROM candidatura.profile_assessments AS assessment
            JOIN candidatura.resume_versions AS resume USING (source, external_id)
            WHERE assessment.source = %s AND assessment.external_id = %s
              AND assessment.decision = 'selected' AND resume.fidelity_checked
            """,
            (source, external_id),
        ).fetchone()
        if ready is None:
            return

        [listing_url] = candidate
        inspection = _inspect_application(
            database_url, listing_url, read_redirect, prepare_submission=submit_application is not None
        )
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
        elif inspection.submission is not None and submit_application is not None:
            version_id, claims = ready
            resume = ResumeVersion(
                version_id=version_id, claims=claims, source=source,
                external_id=external_id, fidelity_checked=True,
            )
            attempt_id = uuid4()
            connection.execute(
                """
                UPDATE candidatura.jobs
                SET application_attempt_id = %s, application_resume_version_id = %s,
                    application_started_at = statement_timestamp()
                WHERE source = %s AND external_id = %s
                """,
                (attempt_id, version_id, source, external_id),
            )
            # A tentativa precisa sobreviver à perda da resposta ou à interrupção do processo.
            connection.commit()
            receipt = (submit_application(inspection.submission, resume) or "").strip()
            if not receipt:
                raise ApplicationNavigationError("O portal não confirmou o recebimento da candidatura.")
            connection.execute(
                """
                UPDATE candidatura.jobs
                SET application_confirmed_at = statement_timestamp(), application_receipt = %s
                WHERE application_attempt_id = %s
                """,
                (receipt, attempt_id),
            )
