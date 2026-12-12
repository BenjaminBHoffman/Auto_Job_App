"""Clear email and text-message verification steps without you, from your own inbox and texts.

Sources (settings.yaml -> verification.sources, tried in order; texts go first when the page says it texted you):
  imap     your inbox over IMAP, using the email_alerts login. The most reliable source.
  webmail  a Gmail tab in the agent's own browser profile. Sign in to Gmail there once.
  sms      the macOS Messages database that iPhone Text Message Forwarding fills. Needs Full Disk Access.

Guardrails, because a code typed into the wrong site can hand over an account:
  * Only on known ATS domains, and never in the browser-agent path. Unknown sites always get you instead.
  * Only messages that arrived after the request and that name this site: its domain as the email sender, or the
    ATS or company name in the text.
  * The newest message wins when one sender resends. Codes from two different senders mean you decide.
  * Messages are parsed here with regular expressions. Codes and message text are never sent to a model, never
    logged, and never stored.
"""
from __future__ import annotations

import email
import html
import imaplib
import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from email.utils import parseaddr
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlparse

log = logging.getLogger(__name__)

KNOWN_ATS = {"greenhouse.io": "Greenhouse", "lever.co": "Lever", "ashbyhq.com": "Ashby",
             "myworkdayjobs.com": "Workday", "myworkday.com": "Workday", "workday.com": "Workday",
             "icims.com": "iCIMS", "smartrecruiters.com": "SmartRecruiters", "taleo.net": "Taleo",
             "successfactors.com": "SuccessFactors", "successfactors.eu": "SuccessFactors",
             "jobvite.com": "Jobvite", "workable.com": "Workable", "bamboohr.com": "BambooHR"}
SENDS_FROM = {"Workday": {"myworkdayjobs.com", "myworkday.com", "workday.com"}}   # forms and emails use different domains
LOOKBACK_S = 180            # a code can be sent a moment before the agent sees the verification page
WEBMAIL_EVERY_S = 15        # webmail is a page load, so it's polled less often than IMAP and Messages
APPLE_EPOCH = 978307200     # 2001-01-01: the zero point of Messages timestamps (nanoseconds since then)


@dataclass
class Message:
    received_at: float
    sender: str
    text: str
    channel: str                                  # imap | webmail | sms
    links: list[str] = field(default_factory=list)


@dataclass
class Site:
    domains: set[str]
    names: set[str]


