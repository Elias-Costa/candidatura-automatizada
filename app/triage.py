import re
from unicodedata import normalize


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
        return "Dados bloqueados solicitados no anúncio: " + ", ".join(matched_data.values())
    return None
