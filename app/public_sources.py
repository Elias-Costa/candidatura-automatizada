import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from pydantic import HttpUrl, TypeAdapter, ValidationError

from app.collection import ExpiredListing, SourceJob
from app.settings import JobSource

application_url_validator = TypeAdapter(HttpUrl)


REMOTE_OK_FEED = "https://remoteok.com/api"
WE_WORK_REMOTELY_FEED = "https://weworkremotely.com/remote-jobs.rss"
BLOCK_TAGS = {"br", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "p", "section", "tr"}
HIDDEN_TAGS = {"script", "style"}


class SourceReadError(RuntimeError):
    pass


class _DescriptionParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden_tag: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in HIDDEN_TAGS:
            self.hidden_tag = tag
        if tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == self.hidden_tag:
            self.hidden_tag = None
        if tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.hidden_tag is None:
            self.parts.append(re.sub(r"\s+", " ", data))

    @property
    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        return "\n".join(line for line in lines if line)


def _read_feed(source: JobSource, url: str, media_type: str) -> bytes:
    request = Request(url, headers={
        "Accept": media_type,
        "User-Agent": "CandidaturaAutomatizada/1.0",
    })
    try:
        with urlopen(request, timeout=10) as response:
            return response.read()
    except HTTPError as error:
        error.close()
        raise SourceReadError(f"{source}: a consulta ao feed retornou HTTP {error.code}.") from error
    except (OSError, HTTPException) as error:
        raise SourceReadError(f"{source}: não foi possível consultar o feed.") from error


def _listing(
    external_id: str, title: str, company: str, description: str, link: str, host: str,
    application_link: str | None = None,
    expires_at: datetime | None = None,
    published_at: datetime | None = None,
) -> SourceJob:
    if not all(isinstance(value, str) and value.strip() for value in (
        external_id, title, company, description, link,
    )):
        raise ValueError("Campo obrigatório ausente no anúncio.")
    url = urlsplit(link)
    if url.scheme != "https" or url.netloc.lower() != host or not url.path.startswith("/remote-jobs/"):
        raise ValueError("Link do anúncio fora da fonte.")

    parser = _DescriptionParser()
    parser.feed(description)
    parser.close()
    text = parser.text
    if not text:
        raise ValueError("Descrição sem texto no anúncio.")
    return SourceJob(
        external_id=external_id.strip(), title=title.strip(), company=company.strip(),
        description=text, link=link, application_link=application_link, expires_at=expires_at,
        published_at=published_at,
    )


def _application_link(value: object, listing_link: str) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        application = application_url_validator.validate_python(value)
        listing = application_url_validator.validate_python(listing_link)
    except ValidationError:
        return None
    if application == listing or application.username is not None or application.password is not None:
        return None
    return str(application)


def _publication_date(value: object, parse: Callable[[str], datetime]) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        published = parse(value)
        return published.astimezone(UTC) if published.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def read_remote_ok() -> list[SourceJob]:
    payload = _read_feed(JobSource.REMOTE_OK, REMOTE_OK_FEED, "application/json")
    try:
        feed = json.loads(payload)
        if not isinstance(feed, list) or not feed or not isinstance(feed[0], dict) or "legal" not in feed[0]:
            raise ValueError("Cabeçalho do feed ausente.")
        return [
            _listing(
                job["id"], job["position"], job["company"], job["description"], job["url"], "remoteok.com",
                application_link=_application_link(job.get("apply_url"), job["url"]),
                published_at=_publication_date(job.get("date"), datetime.fromisoformat),
            )
            for job in feed[1:]
        ]
    except (KeyError, TypeError, ValueError) as error:
        raise SourceReadError("Remote OK: o feed retornou um formato inválido.") from error


def read_we_work_remotely() -> list[SourceJob | ExpiredListing]:
    payload = _read_feed(JobSource.WE_WORK_REMOTELY, WE_WORK_REMOTELY_FEED, "application/rss+xml")
    try:
        rss = ElementTree.fromstring(payload)
        channel = rss.find("channel")
        if rss.tag != "rss" or channel is None:
            raise ValueError("Canal RSS ausente.")

        now = datetime.now(UTC)
        listings = []
        for item in channel.findall("item"):
            expires_at = parsedate_to_datetime(item.findtext("expires_at", ""))
            if expires_at.tzinfo is None:
                raise ValueError("Expiração do anúncio sem fuso horário.")
            external_id = item.findtext("guid", "").strip()
            if expires_at <= now:
                if external_id:
                    listings.append(ExpiredListing(external_id=external_id, expires_at=expires_at))
                continue
            company, _, title = item.findtext("title", "").partition(": ")
            listings.append(_listing(
                external_id, title, company, item.findtext("description", ""),
                item.findtext("link", ""), "weworkremotely.com", expires_at=expires_at,
                published_at=_publication_date(item.findtext("pubDate"), parsedate_to_datetime),
            ))
        return listings
    except (ElementTree.ParseError, LookupError, ValueError) as error:
        raise SourceReadError("We Work Remotely: o feed retornou um formato inválido.") from error
