"""What the review screen does with your decisions. Kept apart from the UI so it can be tested.

    save_answers  answer or correct fields, and remember them for next time; apply again next run
    approve       you've checked the form, resume, and drafts as shown; submit next run (answers are remembered too)

Remembered answers go where the agent will look first next time (see where_saved):
    a profile fact that was blank (an address line, a start date, work authorization)  ->  profile.yaml, in place
    a saved question you'd left as null                                                ->  answer_bank.yaml, in place
    a question it hadn't seen                                                          ->  a new answer_bank.yaml entry
A question that names the employer ("Have you worked for Acme before?") can be remembered for that employer only:
it's saved under by_company, and other employers' versions still come to you. Drafted answers, file uploads, and
always-ask fields (policy.always_ask) are never remembered.
    mark_applied  you applied yourself
    dismiss       not interested
"""
from __future__ import annotations

import re
from typing import Any

from . import forms, review_queue
from .config import Config, company_slug, remember_answer, save_json, set_bank_answer, set_profile_value
from .history import History

LEARNABLE = ("profile", "answer_bank", "resume_file")
PROFILE_LEARNABLE = ("identity.", "contact.", "links.", "education.", "work_auth.")
NOT_LEARNABLE = {"identity.full_name", "today", "work_auth.needs_sponsorship_now_or_future"}


def _cached(field: dict, source: str, key: str, flag: str) -> dict:
    """A label-cache entry. The label, kind, and options let `jobagent evaluate` replay it as an answer key."""
    return {"source": source, "key": key, "flag": flag, "label": field.get("label", ""),
            "kind": field.get("kind", "text"), "options": list(field.get("options") or [])}


def names_company(label: str, company: str) -> bool:
    """Whether a question names the employer, so its answer may hold for that employer only."""
    words = re.sub(r"[^a-z0-9]+", " ", (company or "").lower()).split()
    core = " ".join(w for w in words if company_slug(w)) or " ".join(words)
    return len(core) >= 3 and f" {core} " in f" {re.sub(r'[^a-z0-9]+', ' ', (label or '').lower()).strip()} "


def _profile_key(key: str, country: str) -> str | None:
    if key.startswith("work_auth."):
        return f"work_authorization.{country.upper()}.{key.split('.', 1)[1]}" if country else None
    return key


def where_saved(cfg: Config, item: dict, field: dict, scope: str = "all") -> tuple[str, str] | None:
    """Where remembering this answer would put it: ("profile", key), ("bank", key), ("new", ""), or None (never)."""
    if (field.get("flag") in cfg.settings["policy"]["always_ask"] or field.get("tier") == "generated"
            or field.get("source") in ("free_text", "resume_file") or field.get("kind") == "file"):
        return None
    key = field.get("key") or ""
    if (scope != "company" and field.get("source") == "profile" and key.startswith(PROFILE_LEARNABLE)
            and key not in NOT_LEARNABLE):
        target = _profile_key(key, item["job"].get("country") or "")
        if target:
            return "profile", target
    if field.get("source") == "answer_bank" and any(b.get("key") == key for b in cfg.bank):
        return "bank", key
    return "new", ""


def _stored(profile_key: str, value: Any) -> Any:
    """Work-authorization answers are stored as true/false; anything else as you gave it."""
    if profile_key.startswith("work_authorization."):
        canonical = forms._canonical(value)
        return {"true": True, "false": False}.get(canonical)
    return value


def _set_nested(node: dict, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) else node.setdefault(part, {})
    node[parts[-1]] = value


def _generalize(label: str, company: str) -> str:
    return re.sub(re.escape(company), "{company}", label, flags=re.I) if company else label


def learn(cfg: Config, item: dict, answers: dict[str, Any], remember: set[str],
          scopes: dict[str, str] | None = None) -> list[str]:
    """Save the answers you chose to remember, so the agent doesn't ask again. Returns where each one went."""
    by_key = {f["cache_key"]: f for f in item["fields"]}
    company = item["job"]["company"]
    saved = []
    for ck in sorted(remember):
        field, value = by_key.get(ck), answers.get(ck)
        if field is None or value in (None, "", []):
            continue
        scope = (scopes or {}).get(ck, "all")
        target = where_saved(cfg, item, field, scope)
        if target is None:
            continue
        kind, key = target
        only = company if scope == "company" else None
        flag = field.get("flag", "none")
        if kind == "profile":
            stored = _stored(key, value)
            if stored is not None and set_profile_value(cfg.paths, key, stored):
                _set_nested(cfg.profile, key, stored)
                cfg.label_cache[ck] = _cached(field, "profile", field["key"], flag)
                saved.append(f"profile.yaml {key}")
                continue
            kind = "new"                        # not written out in profile.yaml: keep it as a saved answer
        if kind == "bank" and set_bank_answer(cfg.paths, key, value, cfg.bank, only):
            cfg.label_cache[ck] = _cached(field, "answer_bank", key, flag)
            saved.append(f"answer_bank.yaml {key}" + (f" for {company}" if only else ""))
            continue
        new_key = remember_answer(cfg.paths, _generalize(field["label"], company), value, cfg.bank, only)
        cfg.label_cache[ck] = _cached(field, "answer_bank", new_key, flag)
        saved.append(f"answer_bank.yaml {new_key}" + (f" for {company}" if only else ""))
    return saved


