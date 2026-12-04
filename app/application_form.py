import re
from html.parser import HTMLParser
from unicodedata import normalize


class _ApplicationFormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.next_url: str | None = None
        self._in_form = False
        self._fields: list[tuple[str | None, tuple[str, ...]]] = []
        self._labels_by_id: dict[str, list[str]] = {}
        self._wrapped_labels: dict[int, str] = {}
        self._label: tuple[str | None, int, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "form":
            self._in_form = True
        elif tag == "label":
            self._label = (attributes.get("for"), len(self._fields), [])
        elif tag == "a" and self.next_url is None:
            if "next" in (attributes.get("rel") or "").lower().split():
                self.next_url = attributes.get("href")
        elif tag in {"input", "select", "textarea"} and self._in_form:
            input_type = (attributes.get("type") or "").lower()
            if "hidden" in attributes or input_type in {"hidden", "submit", "button", "reset", "image"}:
                return
            names = tuple(
                value for key in ("aria-label", "placeholder", "name", "id")
                if (value := attributes.get(key))
            )
            self._fields.append((attributes.get("id"), names))

    def handle_data(self, data: str) -> None:
        if self._label is not None:
            self._label[2].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._in_form = False
        elif tag == "label" and self._label is not None:
            field_id, field_index, chunks = self._label
            label = "".join(chunks).strip()
            if field_id:
                self._labels_by_id.setdefault(field_id, []).append(label)
            elif field_index < len(self._fields):
                self._wrapped_labels[field_index] = label
            self._label = None

    def field_labels(self) -> tuple[str, ...]:
        result = []
        for index, (field_id, names) in enumerate(self._fields):
            result.extend(names)
            if field_id is not None:
                result.extend(self._labels_by_id.get(field_id, ()))
            if index in self._wrapped_labels:
                result.append(self._wrapped_labels[index])
        return tuple(result)


def read_form_markup(html: str) -> tuple[tuple[str, ...], str | None]:
    """Extrai identificadores de campos e a navegação explícita do portal simulado."""
    parser = _ApplicationFormParser()
    parser.feed(html)
    parser.close()
    return parser.field_labels(), parser.next_url


def _words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", normalize("NFC", text.casefold())))


def blocked_form_reason(field_labels: tuple[str, ...], blocked_data: list[str]) -> str | None:
    labels = [f" {_words(label)} " for label in field_labels]
    matched = {}
    for datum in blocked_data:
        term = _words(datum)
        if term and any(f" {term} " in label for label in labels):
            matched.setdefault(term, datum.strip())

    if matched.keys() == {"cpf"}:
        return "CPF solicitado no formulário"
    if matched:
        return "Dados bloqueados solicitados no formulário: " + ", ".join(matched.values())
    return None
