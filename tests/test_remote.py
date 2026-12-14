"""Remote access: pairing, device keys, bearer keys, the allow-list, and the tailnet name (FR-D2 to FR-D6)."""

from __future__ import annotations

import hashlib
import hmac
import json
import stat
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from assistant.core.actionlog import ActionLog
from assistant.core.remote import (
    Devices,
    PairingError,
    RemoteError,
    device_cookie,
    key_from_authorization,
    key_from_cookie,
    login_allowed,
    tailscale_hostname,
)
from tests.helpers import TempDirTestCase, write_fake_cli


class DevicesTestCase(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
        self.log = ActionLog(self.tmp / "data" / "actions.jsonl")
        self.devices = Devices(self.tmp / "data" / "devices.json", self.tmp / "data" / "pairing.json", log=self.log,
                               clock=lambda: self.now)


class PairingTests(DevicesTestCase):
    def test_codes_look_like_abcd_efgh_without_look_alikes(self) -> None:
        for _ in range(50):
            code = self.devices.start_pairing()
            self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
            self.assertFalse(set(code) & set("01OILU"))

    def test_the_code_gives_a_working_key_once(self) -> None:
        code = self.devices.start_pairing()
        key = self.devices.redeem(code.lower().replace("-", " "), "iPhone")
        device = self.devices.check(key)
        self.assertEqual((device.name, device.kind) if device else None, ("iPhone", "paired"))
        with self.assertRaises(PairingError):
            self.devices.redeem(code, "iPad")

    def test_wrong_codes_count_down_and_then_cancel_the_code(self) -> None:
        code = self.devices.start_pairing()
        for left in ("4 tries", "3 tries", "2 tries", "1 try"):
            with self.subTest(left=left), self.assertRaises(PairingError) as caught:
                self.devices.redeem("WRONG-CODE", "iPhone")
            self.assertIn(f"{left} left", str(caught.exception))
        with self.assertRaises(PairingError) as caught:
            self.devices.redeem("WRONG-CODE", "iPhone")
        self.assertIn("cancelled", str(caught.exception))
        with self.assertRaises(PairingError):
            self.devices.redeem(code, "iPhone")

    def test_codes_expire_after_ten_minutes(self) -> None:
        code = self.devices.start_pairing()
        self.now += timedelta(minutes=10)
        with self.assertRaises(PairingError) as caught:
            self.devices.redeem(code, "iPhone")
        self.assertIn("expired", str(caught.exception))

    def test_a_bad_device_name_does_not_use_up_a_try_and_a_new_code_replaces_the_old(self) -> None:
        old = self.devices.start_pairing()
        with self.assertRaises(RemoteError):
            self.devices.redeem(old, "bad/name")
        new = self.devices.start_pairing()
        if new != old:
            with self.assertRaises(PairingError):
                self.devices.redeem(old, "iPhone")
        self.assertIsNotNone(self.devices.check(self.devices.redeem(new, "iPhone")))

    def test_secrets_are_kept_only_as_hashes_in_private_files(self) -> None:
        code = self.devices.start_pairing()
        self.assertNotIn(code.replace("-", ""), self.devices.pairing_path.read_text())
        self.assertEqual(stat.S_IMODE(self.devices.pairing_path.stat().st_mode), 0o600)
        key = self.devices.redeem(code, "iPhone")
        stored = self.devices.devices_path.read_text()
        self.assertNotIn(key, stored)
        self.assertIn(hashlib.sha256(key.encode()).hexdigest(), stored)
        self.assertEqual(stat.S_IMODE(self.devices.devices_path.stat().st_mode), 0o600)
        self.assertNotIn(key, self.log.path.read_text())
        self.assertIn('"device": "iPhone"', self.log.path.read_text())


class DeviceTests(DevicesTestCase):
    def test_bearer_keys_for_siri_and_scripts(self) -> None:
        key = self.devices.add("Siri Shortcut")
        device = self.devices.check(key)
        self.assertEqual(device.kind if device else None, "bearer")
        self.assertEqual([d.name for d in self.devices.list()], ["Siri Shortcut"])
        for name in ("siri shortcut", "", "x" * 41, "a/b"):
            with self.subTest(name=name), self.assertRaises(RemoteError):
                self.devices.add(name)

    def test_removing_a_device_revokes_its_key_at_once(self) -> None:
        key = self.devices.add("iPhone")
        self.assertTrue(self.devices.remove("iphone"))
        self.assertIsNone(self.devices.check(key))
        self.assertFalse(self.devices.remove("iPhone"))

    def test_unknown_or_empty_keys_fail(self) -> None:
        self.devices.add("iPhone")
        for key in (None, "", "not-a-key"):
            with self.subTest(key=key):
                self.assertIsNone(self.devices.check(key))

    def test_every_stored_hash_is_compared_in_constant_time(self) -> None:
        self.devices.add("Mac")
        self.devices.add("PC")
        key = self.devices.add("iPhone")
        with mock.patch("assistant.core.remote.hmac.compare_digest", wraps=hmac.compare_digest) as compare:
            device = self.devices.check(key)
        self.assertEqual((device.name if device else None, compare.call_count), ("iPhone", 3))

    def test_last_seen_is_written_at_most_hourly(self) -> None:
        key = self.devices.add("iPhone")
        self.devices.check(key)
        first = self.devices.list()[0].last_seen
        self.now += timedelta(minutes=30)
        self.devices.check(key)
        self.assertEqual(self.devices.list()[0].last_seen, first)
        self.now += timedelta(minutes=31)
        self.devices.check(key)
        self.assertNotEqual(self.devices.list()[0].last_seen, first)


class HeaderTests(unittest.TestCase):
    def test_the_device_cookie_is_secure_http_only_strict_for_a_year(self) -> None:
        self.assertEqual(device_cookie("abc"),
                         "assistant_device=abc; Path=/; Max-Age=31536000; Secure; HttpOnly; SameSite=Strict")

    def test_keys_come_from_the_cookie_or_a_bearer_header(self) -> None:
        self.assertEqual(key_from_cookie("theme=dark; assistant_device=abc-123_XYZ"), "abc-123_XYZ")
        for header in (None, "theme=dark", ""):
            self.assertIsNone(key_from_cookie(header))
        self.assertEqual(key_from_authorization("Bearer abc"), "abc")
        self.assertEqual(key_from_authorization("bearer   abc "), "abc")
        for header in ("Basic abc", "Bearer", None):
            self.assertIsNone(key_from_authorization(header))

    def test_the_account_allow_list(self) -> None:
        self.assertTrue(login_allowed(None, []))
        self.assertTrue(login_allowed("someone@example.com", [" "]))
        allowed = ["Owner@Example.com"]
        self.assertTrue(login_allowed("owner@example.com", allowed))
        self.assertTrue(login_allowed("=?utf-8?q?owner=40example.com?=", allowed))
        for header in ("guest@example.com", None, ""):
            with self.subTest(header=header):
                self.assertFalse(login_allowed(header, allowed))


class TailscaleTests(TempDirTestCase):
    def fake(self, payload: str) -> str:
        return str(write_fake_cli(self.tmp, "tailscale", f"import sys\nsys.stdout.write({payload!r})\n"))

    def test_reads_this_macs_magicdns_name(self) -> None:
        status = {"BackendState": "Running", "Self": {"DNSName": "Mac.tail1234.ts.net."},
                  "CurrentTailnet": {"Name": "owner@example.com", "MagicDNSSuffix": "tail1234.ts.net",
                                     "MagicDNSEnabled": True}}
        self.assertEqual(tailscale_hostname(binary=self.fake(json.dumps(status))), "mac.tail1234.ts.net")

    def test_each_failure_says_what_to_do(self) -> None:
        running = {"BackendState": "Running", "Self": {"DNSName": "mac.tail1234.ts.net."}}
        cases = [
            (json.dumps({"BackendState": "NeedsLogin"}), "sign in"),
            (json.dumps({"BackendState": "Stopped"}), "connect it"),
            (json.dumps({**running, "CurrentTailnet": {"MagicDNSEnabled": False}}), "MagicDNS"),
            (json.dumps({"BackendState": "Running", "Self": {"DNSName": ""}}), "MagicDNS"),
            ("not json", "couldn't be read"),
        ]
        for payload, hint in cases:
            with self.subTest(hint=hint), self.assertRaises(RemoteError) as caught:
                tailscale_hostname(binary=self.fake(payload))
            self.assertIn(hint, str(caught.exception))
        with self.assertRaises(RemoteError):
            tailscale_hostname(binary=str(self.tmp / "no-tailscale-here"))