def _learn_mappings(cfg: Config, item: dict, skip: set[str]) -> None:
    """Mappings the model made that you let stand go into the label cache, so they never need a model again."""
    for f in item["fields"]:
        if f["source"] in LEARNABLE and f["tier"] != "unresolved" and f["cache_key"] not in skip:
            cfg.label_cache[f["cache_key"]] = _cached(f, f["source"], f["key"], f["flag"])


def save_answers(cfg: Config, history: History, item: dict, answers: dict[str, Any], remember: set[str],
                 scopes: dict[str, str] | None = None) -> list[str]:
    """answers maps a field's cache_key to your value; remember holds the cache_keys to keep for next time, and
    scopes marks any of them "company" to keep for this employer only. Returns where remembered answers went."""
    by_key = {f["cache_key"]: f for f in item["fields"]}
    overrides = dict(item.get("overrides", {}))
    edited = False
    for ck, value in answers.items():
        field = by_key.get(ck)
        if field is None or value in (None, "", []):
            continue
        if field["value"] is not None and value != field["value"]:
            edited = True                  # you corrected something the agent filled
        overrides[ck] = value
    saved = learn(cfg, item, answers, remember, scopes)
    _learn_mappings(cfg, item, skip=set(answers))
    save_json(cfg.paths.label_cache, cfg.label_cache)
    item["overrides"] = overrides
    review_queue.write(cfg.paths, item)
    history.record_review(item["adapter"], clean=not edited)
    history.set_status(item["job"]["key"], "retry")
    review_queue.resolve(cfg.paths, item["job"]["key"], "answered")
    return saved


def approve(cfg: Config, history: History, item: dict, answers: dict[str, Any] | None = None,
            remember: set[str] | None = None, scopes: dict[str, str] | None = None) -> list[str]:
    """Approve as shown. Drafted answers go out exactly as you saw them, unless you changed them in `answers`.
    Answers in `remember` are kept for next time, as in save_answers."""
    by_key = {f["cache_key"]: f for f in item["fields"]}
    overrides = {**item.get("overrides", {}), **item.get("drafts", {})}
    edited = False
    for ck, value in (answers or {}).items():
        field = by_key.get(ck)
        if field is None or value in (None, "", []):
            continue
        if field["value"] is not None and value != field["value"]:
            edited = True
        overrides[ck] = value
    saved = learn(cfg, item, answers or {}, remember or set(), scopes)
    _learn_mappings(cfg, item, skip=set(answers or {}))
    save_json(cfg.paths.label_cache, cfg.label_cache)
    item["overrides"] = overrides
    review_queue.write(cfg.paths, item)
    history.record_review(item["adapter"], clean=not edited)
    history.set_status(item["job"]["key"], "approved")
    review_queue.resolve(cfg.paths, item["job"]["key"], "approved")
    return saved


def approvable(item: dict) -> bool:
    """Approval needs an adapter that can finish the job on its own."""
    return item["adapter"] not in ("manual", "browser_agent")


def missing_required(item: dict, answers: dict[str, Any]) -> list[str]:
    """Required questions that would still be blank after these answers."""
    have = {**item.get("overrides", {}), **{k: v for k, v in answers.items() if v not in (None, "", [])}}
    return [f["label"] for f in item["fields"]
            if f["required"] and f["tier"] == "unresolved" and f["cache_key"] not in have]


def mark_applied(cfg: Config, history: History, item: dict) -> None:
    job = item["job"]
    history.record(job["key"], job["company"], job["title"], job["url"], item["adapter"], "submitted", auto=False)
    review_queue.resolve(cfg.paths, job["key"], "applied by you")


def dismiss(cfg: Config, history: History, item: dict) -> None:
    history.set_status(item["job"]["key"], "skipped")
    review_queue.resolve(cfg.paths, item["job"]["key"], "dismissed")


def bullet_sources(item: dict, master: dict) -> list[tuple[str, list[tuple[str, list[str]]]]]:
    """For each tailored entry, its bullets side by side with the master bullets they cite, for a quick diff."""
    entries = {e["id"]: e for e in master.get("experience", []) + master.get("projects", [])}
    out = []
    for e in (item.get("tailored") or {}).get("entries", []):
        source_entry = entries.get(e["entry_id"], {})
        by_id = {b["id"]: b["text"] for b in source_entry.get("bullets", [])}
        heading = source_entry.get("title") or source_entry.get("name") or e["entry_id"]
        if source_entry.get("company"):
            heading += f", {source_entry['company']}"
        out.append((heading, [(b["text"], [by_id.get(i, f"(unknown id {i})") for i in b["source_ids"]])
                              for b in e["bullets"]]))
    return out