@dataclass
class Found:
    kind: str                                     # code | link | ambiguous
    value: str = ""
    channel: str = ""
    sender: str = ""


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _under(host: str, domains: set[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def site_identity(page_url: str, company: str) -> Site | None:
    """Who may send this page's code. None when the page isn't on a known ATS domain."""
    host = _host(page_url)
    domains = {d for d in KNOWN_ATS if _under(host, {d})}
    if not domains:
        return None
    names = {KNOWN_ATS[d] for d in domains}
    for name in names:
        domains |= SENDS_FROM.get(name, set())
    return Site(domains=domains, names=names | ({company} if len(company) >= 3 else set()))


# ---------- Pulling codes and links out of a message ----------

_KEYWORD = re.compile(r"(?i)\b(code|verification|verify|one[- ]time|otp|passcode|security code|pin)\b")
_CANDIDATE = re.compile(r"(?<![\w-])(\d{4,8}|(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{5,8})(?![\w-])")
_LINK_WORDS = re.compile(r"(?i)verif|confirm|activat|validat")


def extract_codes(text: str) -> list[str]:
    """Code-like tokens with a code-related word nearby, closest to such a word first."""
    text = re.sub(r"(?<![\w-])(\d{3})[ -](\d{3})(?![\w-])", r"\1\2", text)     # "482 913" and "482-913"
    keyword_spots = [m.start() for m in _KEYWORD.finditer(text)]
    scored = []
    for m in _CANDIDATE.finditer(text):
        token = m.group(1)
        if re.fullmatch(r"(19|20)\d\d", token):          # years in footers and dates
            continue
        distance = min((abs(m.start() - k) for k in keyword_spots), default=None)
        if distance is not None and distance <= 80 and token not in {t for _, t in scored}:
            scored.append((distance, token))
    return [token for _, token in sorted(scored)]


def extract_links(message: Message, site: Site) -> list[str]:
    """Verification links on the site's own domains. Links routed through email-tracking redirects don't
    qualify, since their destination can't be checked without opening them; those go to you."""
    return [u for u in message.links if _under(_host(u), site.domains) and _LINK_WORDS.search(u)]


def _names_in(text: str, names: set[str]) -> bool:
    low = text.lower()
    return any(re.search(rf"(?<!\w){re.escape(n.lower())}(?!\w)", low) for n in names)


def matches_site(message: Message, site: Site) -> bool:
    if message.channel != "sms":
        sender_domain = parseaddr(message.sender)[1].rsplit("@", 1)[-1].lower()
        if sender_domain and _under(sender_domain, site.domains):
            return True
    return _names_in(message.text, site.names)


def pick(messages: list[Message], site: Site) -> Found | None:
    candidates = []
    for m in sorted((m for m in messages if matches_site(m, site)), key=lambda m: m.received_at, reverse=True):
        if codes := extract_codes(m.text):
            candidates.append(Found("code", codes[0], m.channel, m.sender.lower()))
        elif links := extract_links(m, site):
            candidates.append(Found("link", links[0], m.channel, m.sender.lower()))
    if not candidates:
        return None
    newest = candidates[0]
    if any(c.sender != newest.sender and c.value != newest.value for c in candidates[1:]):
        return Found("ambiguous")
    return newest


# ---------- Readers ----------

def _html_to_text_and_links(markup: str) -> tuple[str, list[str]]:
    links = [html.unescape(u) for u in re.findall(r'href="([^"]+)"', markup, flags=re.I)]
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", markup, flags=re.S | re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\s+", " ", text).strip(), links


def read_imap(host: str, user: str, password: str, mailbox: str, since: float) -> list[Message]:
    out = []
    day = time.strftime("%d-%b-%Y", time.localtime(since))
    with imaplib.IMAP4_SSL(host) as imap:
        imap.login(user, password)
        imap.select(f'"{mailbox}"', readonly=True)
        _, found = imap.search(None, f'(SINCE "{day}")')
        for num in found[0].split()[-30:]:                       # the newest 30 messages from today
            _, data = imap.fetch(num, "(INTERNALDATE RFC822)")
            parsed = imaplib.Internaldate2tuple(data[0][0])
            received = time.mktime(parsed) if parsed else time.time()
            if received < since:
                continue
            msg = email.message_from_bytes(data[0][1])
            text, links = "", []
            for part in msg.walk():
                if part.get_content_type() in ("text/html", "text/plain"):
                    payload = part.get_payload(decode=True) or b""
                    body = payload.decode(part.get_content_charset() or "utf-8", "replace")
                    t, ls = _html_to_text_and_links(body) if part.get_content_type() == "text/html" else (body, [])
                    text, links = f"{text} {t}", links + ls
            out.append(Message(received, msg.get("From", ""), f"{msg.get('Subject', '')} {text}", "imap", links))
    return out


GMAIL_SEARCH = "https://mail.google.com/mail/u/0/#search/{query}"


def read_gmail_tab(context, since: float) -> list[Message]:
    """Search Gmail in a new tab of the agent's browser for mail newer than `since` and read the newest few.
    The selectors match Gmail's long-standing markup; update them if Gmail changes. Opening a message marks it read."""
    page = context.new_page()
    try:                                                         # Gmail search accepts Unix timestamps in after:
        page.goto(GMAIL_SEARCH.format(query=quote(f"after:{int(since)}")), wait_until="domcontentloaded")
        rows = page.locator("tr.zA")                             # conversation rows, newest first
        rows.first.wait_for(timeout=8000)
        out = []
        for i in range(min(rows.count(), 5)):
            rows.nth(i).click()
            body = page.locator("div.a3s").last                  # the open message's body
            body.wait_for(timeout=10000)
            sender = page.locator("span.gD").last.get_attribute("email") or ""
            links = body.locator("a[href]").evaluate_all("els => els.map(e => e.href)")
            out.append(Message(time.time() - i, sender, body.inner_text(), "webmail", links))
            page.go_back()
            rows.first.wait_for(timeout=10000)
        return out
    except Exception:                                            # not signed in, no results, or changed markup
        return []
    finally:
        page.close()


MESSAGES_DB = Path.home() / "Library" / "Messages" / "chat.db"
_warned_about_access = False


def _attributed_text(blob: bytes | None) -> str:
    """Newer macOS keeps some message text only in attributedBody, an archived NSAttributedString."""
    if not blob:
        return ""
    try:
        rest = blob.split(b"NSString", 1)[1][5:]
        length, start = (int.from_bytes(rest[1:3], "little"), 3) if rest[0] == 0x81 else (rest[0], 1)
        return rest[start:start + length].decode("utf-8", "replace")
    except IndexError:
        return blob.decode("utf-8", "ignore")                    # crude, but codes and names survive


def read_mac_messages(since: float, db: Path = MESSAGES_DB) -> list[Message]:
    """Texts received after `since`, read-only, from the Messages database on this Mac."""
    global _warned_about_access
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT m.date, h.id, m.text, m.attributedBody FROM message m "
                "LEFT JOIN handle h ON m.handle_id = h.ROWID "
                "WHERE m.is_from_me = 0 AND m.date > ? ORDER BY m.date DESC LIMIT 20",
                (int((since - APPLE_EPOCH) * 1_000_000_000),)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        if not _warned_about_access:
            log.warning("Can't read Messages. Give the app that runs the agent (Terminal, iTerm, VS Code) Full Disk "
                        "Access in System Settings > Privacy & Security > Full Disk Access, or remove 'sms' from "
                        "verification.sources.")
            _warned_about_access = True
        return []
    return [Message(d / 1_000_000_000 + APPLE_EPOCH, sender or "", text or _attributed_text(blob), "sms")
            for d, sender, text, blob in rows]


# ---------- Clearing the step ----------

def wait_for_code(readers: dict[str, Callable[[], list[Message]]], order: list[str], site: Site,
                  timeout_s: int, poll_s: float = 3) -> Found | None:
    deadline, last_webmail, seen = time.time() + timeout_s, 0.0, {}
    while time.time() < deadline and order:
        for source in list(order):
            if source == "webmail":
                if time.time() - last_webmail < WEBMAIL_EVERY_S:
                    continue
                last_webmail = time.time()
            try:
                for m in readers[source]():
                    seen[(m.channel, m.sender, m.text[:200])] = m
            except Exception as e:                               # report the failure, never the message contents
                log.warning("verification source %r failed (%s); skipping it this time", source, type(e).__name__)
                order.remove(source)
        if found := pick(list(seen.values()), site):
            return found
        time.sleep(poll_s)
    return None


CODE_FIELDS = ['input[autocomplete="one-time-code"]', 'input[name*="code" i]', 'input[id*="code" i]',
               'input[aria-label*="code" i]', 'input[placeholder*="code" i]']


def enter_code(page, code: str) -> bool:
    for selector in CODE_FIELDS:
        box = page.locator(selector).first
        if box.count() and box.is_visible():
            box.fill(code)
            box.press("Enter")
            return True
    digits = page.locator('input[maxlength="1"]')                # one box per character
    if digits.count() == len(code):
        for i, ch in enumerate(code):
            digits.nth(i).fill(ch)
        digits.last.press("Enter")
        return True
    return False


def complete_verification(page, company: str, blocker: str, settings: dict, readers: dict | None = None) -> bool:
    """Try to clear an emailed or texted verification step. False means it goes to you, exactly as before."""
    cfg = settings.get("verification") or {}
    site = site_identity(page.url, company)
    if not cfg.get("sources") or site is None:
        return False                                             # unknown site: never auto-enter a code
    since = time.time() - LOOKBACK_S
    if readers is None:
        readers = {}
        alerts = (settings.get("sources") or {}).get("email_alerts") or {}
        if "imap" in cfg["sources"] and alerts:
            import keyring
            password = keyring.get_password("jobagent:imap", alerts["user"])
            mailbox = cfg.get("imap_mailbox", "INBOX")
            readers["imap"] = lambda: read_imap(alerts["imap_host"], alerts["user"], password, mailbox, since)
        if "webmail" in cfg["sources"]:
            readers["webmail"] = lambda: read_gmail_tab(page.context, since)
        if "sms" in cfg["sources"]:
            readers["sms"] = lambda: read_mac_messages(since)
    order = [s for s in cfg["sources"] if s in readers]
    if blocker == "sms_code" and "sms" in order:
        order = ["sms"] + [s for s in order if s != "sms"]
    found = wait_for_code(readers, order, site, cfg.get("wait_seconds", 120))
    if found is None or found.kind == "ambiguous":
        return False
    log.info("verification %s found via %s", found.kind, found.channel)   # never the code itself
    if found.kind == "code" and not enter_code(page, found.value):
        return False
    if found.kind == "link":
        tab = page.context.new_page()
        tab.goto(found.value, wait_until="load")
        tab.close()
        page.reload()
    page.wait_for_timeout(2000)
    return True
