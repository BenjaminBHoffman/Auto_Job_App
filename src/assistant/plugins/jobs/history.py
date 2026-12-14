"""The job applier's history: applications, reviews, and events (FR-G2, FR-G9, FR-G12, FR-G13; spec §7.6).

Why: the applier must never apply to the same job twice, must know how many automatic submissions it made today and
to each company lately, and must know whether each site's adapter has earned trust. All of that lives here, in
SQLite (``data/jobs/agent.db``).

Guarantees:
- One row per job, keyed by its normalized company and title. URLs are stored normalized (no www, no tracking
  parameters, no trailing /apply, /application, or slash), so a posting found again with another tracking tag, or
  on its apply page, is recognized.
- A job recorded as applied (submitted, interview, assessment, rejected, offer) never goes back to the queue,
  whatever later runs find (FR-G12).
- The gate's counts come from here: automatic submissions today, applications to a company in the last 30 days, and
  an adapter's clean approvals since its last edited one. Each application keeps the time it was submitted, apart
  from the time of its latest status, so an interview arriving today doesn't count as a submission today.
- Each inbox event is recorded once per message: its reference is the primary key.
- Status changes are recorded in the action log, by job key.

Security assumptions: rows hold company, title, URL, adapter, and status; never answers or contact details.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import threading
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ...core.actionlog import ActionLog
from ...core.artifacts import slugify
from ...core.fsutil import make_private
from .gating import Counts

STATUSES = ("queued", "retry", "approved", "submitted", "skipped", "interview", "assessment", "rejected", "offer")
APPLIED = frozenset({"submitted", "interview", "assessment", "rejected", "offer"})
DONE = APPLIED | {"skipped"}
TRACKING = frozenset({
    "gclid", "fbclid", "msclkid", "gh_src", "lever-source", "lever-origin", "source", "src", "ref", "referrer", "trk",
    "trackingid", "refid", "mc_cid", "mc_eid", "_hsenc", "_hsmi", "mkt_tok",
})
_LEGAL = re.compile(r"(?:\s+(?:inc|incorporated|llc|ltd|limited|corp|corporation|co|company|gmbh|plc|sa|ag|bv))+$")


@dataclass(frozen=True)
class Application:
    job_key: str
    company: str
    title: str
    url: str
    adapter: str
    status: str
    auto: bool
    ts: str
    submitted: str | None


@dataclass(frozen=True)
class JobEvent:
    ref: str
    kind: str
    company: str
    title: str
    detail: str
    ts: str


def normalize_url(url: str) -> str:
    """The URL without www, tracking parameters, a fragment, or a trailing /apply, /application, or slash."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    netloc = f"{host}:{parts.port}" if parts.port and parts.port not in (80, 443) else host
    path = re.sub(r"/(?:apply|application)/?$", "", parts.path, flags=re.IGNORECASE).rstrip("/")
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if key.lower() not in TRACKING and not key.lower().startswith("utm_")]
    return urlunsplit(((parts.scheme or "https").lower(), netloc, path, urlencode(sorted(query)), ""))


def normalize_company(company: str) -> str:
    """Lower-case ASCII words without punctuation or a legal suffix: "Globex, Inc." becomes "globex"."""
    plain = unicodedata.normalize("NFKD", company).encode("ascii", "ignore").decode("ascii").lower()
    words = " ".join(re.sub(r"[^a-z0-9]+", " ", plain).split())
    return _LEGAL.sub("", words).strip()


def job_key(company: str, title: str) -> str:
    """A job's key, from its normalized company and title: ``globex:senior-data-engineer``."""
    return f"{slugify(normalize_company(company))}:{slugify(title)}"


