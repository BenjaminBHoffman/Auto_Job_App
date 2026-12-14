"""Memory: notes, recall, and the editable memory.md (FR-C1, FR-C2, FR-C3)."""

from __future__ import annotations

import sqlite3
import stat

from assistant.core.actionlog import ActionLog
from assistant.core.memory import Memory, NoteError, tokens
from tests.helpers import TempDirTestCase


class MemoryTests(TempDirTestCase):
    def make(self, log: ActionLog | None = None) -> Memory:
        return Memory(self.tmp / "data" / "memory.db", self.tmp / "config" / "memory.md", log=log)

    def texts(self, memory: Memory) -> list[str]:
        return [note.text for note in memory.all()]

    def test_add_list_and_forget_are_mirrored_to_the_file(self) -> None:
        memory = self.make()
        first = memory.add("I only want remote roles")
        memory.add("  Prefer   data engineering  ")
        self.assertEqual(self.texts(memory), ["I only want remote roles", "Prefer data engineering"])
        content = memory.md_path.read_text()
        self.assertTrue(content.startswith("<!--"))
        self.assertIn("- I only want remote roles\n- Prefer data engineering\n", content)
        self.assertTrue(memory.forget(first.id))
        self.assertNotIn("remote", memory.md_path.read_text())
        self.assertFalse(memory.forget(first.id))

    def test_both_files_are_private(self) -> None:
        memory = self.make()
        memory.add("A note")
        for path in (memory.db_path, memory.md_path):
            with self.subTest(path=path.name):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_the_same_words_twice_give_one_note(self) -> None:
        memory = self.make()
        first = memory.add("Remote only")
        self.assertEqual(memory.add("remote   ONLY").id, first.id)
        self.assertEqual(len(memory.all()), 1)

    def test_new_lines_in_the_file_become_notes_and_deleted_lines_are_forgotten(self) -> None:
        memory = self.make()
        memory.add("Keep this")
        memory.add("Drop this")
        edited = memory.md_path.read_text().replace("- Drop this\n", "") + "- Added by hand\n"
        memory.md_path.write_text(edited)
        self.assertEqual(self.texts(memory), ["Keep this", "Added by hand"])
        self.assertEqual(memory.all()[-1].source, "memory.md")

    def test_a_change_picks_up_file_edits_first(self) -> None:
        memory = self.make()
        first = memory.add("First")
        memory.add("Second")
        memory.md_path.write_text(memory.md_path.read_text() + "- Third, typed by hand\n")
        memory.forget(first.id)
        self.assertEqual(self.texts(memory), ["Second", "Third, typed by hand"])
        self.assertIn("- Third, typed by hand\n", memory.md_path.read_text())

    def test_the_first_sync_only_adds(self) -> None:
        memory = self.make()
        memory.add("From the database")
        db = sqlite3.connect(memory.db_path)
        with db:
            db.execute("DELETE FROM meta")
        db.close()
        memory.md_path.write_text("- From an old file\n")
        self.assertEqual(sorted(self.texts(self.make())), ["From an old file", "From the database"])

    def test_edit(self) -> None:
        memory = self.make()
        note = memory.add("Remote")
        self.assertEqual(memory.edit(note.id, "Remote or hybrid").text, "Remote or hybrid")
        self.assertIn("- Remote or hybrid\n", memory.md_path.read_text())
        with self.assertRaises(NoteError):
            memory.edit(999, "Nothing")

    def test_recall_ranks_by_relevance_and_needs_a_shared_word(self) -> None:
        memory = self.make()
        for text in ("I only want remote roles", "My favorite color is green",
                     "Avoid companies in the gambling industry", "Prefer remote work over relocation"):
            memory.add(text)
        found = memory.recall("any remote role openings?")
        self.assertEqual([n.text for n in found], ["I only want remote roles", "Prefer remote work over relocation"])
        self.assertEqual(len(memory.recall("remote", k=1)), 1)
        self.assertEqual(memory.recall("what is the weather"), [])
        self.assertEqual(memory.recall(""), [])
        best = memory.best_match("forget the gambling note")
        self.assertEqual(best.text if best else None, "Avoid companies in the gambling industry")

    def test_empty_and_overlong_notes_are_refused(self) -> None:
        memory = self.make()
        for text in ("   ", "x" * 1001):
            with self.subTest(length=len(text)), self.assertRaises(NoteError):
                memory.add(text)

    def test_changes_are_logged_by_id_never_by_text(self) -> None:
        log = ActionLog(self.tmp / "data" / "actions.jsonl")
        memory = self.make(log=log)
        note = memory.add("A private preference")
        memory.forget(note.id)
        expected = [("add", {"id": note.id}), ("forget", {"id": note.id})]
        self.assertEqual([(r.action, r.details) for r in log.read()], expected)
        self.assertNotIn("preference", log.path.read_text())

    def test_tokens_drop_stop_words_and_fold_plurals(self) -> None:
        self.assertEqual(tokens("The Roles and companies"), ["role", "company"])
