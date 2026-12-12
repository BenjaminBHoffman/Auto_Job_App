"""Application history and adapter trust, kept in SQLite (data/agent.db).

Each job has one status:
    queued     waiting for you in the review queue
    retry      you answered its questions; the next run applies again with your answers
    approved   you approved it as shown; the next run submits it
    submitted  done, by the agent or by you
    skipped    you dismissed it, or the gate skipped it
"""
from __future__ import annotations

import re
import sqlite3
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SCHEMA = """
create table if not exists applications (
    job_key text primary key, company text, title text, url text,
    adapter text, status text, auto integer, ts real
);
create table if not exists reviews (adapter text, clean integer, ts real);
create index if not exists applications_status on applications (status);
"""
DONE_OR_WAITING = ("queued", "submitted", "skipped")

# Query parameters that identify a posting. Everything else (utm_*, source, ref, ...) is tracking and dropped.
_ID_PARAMS = {"gh_jid", "jk", "vjk", "jobid", "job_id", "id", "currentjobid", "jid", "req", "requisitionid"}
_APPLY_TAIL = re.compile(r"/(?:apply|application|applications/new)$", re.I)


def normalize_url(url: str) -> str:
    """One spelling per posting: no www, no tracking parameters, no trailing /apply, /application, or slash."""
    if not url:
        return ""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = _APPLY_TAIL.sub("", parts.path.rstrip("/")).rstrip("/") or "/"
    query = urlencode(sorted((k.lower(), v) for k, v in parse_qsl(parts.query) if k.lower() in _ID_PARAMS))
    return urlunsplit(("https", host, path, query, ""))
PENDING = ("retry", "approved")


class History:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def status(self, job_key: str) -> str | None:
        row = self.db.execute("select status from applications where job_key = ?", (job_key,)).fetchone()
        return row[0] if row else None

    def seen(self, job_key: str) -> bool:
        """True when discovery should leave this job alone: it's done or already waiting for you."""
        return self.status(job_key) in DONE_OR_WAITING

    def pending(self) -> list[str]:
        """Jobs you've answered or approved, which the next run picks up directly from the queue."""
        marks = ",".join("?" * len(PENDING))
        return [r[0] for r in self.db.execute(f"select job_key from applications where status in ({marks}) order by ts",
                                              PENDING)]

    def record(self, job_key: str, company: str, title: str, url: str, adapter: str, status: str,
               auto: bool = False, ts: float | None = None) -> None:
        """adapter says how: an adapter's name, "you" (recorded by you), or "email" (found in your inbox)."""
        self.db.execute("insert or replace into applications values (?, ?, ?, ?, ?, ?, ?, ?)",
                        (job_key, company, title, normalize_url(url), adapter, status, int(auto), ts or time.time()))
        self.db.commit()

    def url_seen(self, url: str, statuses: tuple[str, ...] = DONE_OR_WAITING) -> bool:
        """The same posting by its address, for when sources spell the company or title differently."""
        if not (norm := normalize_url(url)):
            return False
        marks = ",".join("?" * len(statuses))
        return self.db.execute(f"select 1 from applications where url = ? and status in ({marks}) limit 1",
                               (norm, *statuses)).fetchone() is not None

    def applied(self, days: int = 30) -> list[tuple]:
        """(when, how, company, title, url) for submitted applications, newest first."""
        return self.db.execute("select ts, adapter, company, title, url from applications where status = 'submitted' "
                               "and ts > ? order by ts desc", (time.time() - days * 86400,)).fetchall()

    def record_job(self, job, adapter: str, status: str, auto: bool = False) -> None:
        self.record(job.key, job.company, job.title, job.url, adapter, status, auto)

    def set_status(self, job_key: str, status: str) -> None:
        self.db.execute("update applications set status = ?, ts = ? where job_key = ?", (status, time.time(), job_key))
        self.db.commit()

    def company_applications_30d(self, company: str) -> int:
        return self.db.execute(
            "select count(*) from applications where lower(company) = lower(?) and status = 'submitted' and ts > ?",
            (company, time.time() - 30 * 86400)).fetchone()[0]

    def auto_submits_today(self) -> int:
        midnight = datetime.combine(date.today(), datetime.min.time()).timestamp()
        return self.db.execute("select count(*) from applications where auto = 1 and status = 'submitted' and ts >= ?",
                               (midnight,)).fetchone()[0]

    def clean_reviews(self, adapter: str) -> int:
        """Reviews you approved without changing anything the agent filled: how an adapter earns auto-submit."""
        return self.db.execute("select count(*) from reviews where adapter = ? and clean = 1", (adapter,)).fetchone()[0]

    def record_review(self, adapter: str, clean: bool) -> None:
        self.db.execute("insert into reviews values (?, ?, ?)", (adapter, int(clean), time.time()))
        self.db.commit()

    def counts(self) -> dict[str, int]:
        return dict(self.db.execute("select status, count(*) from applications group by status").fetchall())

    def recent(self, limit: int = 20) -> list[tuple]:
        return self.db.execute("select ts, status, adapter, company, title, url from applications "
                               "order by ts desc limit ?", (limit,)).fetchall()

    def trust(self) -> dict[str, int]:
        return dict(self.db.execute("select adapter, sum(clean) from reviews group by adapter").fetchall())
