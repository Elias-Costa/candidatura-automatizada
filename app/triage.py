import re
from enum import StrEnum
from unicodedata import normalize


class WorkMode(StrEnum):
    REMOTE = "remoto"
    HYBRID = "híbrido"
    ON_SITE = "presencial"


REQUEST_CUE = (
    r"\b(?:não\s+)?(?:informe|envie|anexe|apresente|forneça|digite|solicitamos|pedimos|"
    r"é\s+(?:necessário|obrigatório)\s+(?:informar|enviar|anexar|apresentar))\b\s+"
    r"|\b(?:dados|documentos)\s+solicitados\s*:\s*"
)
REQUEST = re.compile(
    rf"(?P<cue>{REQUEST_CUE})(?P<items>[^.!?;\n]*?)(?={REQUEST_CUE}|[.!?;\n]|$)"
)
ITEM_START = r"(?:^|,\s*|\s+(?:e|ou)\s+)"
ITEM_PREFIX = r"(?:(?:o|a|os|as|seu|sua|seus|suas|um|uma|número|cópia|de|do|da|dos|das)\s+)*"
BLOCKED_DATA_REASON_PREFIX = "Dados bloqueados solicitados no anúncio: "


def has_remote_work_criterion(criteria: list[str]) -> bool:
    return any(" ".join(criterion.casefold().split()) == "trabalho remoto" for criterion in criteria)


def blocked_data_reason(description: str, blocked_data: list[str]) -> str | None:
    """Reconhece pedidos explícitos no texto de um anúncio."""
    requests = [
        " ".join(request["items"].split())
        for request in REQUEST.finditer(normalize("NFC", description.casefold()))
        if not request["cue"].startswith("não")
    ]
    matched_data = {}
    for label in blocked_data:
        term = normalize("NFC", " ".join(label.casefold().split()))
        if not term:
            continue
        requested_term = re.compile(rf"{ITEM_START}{ITEM_PREFIX}{re.escape(term)}(?!\w)")
        if any(requested_term.search(items) for items in requests):
            matched_data.setdefault(term, label.strip())

    if matched_data:
        return BLOCKED_DATA_REASON_PREFIX + ", ".join(matched_data.values())
    return None


def screen_job(
    description: str,
    work_mode: WorkMode | None,
    blocked_data: list[str],
    *,
    remote_required: bool,
    remote_preferred: bool,
) -> tuple[str, str | None]:
    if blocked_data and (reason := blocked_data_reason(description, blocked_data)):
        return "awaiting_review", reason

    if remote_required:
        if work_mode is None:
            return (
                "awaiting_review",
                "Trabalho remoto é obrigatório e a modalidade da vaga não foi informada.",
            )
        if work_mode != WorkMode.REMOTE:
            return (
                "discarded",
                f"Trabalho remoto é obrigatório e a vaga tem regime {work_mode.value}.",
            )
        return "ready_for_screening", "A vaga atende à condição obrigatória de trabalho remoto."

    if remote_preferred:
        if work_mode == WorkMode.REMOTE:
            return "ready_for_screening", "A vaga atende à preferência por trabalho remoto."
        return (
            "ready_for_screening",
            "A vaga segue elegível sem atender à preferência por trabalho remoto.",
        )

    return "ready_for_screening", None
