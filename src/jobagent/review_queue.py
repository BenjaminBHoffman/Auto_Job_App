"""The review queue: one JSON file per job in data/queue/, next to its tailored PDF and a screenshot.

An item keeps what you need to decide (reasons, fields, the resume and its sources) and what the next run needs to
act on your decision (your answers as overrides, and the exact resume and drafts you saw).
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path

from . import forms
from .config import Paths, save_json


def item_path(paths: Paths, key: str) -> Path:
    return paths.queue / f"{key}.json"


def pdf_path(paths: Paths, key: str) -> Path:
    return paths.queue / f"{key}.pdf"


def screenshot_path(paths: Paths, key: str) -> Path:
    return paths.queue / f"{key}.png"


def fill_to_dict(f: forms.Fill) -> dict:
    return {"cache_key": forms.cache_key(f.field), "label": f.field.label, "kind": f.field.kind,
            "options": f.field.options, "required": f.field.required, "value": f.value, "tier": f.tier,
            "flag": f.flag, "note": f.note, "source": f.source, "key": f.key}


def save(paths: Paths, *, job, fit, adapter: str, reasons: list[str], notes: list[str], tailored, fills,
         drafts: dict[str, str], screenshot: bool, tex: str | None = None) -> dict:
    previous = load(paths, job.key) or {}
    item = {
        "version": 1, "state": "open", "created_at": time.time(),
        "job": {**asdict(job), "key": job.key},
        "fit": fit.model_dump() if fit is not None else None,
        "adapter": adapter, "reasons": reasons, "notes": notes,
        "resume_pdf": str(pdf_path(paths, job.key)),
        "screenshot": str(screenshot_path(paths, job.key)) if screenshot else None,
        "tailored": tailored.model_dump() if tailored is not None else None,
        "tex": tex,                       # latex mode: the exact resume you review is the one that gets reused
        "fields": [fill_to_dict(f) for f in fills],
        "drafts": drafts,
        "overrides": previous.get("overrides", {}),
    }
    write(paths, item)
    return item


def write(paths: Paths, item: dict) -> None:
    save_json(item_path(paths, item["job"]["key"]), item)


def load(paths: Paths, key: str) -> dict | None:
    path = item_path(paths, key)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def list_open(paths: Paths) -> list[dict]:
    items = [json.loads(p.read_text(encoding="utf-8")) for p in paths.queue.glob("*.json")]
    return sorted((i for i in items if i.get("state") == "open"), key=lambda i: i.get("created_at", 0), reverse=True)


def resolve(paths: Paths, key: str, how: str) -> None:
    item = load(paths, key)
    if item is not None:
        item.update(state="resolved", resolution=how, resolved_at=time.time())
        write(paths, item)
