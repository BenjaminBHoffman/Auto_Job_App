from __future__ import annotations

import sqlite3
import time

import pytest

from jobagent import codes
from jobagent.codes import Message


@pytest.mark.parametrize("text,expected", [
    ("Your Workday verification code is 482913. It expires in 10 minutes.", "482913"),
    ("482913 is your Acme verification code. Don't share it.", "482913"),
    ("Use code AB12CD to verify your email address.", "AB12CD"),
    ("Your Greenhouse security code: k3x9p2qa", "k3x9p2qa"),
    ("Your one-time passcode: 482-913", "482913"),
    ("Enter 4829 to confirm. Questions? Call (412) 555-0100. Code expires soon.", "4829"),
    ("Verification code: 771204\n\nAcme Inc, 100 Main St, Pittsburgh PA 15213, (c) 2026", "771204"),
])
def test_extract_codes(text, expected):
    assert codes.extract_codes(text)[0] == expected


def test_no_code_without_a_code_word():
    assert codes.extract_codes("Thanks for applying to Acme in 2026! Reference A1B2C3.") == []


def test_site_identity_only_for_known_ats():
    wd = codes.site_identity("https://acme.wd5.myworkdayjobs.com/en-US/careers/login", "Acme")
    assert {"myworkday.com", "myworkdayjobs.com"} <= wd.domains and {"Workday", "Acme"} <= wd.names
    assert codes.site_identity("https://careers.unknown.io/apply", "Acme") is None


def test_pick_rules():
    site = codes.site_identity("https://acme.wd5.myworkdayjobs.com/x", "Acme")
    now = time.time()
    first = Message(now - 5, "Acme <acme@myworkday.com>", "Your verification code is 111111", "imap")
    resend = Message(now - 1, "Acme <acme@myworkday.com>", "Your verification code is 222222", "imap")
    bank = Message(now - 2, "Big Bank <alerts@bigbank.com>", "Your security code is 999999", "imap")
    other = Message(now - 2, "Initech <no-reply@mail.io>", "Acme referral? Your code is 333333", "imap")
    link = Message(now, "acme@myworkday.com", "Verify your email", "imap",
                   ["https://track.example.net/c?x=1", "https://acme.wd5.myworkdayjobs.com/verify?t=abc"])
    assert codes.pick([first, resend], site).value == "222222"         # newest from one sender
    assert codes.pick([first, bank], site).value == "111111"            # the bank's code doesn't name this site
    assert codes.pick([resend, other], site).kind == "ambiguous"        # two senders: you decide
    assert codes.pick([link], site).value.endswith("/verify?t=abc")     # never the tracking redirect
    assert codes.pick([bank], site) is None


def _archived(text: str) -> bytes:
    data = text.encode()
    length = bytes([0x81]) + len(data).to_bytes(2, "little") if len(data) > 127 else bytes([len(data)])
    return b"\x04\x0bstreamtyped\x84\x84\x08NSString\x01\x94\x84\x01+" + length + data + b"\x86"


def test_reads_recent_texts_from_messages(tmp_path):
    db = tmp_path / "chat.db"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);"
                      "CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, attributedBody BLOB,"
                      " handle_id INTEGER, date INTEGER, is_from_me INTEGER);")
    ns = lambda t: int((t - codes.APPLE_EPOCH) * 1e9)  # noqa: E731
    now = time.time()
    con.execute("INSERT INTO handle VALUES (1, '+12345')")
    con.execute("INSERT INTO message VALUES (1, 'Workday code 000000', NULL, 1, ?, 0)", (ns(now - 3600),))
    con.execute("INSERT INTO message VALUES (2, NULL, ?, 1, ?, 0)",
                (_archived("Workday: your verification code is 555555"), ns(now - 10)))
    con.execute("INSERT INTO message VALUES (3, 'my code 123456', NULL, 1, ?, 1)", (ns(now - 5),))
    long_text = "Acme via Workday. " * 10 + "Your verification code is 666777"
    con.execute("INSERT INTO message VALUES (4, NULL, ?, 1, ?, 0)", (_archived(long_text), ns(now - 8)))
    con.commit()
    con.close()
    got = codes.read_mac_messages(now - 180, db=db)
    assert [m.text for m in got] == [long_text, "Workday: your verification code is 555555"]
    assert codes.read_mac_messages(now, db=tmp_path / "missing.db") == []
