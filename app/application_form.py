import re
from dataclasses import dataclass
from html.parser import HTMLParser
from unicodedata import normalize


@dataclass(frozen=True)
class _FormField:
    field_id: str | None
    name: str | None
    names: tuple[str, ...]
    requires_answer: bool


@dataclass(frozen=True)
class FormMarkup:
    field_labels: tuple[str, ...]
    required_fields: tuple[tuple[str | None, str | None], ...]
    next_url: str | None
    submit_action: str | None


class _ApplicationFormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.next_url: str | None = None
        self._form_count = 0
        self._submit_action: str | None = None
        self._uploads: list[str | None] = []
        self._in_form = False
        self._fields: list[_FormField] = []
        self._labels_by_id: dict[str, list[str]] = {}
        self._wrapped_labels: dict[int, str] = {}
        self._label: tuple[str | None, int, list[str]] | None = None
        self._inside_field_content = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "form":
            self._in_form = True
            self._form_count += 1
            if (
                (attributes.get("method") or "").lower() == "post"
                and (attributes.get("enctype") or "").lower() == "multipart/form-data"
            ):
                self._submit_action = attributes.get("action")
        elif tag == "label":
            self._label = (attributes.get("for"), len(self._fields), [])
        elif tag == "a" and self.next_url is None:
            if "next" in (attributes.get("rel") or "").lower().split():
                self.next_url = attributes.get("href")
        elif tag in {"input", "select", "textarea"} and self._in_form:
            self._inside_field_content = tag != "input"
            input_type = (attributes.get("type") or "").lower()
            if "hidden" in attributes or input_type in {"hidden", "submit", "button", "reset", "image"}:
                return
            name = attributes.get("name")
            if input_type == "file" and "disabled" not in attributes:
                self._uploads.append(name)
            names = tuple(
                value for key in ("aria-label", "placeholder", "name", "id")
                if (value := attributes.get(key))
            )
            requires_answer = (
                input_type != "file"
                and "disabled" not in attributes
                and "readonly" not in attributes
                and ("required" in attributes or (attributes.get("aria-required") or "").lower() == "true")
            )
            self._fields.append(_FormField(attributes.get("id"), name, names, requires_answer))

    def handle_data(self, data: str) -> None:
        if self._label is not None and not self._inside_field_content:
            self._label[2].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._in_form = False
            self._inside_field_content = False
        elif tag in {"select", "textarea"}:
            self._inside_field_content = False
        elif tag == "label" and self._label is not None:
            field_id, field_index, chunks = self._label
            label = "".join(chunks).strip()
            if field_id:
                self._labels_by_id.setdefault(field_id, []).append(label)
            elif field_index < len(self._fields):
                self._wrapped_labels[field_index] = label
            self._label = None

    def inspect(self) -> FormMarkup:
        field_labels = []
        required_fields = []
        for index, field in enumerate(self._fields):
            labels = []
            if field.field_id is not None:
                labels.extend(self._labels_by_id.get(field.field_id, ()))
            if index in self._wrapped_labels:
                labels.append(self._wrapped_labels[index])
            field_labels.extend(field.names)
            field_labels.extend(labels)
            if field.requires_answer:
                question = next(
                    (label for text in (*labels, *field.names) if (label := text.strip())), None
                )
                required_fields.append((field.name, question))
        submit_action = None
        if self._form_count == 1 and self._uploads == ["curriculo"]:
            submit_action = self._submit_action
        return FormMarkup(tuple(field_labels), tuple(required_fields), self.next_url, submit_action)


def read_form_markup(html: str) -> FormMarkup:
    """Extrai os campos, as perguntas obrigatórias e a navegação do portal simulado."""
    parser = _ApplicationFormParser()
    parser.feed(html)
    parser.close()
    return parser.inspect()


def question_key(question: str) -> str:
    return normalize("NFC", " ".join(question.split()).casefold())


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