class History:
    def __init__(
        self, path: Path, *, log: ActionLog | None = None, clock: Callable[[], datetime] | None = None
    ) -> None:
        self.path = Path(path)
        self._log = log
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._lock = threading.Lock()

    def record(
        self, *, company: str, title: str, url: str = "", adapter: str = "", status: str = "queued", auto: bool = False
    ) -> Application:
        """Add or update a job. An applied job keeps its applied status (FR-G12)."""
        return self._write(job_key(company, title), status, company=company, title=title,
                           url=normalize_url(url) if url else "", adapter=adapter, auto=auto)

    def set_status(self, key: str, status: str) -> Application:
        if self.get(key) is None:
            raise KeyError(f"No job with the key {key!r} is in the history.")
        return self._write(key, status)

    def get(self, key: str) -> Application | None:
        with self._lock, self._db() as db:
            row = db.execute(f"SELECT {_COLUMNS} FROM applications WHERE job_key = ?", (key,)).fetchone()
        return _application(row) if row else None

    def already_handled(self, *, company: str, title: str, url: str = "") -> bool:
        """Whether the job was applied to or skipped, found by its key or by its normalized URL (FR-G2)."""
        clean_url = normalize_url(url) if url else ""
        with self._lock, self._db() as db:
            rows = db.execute("SELECT status FROM applications WHERE job_key = ? OR (url != '' AND url = ?)",
                              (job_key(company, title), clean_url)).fetchall()
        return any(status in DONE for (status,) in rows)

    def submitted_today(self, *, auto_only: bool = True) -> int:
        today = self._clock().date()
        return sum(1 for app in self._applied() if datetime.fromisoformat(app.submitted or app.ts).date() == today
                   and (app.auto or not auto_only))

    def company_recent(self, company: str, *, days: int = 30) -> int:
        since = self._clock() - timedelta(days=days)
        prefix = f"{slugify(normalize_company(company))}:"
        return sum(1 for app in self._applied()
                   if app.job_key.startswith(prefix) and datetime.fromisoformat(app.submitted or app.ts) >= since)

    def applied_since(self, since: datetime) -> int:
        """Applications submitted since ``since``, wherever they were made (the "applications" goal metric)."""
        return sum(1 for app in self._applied() if datetime.fromisoformat(app.submitted or app.ts) >= since)

    def record_review(self, adapter: str, *, clean: bool) -> None:
        """One approval in the review screen; ``clean`` means the owner changed nothing."""
        with self._lock, self._db() as db:
            db.execute("INSERT INTO reviews (adapter, clean, ts) VALUES (?, ?, ?)",
                       (adapter, int(clean), self._now()))

    def clean_streak(self, adapter: str) -> int:
        """Clean approvals of an adapter since its last edited one; 5 make it trusted (FR-G9)."""
        with self._lock, self._db() as db:
            rows = db.execute("SELECT clean FROM reviews WHERE adapter = ? ORDER BY id DESC", (adapter,)).fetchall()
        streak = 0
        for (clean,) in rows:
            if not clean:
                break
            streak += 1
        return streak

    def counts(self, *, company: str, adapter: str) -> Counts:
        """What the submit gate needs to know about the history."""
        return Counts(self.submitted_today(), self.company_recent(company), self.clean_streak(adapter))

    def record_event(self, ref: str, kind: str, company: str, title: str, detail: str = "") -> bool:
        """Record an inbox event once; ``False`` when this message was already recorded."""
        with self._lock, self._db() as db:
            added = db.execute(
                "INSERT OR IGNORE INTO events (ref, kind, company, title, detail, ts) VALUES (?, ?, ?, ?, ?, ?)",
                (ref, kind, company, title, detail, self._now()),
            ).rowcount
        return added == 1

    def has_event(self, ref: str) -> bool:
        with self._lock, self._db() as db:
            return db.execute("SELECT 1 FROM events WHERE ref = ?", (ref,)).fetchone() is not None

    def latest_for(self, company: str) -> Application | None:
        """The most recent application to ``company`` (by normalized name), wherever it was made."""
        wanted = normalize_company(company)
        found = [app for app in self._applied() if normalize_company(app.company) == wanted]
        return max(found, key=lambda app: app.submitted or app.ts) if found else None

    def events(self, since: datetime | None = None) -> list[JobEvent]:
        with self._lock, self._db() as db:
            rows = db.execute("SELECT ref, kind, company, title, detail, ts FROM events ORDER BY ts").fetchall()
        found = [JobEvent(*row) for row in rows]
        return [event for event in found if since is None or datetime.fromisoformat(event.ts) >= since]

    def import_csv(self, text: str) -> tuple[int, int]:
        """Record applications made elsewhere from CSV with company, title, and url columns (FR-G12).

        Returns how many were recorded and how many rows were skipped for lacking a company or title.
        """
        reader = csv.DictReader(io.StringIO(text))
        recorded = skipped = 0
        for row in reader:
            fields = {(key or "").strip().lower(): (value or "").strip() for key, value in row.items()}
            if not fields.get("company") or not fields.get("title"):
                skipped += 1
                continue
            self.record(company=fields["company"], title=fields["title"], url=fields.get("url", ""),
                        adapter="elsewhere", status="submitted")
            recorded += 1
        return recorded, skipped

    def _write(self, key: str, status: str, **fields: object) -> Application:
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status!r}; use one of {', '.join(STATUSES)}.")
        now = self._now()
        with self._lock, self._db() as db:
            row = db.execute(f"SELECT {_COLUMNS} FROM applications WHERE job_key = ?", (key,)).fetchone()
            existing = _application(row) if row else None
            if existing is not None and existing.status in APPLIED and status not in APPLIED:
                return existing
            submitted = existing.submitted if existing else None
            if status in APPLIED and submitted is None:
                submitted = now
            values = {
                "company": fields.get("company") or (existing.company if existing else ""),
                "title": fields.get("title") or (existing.title if existing else ""),
                "url": fields.get("url") or (existing.url if existing else ""),
                "adapter": fields.get("adapter") or (existing.adapter if existing else ""),
                "auto": int(bool(fields.get("auto", existing.auto if existing else False))),
            }
            db.execute(
                "INSERT INTO applications (job_key, company, title, url, adapter, status, auto, ts, submitted) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(job_key) DO UPDATE SET company = excluded.company, "
                "title = excluded.title, url = excluded.url, adapter = excluded.adapter, status = excluded.status, "
                "auto = excluded.auto, ts = excluded.ts, submitted = excluded.submitted",
                (key, values["company"], values["title"], values["url"], values["adapter"], status, values["auto"],
                 now, submitted),
            )
        if self._log is not None and (existing is None or existing.status != status):
            self._log.record("jobs", "status", job=key, status=status)
        updated = self.get(key)
        assert updated is not None
        return updated

    def _applied(self) -> Iterator[Application]:
        with self._lock, self._db() as db:
            rows = db.execute(f"SELECT {_COLUMNS} FROM applications").fetchall()
        return (app for app in map(_application, rows) if app.status in APPLIED)

    def _now(self) -> str:
        return self._clock().isoformat(timespec="seconds")

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        new = not self.path.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.executescript(
                "CREATE TABLE IF NOT EXISTS applications (job_key TEXT PRIMARY KEY, company TEXT NOT NULL, "
                "title TEXT NOT NULL, url TEXT NOT NULL DEFAULT '', adapter TEXT NOT NULL DEFAULT '', "
                "status TEXT NOT NULL, auto INTEGER NOT NULL DEFAULT 0, ts TEXT NOT NULL, submitted TEXT);"
                "CREATE INDEX IF NOT EXISTS applications_url ON applications (url);"
                "CREATE TABLE IF NOT EXISTS reviews (id INTEGER PRIMARY KEY, adapter TEXT NOT NULL, "
                "clean INTEGER NOT NULL, ts TEXT NOT NULL);"
                "CREATE TABLE IF NOT EXISTS events (ref TEXT PRIMARY KEY, kind TEXT NOT NULL, company TEXT NOT NULL, "
                "title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', ts TEXT NOT NULL);"
            )
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
        if new:
            make_private(self.path)


_COLUMNS = "job_key, company, title, url, adapter, status, auto, ts, submitted"


def _application(row: tuple[object, ...]) -> Application:
    key, company, title, url, adapter, status, auto, ts, submitted = row
    return Application(str(key), str(company), str(title), str(url), str(adapter), str(status), bool(auto), str(ts),
                       str(submitted) if submitted else None)
