"""An example capability: quick notes (FR-F3). Copy this folder to start your own; docs/PLUGINS.md walks through it.

It shows each part of the plug-in interface:
- quick patterns, so "note buy milk" never calls a model;
- a ``Confirm``, so "clear my notes" waits for a spoken yes;
- a brief section, a state summary for the brain, and a goals metric;
- its own storage, in ``data/notes-plugin/notes.json`` under the home folder, written atomically and privately.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from assistant.core.fsutil import PRIVATE, read_json, write_json
from assistant.core.plugin import Action, BriefSection, Confirm, Metric, Plugin, PluginContext, Reply, Result


class NotesPlugin(Plugin):
    name = "notes"
    title = "Notes"

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self.path = Path(ctx.home) / "data" / "notes-plugin" / "notes.json"

    def actions(self) -> list[Action]:
        return [
            Action("add", "Write a quick note", slots=("text",), run=self._add,
                   quick=(r"(?:take a |write a |make a )?note(?: that)?:? (?P<text>.+)",)),
            Action("list", "Read my notes", run=self._list, quick=(r"(?:read|list|show) (?:me )?my notes",)),
            Action("clear", "Delete all my notes", run=self._clear, quick=(r"(?:clear|delete) (?:all )?my notes",)),
        ]

    def help(self) -> str:
        return "Say \"note …\" to write one, \"read my notes\", or \"clear my notes\"."

    def state(self) -> str:
        count = len(self._notes())
        return f"{count} note{'s' if count != 1 else ''} written" if count else ""

    def brief(self, since: datetime) -> BriefSection | None:
        new = [note for note in self._notes() if datetime.fromisoformat(note["at"]) >= since]
        if not new:
            return None
        return BriefSection("Notes", f"You wrote {len(new)} note{'s' if len(new) != 1 else ''} since yesterday.",
                            "\n".join(f"- {note['text']}" for note in new))

    def metrics(self) -> list[Metric]:
        return [Metric("notes", "notes written",
                       lambda since: sum(1 for n in self._notes() if datetime.fromisoformat(n["at"]) >= since))]

    def _add(self, slots: Mapping[str, str]) -> Reply:
        text = " ".join(slots.get("text", "").split())
        if not text:
            return Reply("What should the note say?", follow_up=True)
        notes = self._notes()
        notes.append({"text": text, "at": datetime.now().astimezone().isoformat(timespec="seconds")})
        self._save(notes)
        self.ctx.log.record(self.name, "add", length=len(text))
        return Reply("Noted.", f"- {text}")

    def _list(self, _slots: Mapping[str, str]) -> Reply:
        notes = self._notes()
        if not notes:
            return Reply("You don't have any notes yet.")
        return Reply(f"You have {len(notes)} note{'s' if len(notes) != 1 else ''}.",
                     "\n".join(f"- {note['text']}" for note in notes))

    def _clear(self, _slots: Mapping[str, str]) -> Result:
        count = len(self._notes())
        if not count:
            return Reply("There are no notes to delete.")

        def clear() -> Reply:
            self._save([])
            self.ctx.log.record(self.name, "clear", count=count)
            return Reply("All your notes are deleted.")

        return Confirm(f"Delete all {count} note{'s' if count != 1 else ''}", run=clear,
                       declined="Okay, I kept your notes.")

    def _notes(self) -> list[dict[str, Any]]:
        return list(read_json(self.path, []))

    def _save(self, notes: list[dict[str, Any]]) -> None:
        write_json(self.path, notes, mode=PRIVATE)
