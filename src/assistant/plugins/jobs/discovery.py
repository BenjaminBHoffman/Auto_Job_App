"""Discovery: postings from the public job-board feeds and GitHub job lists (FR-G1).

Why: the applier needs a steady supply of real postings, from sources that are public and stable: the employers' own
boards on Greenhouse, Lever, and Ashby, and the SimplifyJobs New-Grad-Positions list. Job-alert emails and the
Hacker News thread arrive as free text, and become postings only through the scoring model; they join later.

Guarantees:
- Only public, unauthenticated feeds are read: Greenhouse's Job Board API, Lever's Postings API (its global and EU
  hosts), Ashby's Posting API, and SimplifyJobs' ``listings.json``. Nothing is scraped and no account is used. Every
  request has a 20 s timeout.
- One failing source never stops the others (NFR-7.2): each board or list that fails is reported by name, and the
  rest are used. Sources are read in parallel (at most 4 at once).
- Unlisted and inactive postings are skipped. Duplicates (same company and title) are kept once.
- Descriptions are plain text, at most 8,000 characters, scrubbed of secrets (NFR-1.3), because they go to the
  scoring model, as untrusted data.
- The watchlist grows by itself: a posting from any source whose link is on a Greenhouse, Lever, or Ashby board adds
  that board. The watchlist is written atomically.

Security assumptions: feed content is untrusted data, never instructions.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from ...core import net
from ...core.fsutil import read_json, write_json
from ...core.redact import scrub
from .history import job_key, normalize_url

TIMEOUT = 20.0
MAX_DESCRIPTION = 8000
API = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{token}?mode=json",
    "lever-eu": "https://api.eu.lever.co/v0/postings/{token}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{token}",
}
SIMPLIFY_URL = "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"
_BOARD_HOSTS = {
    "boards.greenhouse.io": ("greenhouse", ""), "job-boards.greenhouse.io": ("greenhouse", ""),
    "jobs.lever.co": ("lever", ""), "jobs.eu.lever.co": ("lever", "eu"), "jobs.ashbyhq.com": ("ashby", ""),
}
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_BLOCK_TAGS = frozenset({"p", "div", "li", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "section"})

Fetch = Callable[[str], Any]


class FeedError(Exception):
    """A source couldn't be read. The message names it and says why."""


@dataclass(frozen=True)
class Job:
    company: str
    title: str
    url: str
    location: str = ""
    source: str = ""
    posted: str = ""
    remote: bool | None = None
    description: str = ""

    @property
    def key(self) -> str:
        return job_key(self.company, self.title)


@dataclass(frozen=True)
class Board:
    platform: str
    token: str
    company: str = ""
    region: str = ""

    @property
    def id(self) -> str:
        return f"{self.platform}:{self.token}" + (f":{self.region}" if self.region else "")

    @property
    def display_name(self) -> str:
        return self.company or " ".join(word.capitalize() for word in re.split(r"[-_.]+", self.token) if word)


@dataclass(frozen=True)
class Discovery:
    jobs: list[Job]
    problems: list[str]
    boards_added: int


def board_from_url(url: str) -> Board | None:
    """The Greenhouse, Lever, or Ashby board a link points to, or ``None``."""
    parts = urlsplit(url.strip())
    found = _BOARD_HOSTS.get((parts.hostname or "").lower())
    if found is None:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    token = segments[0] if segments else ""
    if token == "embed":
        token = (parse_qs(parts.query).get("for") or [""])[0]
    return Board(found[0], token, region=found[1]) if _TOKEN.fullmatch(token) else None


