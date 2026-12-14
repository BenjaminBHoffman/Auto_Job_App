"""Reports: names, the index, safe loading, and the listing (FR-E3; acceptance: reports listed and linked)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from assistant.core.actionlog import ActionLog
from assistant.core.artifacts import ArtifactNotFound, Artifacts
from tests.helpers import TempDirTestCase


class ArtifactTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
        self.folder = self.tmp / "data" / "artifacts"
        self.log = ActionLog(self.tmp / "data" / "actions.jsonl")
        self.artifacts = Artifacts(self.folder, log=self.log, clock=lambda: self.now)

    def test_reports_are_named_by_date_and_title_and_indexed_newest_first(self) -> None:
        first = self.artifacts.save("Rust async runtimes", "# Rust async runtimes\n\nTokio leads.", source="research")
        self.assertEqual(first.name, "2026-12-13-rust-async-runtimes.md")
        self.assertEqual((self.folder / first.name).read_text(), "# Rust async runtimes\n\nTokio leads.\n")
        self.assertEqual(first.link, "/artifacts/2026-12-13-rust-async-runtimes.md")
        second = self.artifacts.save("Rust async runtimes", "Again.")
        self.assertEqual(second.name, "2026-12-13-rust-async-runtimes-2.md")
        self.assertEqual([artifact.name for artifact in self.artifacts.recent()], [second.name, first.name])

    def test_names_are_plain_ascii(self) -> None:
        accented = self.artifacts.save("Zürich: café, résumé tips!?", "x")
        self.assertEqual(accented.name, "2026-12-13-zurich-cafe-resume-tips.md")
        self.assertEqual(self.artifacts.save("!!!", "x").name, "2026-12-13-report.md")
        self.assertLessEqual(len(self.artifacts.save("word " * 40, "x").name), len("2026-12-13-") + 60 + 3)

    def test_loading_refuses_anything_outside_the_folder(self) -> None:
        saved = self.artifacts.save("Notes", "hello")
        self.assertEqual(self.artifacts.load(saved.name), "hello\n")
        outside = self.tmp / "secret.md"
        outside.write_text("secret")
        (self.folder / "link.md").symlink_to(outside)
        for name in ("../secret.md", "a/b.md", "notes.txt", ".hidden.md", "", "link.md", "missing.md", "..md"):
            with self.subTest(name=name), self.assertRaises(ArtifactNotFound):
                self.artifacts.load(name)

    def test_a_missing_index_is_rebuilt_from_the_files(self) -> None:
        self.artifacts.save("First report", "# First report\nBody.")
        (self.folder / "index.json").unlink()
        self.assertEqual([artifact.title for artifact in Artifacts(self.folder).recent()], ["First report"])
        self.assertTrue((self.folder / "index.json").exists())

    def test_new_reports_since_a_time_and_the_spoken_listing(self) -> None:
        self.assertEqual(self.artifacts.describe().say, "You don't have any reports yet.")
        self.artifacts.save("Old", "x")
        self.now += timedelta(days=2)
        self.artifacts.save("New", "x")
        self.assertEqual([artifact.title for artifact in self.artifacts.since(self.now - timedelta(days=1))], ["New"])
        reply = self.artifacts.describe()
        self.assertEqual(reply.say, "You have 2 reports. The newest is New.")
        self.assertEqual(reply.show.splitlines()[0], "- [New](/artifacts/2026-12-15-new.md), Dec 15")

    def test_saving_is_logged_by_name(self) -> None:
        saved = self.artifacts.save("Notes", "hello")
        self.assertEqual([(r.action, r.details) for r in self.log.read()], [("save", {"name": saved.name})])