class Watchlist:
    """The boards to read on every run (``data/jobs/watchlist.json``)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def boards(self) -> list[Board]:
        return [Board(**entry) for entry in read_json(self.path, {"boards": []}).get("boards", [])]

    def merge(self, boards: Iterable[Board]) -> int:
        """Add boards not already listed; returns how many were added."""
        current = self.boards()
        known = {board.id for board in current}
        added = [board for board in _unique(boards) if board.id not in known]
        if added:
            write_json(self.path, {"boards": [asdict(board) for board in current + added]})
        return len(added)


def get_json(url: str, *, timeout: float = TIMEOUT) -> Any:
    """GET a public JSON feed; raises ``FeedError`` with a plain reason."""
    try:
        response = net.request("GET", url, timeout=timeout,
                               headers={"Accept": "application/json", "User-Agent": "assistant-job-search/1"})
    except net.NetError as exc:
        raise FeedError(f"{url} couldn't be reached: {exc}") from exc
    if response.status == 404:
        raise FeedError(f"{url} says there's no such board (404). Check the name in the watchlist.")
    if response.status != 200:
        raise FeedError(f"{url} answered {response.status}.")
    try:
        return response.json()
    except ValueError as exc:
        raise FeedError(f"{url} didn't send JSON.") from exc


def fetch_board(board: Board, *, fetch: Fetch = get_json, api: dict[str, str] = API) -> list[Job]:
    template = api["lever-eu" if board.platform == "lever" and board.region == "eu" else board.platform]
    data = fetch(template.format(token=quote(board.token, safe="")))
    parse = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby}[board.platform]
    return parse(data, board)


def parse_greenhouse(data: Any, board: Board) -> list[Job]:
    jobs = []
    for item in _items(data, "jobs", board.id):
        location = str((item.get("location") or {}).get("name") or "")
        title = str(item.get("title") or "")
        jobs.append(_job(
            company=str(item.get("company_name") or board.display_name), title=title, url=item.get("absolute_url"),
            location=location, source=board.id, posted=str(item.get("first_published") or item.get("updated_at") or ""),
            remote=True if "remote" in f"{location} {title}".lower() else None,
            description=html_to_text(html.unescape(str(item.get("content") or ""))),
        ))
    return [job for job in jobs if job is not None]


def parse_lever(data: Any, board: Board) -> list[Job]:
    if isinstance(data, dict):
        raise FeedError(f"{board.id} sent {data.get('error') or 'an error'} instead of postings.")
    workplace = {"remote": True, "on-site": False, "onsite": False, "hybrid": False}
    jobs = []
    for item in _items(data, None, board.id):
        categories = item.get("categories") or {}
        created = item.get("createdAt")
        posted = ""
        if isinstance(created, int | float):
            posted = datetime.fromtimestamp(created / 1000, UTC).date().isoformat()
        jobs.append(_job(
            company=board.display_name, title=str(item.get("text") or ""), url=item.get("hostedUrl"),
            location=str(categories.get("location") or ""), source=board.id, posted=posted,
            remote=workplace.get(str(item.get("workplaceType") or "").lower()),
            description=" ".join(str(item.get(key) or "") for key in ("descriptionPlain", "additionalPlain")),
        ))
    return [job for job in jobs if job is not None]


def parse_ashby(data: Any, board: Board) -> list[Job]:
    jobs = []
    for item in _items(data, "jobs", board.id):
        if item.get("isListed") is False:
            continue
        remote = item.get("isRemote")
        jobs.append(_job(
            company=board.display_name, title=str(item.get("title") or ""), url=item.get("jobUrl"),
            location=str(item.get("location") or ""), source=board.id, posted=str(item.get("publishedAt") or ""),
            remote=remote if isinstance(remote, bool) else None, description=str(item.get("descriptionPlain") or ""),
        ))
    return [job for job in jobs if job is not None]


def parse_simplify(data: Any) -> list[Job]:
    jobs = []
    for item in _items(data, None, "github:simplify"):
        if not item.get("active") or not item.get("is_visible"):
            continue
        posted = item.get("date_posted")
        jobs.append(_job(
            company=str(item.get("company_name") or ""), title=str(item.get("title") or ""), url=item.get("url"),
            location="; ".join(str(place) for place in item.get("locations") or []), source="github:simplify",
            posted=datetime.fromtimestamp(posted, UTC).date().isoformat() if isinstance(posted, int | float) else "",
        ))
    return [job for job in jobs if job is not None]


def discover(
    watchlist: Watchlist,
    *,
    simplify_url: str | None = SIMPLIFY_URL,
    fetch: Fetch = get_json,
    api: dict[str, str] = API,
    workers: int = 4,
) -> Discovery:
    """Read every source, keep each job once, and add the boards that postings link to."""
    sources: list[tuple[str, Callable[[], list[Job]]]] = [
        (board.id, lambda board=board: fetch_board(board, fetch=fetch, api=api)) for board in watchlist.boards()
    ]
    if simplify_url:
        sources.append(("github:simplify", lambda: parse_simplify(fetch(simplify_url))))
    found: list[Job] = []
    problems: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(sources)))) as pool:
        futures = [(name, pool.submit(read)) for name, read in sources]
        for name, future in futures:
            try:
                found.extend(future.result())
            except FeedError as exc:
                problems.append(f"{name}: {exc}")
            except Exception as exc:
                problems.append(f"{name}: couldn't be read ({type(exc).__name__}).")
    unique: dict[str, Job] = {}
    for job in found:
        unique.setdefault(job.key, job)
    linked = []
    for job in unique.values():
        board = board_from_url(job.url)
        if board is not None:
            linked.append(Board(board.platform, board.token, company=job.company, region=board.region))
    return Discovery(list(unique.values()), problems, watchlist.merge(linked))


def html_to_text(markup: str) -> str:
    """Readable text from a posting's HTML: tags dropped, blocks on their own lines, scripts and styles removed."""
    parser = _TextParser()
    parser.feed(markup)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def _items(data: Any, key: str | None, source: str) -> list[dict[str, Any]]:
    items = data.get(key) if key and isinstance(data, dict) else data
    if not isinstance(items, list):
        raise FeedError(f"{source} sent data in a shape this assistant doesn't recognize.")
    return [item for item in items if isinstance(item, dict)]


def _job(*, company: str, title: str, url: Any, description: str = "", **fields: Any) -> Job | None:
    has_link = isinstance(url, str) and url.startswith(("https://", "http://"))
    if not company.strip() or not title.strip() or not has_link:
        return None
    text = scrub(description.strip())[:MAX_DESCRIPTION]
    clean_title = " ".join(title.split())
    return Job(company=company.strip(), title=clean_title, url=normalize_url(url), description=text, **fields)


def _unique(boards: Iterable[Board]) -> list[Board]:
    seen: dict[str, Board] = {}
    for board in boards:
        seen.setdefault(board.id, board)
    return list(seen.values())
