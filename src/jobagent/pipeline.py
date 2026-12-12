"""One pass of the agent: discover -> filter -> score -> tailor -> fill -> decide -> submit, or queue for you.

Jobs you've answered or approved in the review screen go first, with the exact resume and drafts you saw.
"""
from __future__ import annotations

import logging
from dataclasses import fields as dataclass_fields
from datetime import datetime
from pathlib import Path

import yaml

from . import (accounts, adapters, applied, ats, codes, control, discovery, forms, gating, latex_tailor,
               llm, matching, review_queue, tailor)
from .agent import browser_agent
from .browser import BrowserSession
from .config import Config, save_json
from .history import History
from .notify import make_notifier

log = logging.getLogger(__name__)
MAX_PAGES = 12
ON_PLATFORM = ("linkedin", "indeed")      # Easy Apply and Indeed Apply jobs are never automated
JOB_FIELDS = {f.name for f in dataclass_fields(discovery.Job)}


def within(hours: tuple[str, str] | list[str]) -> bool:
    start, end = hours
    return start <= datetime.now().strftime("%H:%M") <= end


class Runner:
    def __init__(self, cfg: Config, history: History, notifier=None):
        self.cfg, self.history = cfg, history
        self.s = cfg.settings
        self.notify = notifier or make_notifier(self.s)
        self.latex = self.s["resume"]["format"] == "latex"
        # your master resume as the scoring and drafting models see it (no contact details)
        self.resume_source = (latex_tailor.model_view(cfg.resume_tex, cfg.profile) if self.latex
                              else yaml.safe_dump(cfg.master, sort_keys=False))

    # ---------- discovery and ranking (no browser) ----------

    def discover(self) -> list[discovery.Job]:
        src, models = self.s["sources"], self.s["models"]
        watchlist = self.cfg.watchlist
        jobs: list[discovery.Job] = []
        for w in watchlist:
            try:
                jobs += discovery.FEEDS[w["ats"]](w["token"], w.get("name"))
            except Exception as e:                       # one dead board shouldn't stop the run
                log.warning("feed %s/%s: %s", w["ats"], w["token"], e)
        for g in src["github_lists"]:
            try:
                jobs += discovery.github_list(g["repo"], g["branch"], g["path"])
            except Exception as e:
                log.warning("github list %s: %s", g["repo"], e)
        if alerts := src.get("email_alerts"):
            try:
                password = accounts.imap_password(alerts["user"])
                if password is None:
                    raise RuntimeError(f"no IMAP password stored; run: keyring set {accounts.IMAP_SERVICE} "
                                       f"{alerts['user']}")
                if src["confirmation_emails"]:
                    self.scan_confirmations(password)
                texts = discovery.alert_email_texts(alerts["imap_host"], alerts["mailbox"], alerts["user"], password)
                for j in discovery.extract_jobs(texts, "email", models["score"]):
                    if j.ats in ("linkedin", "indeed", "unknown"):
                        j = discovery.find_on_ats(j, watchlist) or j      # apply on the employer's ATS when it's there
                    jobs.append(j)
            except Exception as e:
                log.warning("alert emails: %s", e)
        if src.get("hn_whos_hiring"):
            try:
                comments = discovery.hn_whos_hiring()
                chunks = ["\n\n---\n\n".join(comments[i:i + 12]) for i in range(0, len(comments), 12)]
                jobs += discovery.extract_jobs(chunks, "hn", models["score"])
            except Exception as e:
                log.warning("hn: %s", e)
        before = len(watchlist)
        discovery.snowball(jobs, watchlist)
        if len(watchlist) > before:
            self.cfg.watchlist_extra = watchlist[len(src["ats_watchlist"]):]
            save_json(self.cfg.paths.watchlist, self.cfg.watchlist_extra)
            log.info("added %d boards to the watchlist", len(watchlist) - before)
        return jobs

    def scan_confirmations(self, password: str) -> list[str]:
        """Applications your inbox shows you made yourself, recorded so the agent never repeats them."""
        try:
            found = applied.scan_confirmations(self.cfg, self.history, password)
        except llm.PlanLimitReached:
            raise
        except Exception as e:                       # the inbox shouldn't stop discovery
            log.warning("confirmation emails: %s", e)
            return []
        for line in found:
            log.info("you applied (from your inbox): %s", line)
        return found

    def rank(self, jobs: list[discovery.Job]) -> list[tuple[int, discovery.Job, matching.FitScore]]:
        unique: dict[str, discovery.Job] = {}
        for j in sorted(jobs, key=lambda j: (bool(j.description), j.ats in discovery.FEEDS)):
            unique[j.key] = j                                # copies with a full description win
        us_auth = (self.cfg.profile.get("work_authorization") or {}).get("US") or {}
        pending = set(self.history.pending())
        candidates = [j for j in unique.values()
                      if not self.history.seen(j.key) and j.key not in pending and not self.history.url_seen(j.url)
                      and matching.passes_filters(j, self.s["search"], bool(us_auth.get("needs_sponsorship_now")))]
        resume_yaml = self.resume_source
        prefs_yaml = yaml.safe_dump(self.s["search"], sort_keys=False)
        ranked = []
        for n, j in enumerate(candidates):
            try:
                fit = matching.score_fit(j, resume_yaml, prefs_yaml, self.s["models"]["score"])
            except llm.PlanLimitReached as e:
                self._plan_limit(e, f"{len(candidates) - n} postings are left unscored for the next run")
                break
            if fit and fit.score >= self.s["policy"]["fit_review"] and not fit.dealbreaker:
                j.country = fit.country_code.upper()
                ranked.append((fit.score, j, fit))
        ranked.sort(key=lambda r: -r[0])
        log.info("%d unique postings, %d passed filters, %d worth applying to", len(unique), len(candidates),
                 len(ranked))
        return ranked

    def write_digest(self, ranked) -> Path:
        path = self.cfg.paths.digests / f"{datetime.now():%Y-%m-%d-%H%M}.md"
        lines = [f"# Job digest, {datetime.now():%A %B %d, %Y %H:%M}", "",
                 f"{len(ranked)} postings worth a look, best first.", "",
                 "| Fit | Company | Role | ATS | Why |", "| --- | --- | --- | --- | --- |"]
        for score, job, fit in ranked:
            why = fit.summary.replace("|", "/")
            lines.append(f"| {score} | {job.company} | [{job.title}]({job.url}) | {job.ats} | {why} |")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    # ---------- applying ----------

    def pending_items(self) -> list[tuple[discovery.Job, matching.FitScore, dict]]:
        out = []
        for key in self.history.pending():
            item = review_queue.load(self.cfg.paths, key)
            if item is None or item.get("fit") is None:
                continue
            job = discovery.Job(**{k: v for k, v in item["job"].items() if k in JOB_FIELDS})
            out.append((job, matching.FitScore.model_validate(item["fit"]), item))
        return out

    def run(self, apply: bool = True, limit: int | None = None, attended: bool = False) -> list[gating.Decision]:
        if not apply:
            return self._run(False, limit, attended)
        with control.run_lock(self.cfg.paths.data):     # one run at a time: the schedule, the terminal, your voice
            decisions = self._run(True, limit, attended)
        control.record_run(self.cfg.paths.data, {a: sum(d.action == a for d in decisions)
                                                 for a in ("submit", "review", "skip")})
        return decisions

    def _run(self, apply: bool, limit: int | None, attended: bool) -> list[gating.Decision]:
        ranked = self.rank(self.discover())
        digest = self.write_digest(ranked)
        log.info("digest written to %s", digest)
        if not apply:
            return []
        if not attended and (until := control.paused_until(self.cfg.paths.data)):
            log.info("applications are paused until %s; this run only searched", datetime.fromtimestamp(until))
            return []
        work = [(job, fit) for job, fit, _ in self.pending_items()] + [(job, fit) for _, job, fit in ranked]
        decisions = []
        with BrowserSession(self.cfg.paths, self.s) as session:
            for job, fit in work[:limit] if limit else work:
                if not attended and not within(self.s["policy"]["active_hours"]):
                    log.info("outside active hours %s; stopping", "-".join(self.s["policy"]["active_hours"]))
                    break
                try:
                    decision = self.apply_one(session, job, fit, attended)
                    decisions.append(decision)
                    log.info("%-6s %3d  %s: %s  %s", decision.action, fit.score, job.company, job.title,
                             "; ".join(decision.reasons)[:160])
                except llm.PlanLimitReached as e:
                    self._plan_limit(e, "the remaining jobs wait for the next run")
                    break
                except Exception:
                    log.exception("error on %s: %s (the job stays unseen and is retried next run)", job.company,
                                  job.title)
        return decisions

    def _plan_limit(self, error: Exception, what: str) -> None:
        log.warning("Claude plan usage limit reached (%s); stopping: %s", error, what)
        self.notify("Claude plan limit reached", f"Stopped for now: {what}.")

    def apply_url(self, url: str, attended: bool = False, force: bool = False) -> gating.Decision:
        job = discovery.job_from_url(url, self.cfg.watchlist)
        if not force and (self.history.status(job.key) == "submitted" or self.history.url_seen(url, ("submitted",))):
            return gating.Decision("skip", [f"already applied to {job.title} at {job.company} "
                                            "(see `jobagent applied`; --force applies again)"])
        fit = matching.score_fit(job, self.resume_source,
                                 yaml.safe_dump(self.s["search"], sort_keys=False), self.s["models"]["score"])
        if fit is None:
            raise RuntimeError("couldn't score the posting; check that the scoring model is reachable")
        job.country = fit.country_code.upper()
        with control.run_lock(self.cfg.paths.data), BrowserSession(self.cfg.paths, self.s) as session:
            return self.apply_one(session, job, fit, attended)

    def _clear(self, page, job) -> str | None:
        """Clear a verification step or CAPTCHA. Returns the blocker if it's still there, None when clear."""
        blocker = forms.detect_blocker(page)
        if blocker in ("email_verification", "sms_code") and \
                codes.complete_verification(page, job.company, blocker, self.s):
            blocker = forms.detect_blocker(page)
        if blocker and not forms.wait_for_human(page, blocker, self.notify):
            return blocker
        return None

    def apply_one(self, session: BrowserSession, job: discovery.Job, fit: matching.FitScore,
                  attended: bool = False) -> gating.Decision:
        cfg, paths, models, policy = self.cfg, self.cfg.paths, self.s["models"], self.s["policy"]
        item = review_queue.load(paths, job.key)
        approved = self.history.status(job.key) == "approved"
        overrides = (item or {}).get("overrides", {})
        drafts: dict[str, str] = dict((item or {}).get("drafts", {}))

        pdf = review_queue.pdf_path(paths, job.key)
        tailored, tex = None, None
        if self.latex:                                      # your .tex and your prompt; see latex_tailor.py
            made = latex_tailor.tailor_latex(job, cfg.resume_tex, cfg.tailor_prompt, cfg.profile, self.s, pdf,
                                             paths.data / "latex-cache", reuse_tex=(item or {}).get("tex"))
            tex, resume_text, resume_problems = made.tex, made.text, made.problems
            notes = made.notes + made.problems
            if made.tex is None or not pdf.exists():
                return self._queue(None, job, fit, "manual", [], gating.Decision("review", made.problems), notes,
                                   None, {}, tex=tex)
        else:
            if item and item.get("tailored"):                # reuse exactly what you reviewed
                tailored, tailor_log = tailor.Tailored.model_validate(item["tailored"]), []
            else:
                tailored, tailor_log = tailor.tailor(cfg.master, job, models)
            resume_problems = tailor.render_pdf(tailored, cfg.master, cfg.profile, pdf, session.pdf_browser)
            notes = tailor_log + resume_problems + [f"gap: {g}" for g in tailored.gaps]
            resume_text = tailor.plain_text(tailored, cfg.master)
            base = yaml.safe_dump(cfg.master, sort_keys=False) + yaml.safe_dump(cfg.profile.get("education", []))
            if pdf.exists() and (score := ats.report(job, models["score"], paths.data / "ats-cache",
                                                     ats.pdf_text(pdf), base)):
                notes.append(score.summary())

        adapter = adapters.adapter_for(job, cfg.profile, self.s)
        if adapter is None:
            if attended and self.s["browser_agent"]["enabled"] and job.ats not in ON_PLATFORM:
                return self._with_browser_agent(session, job, fit, tailored, tex, resume_text, pdf, notes)
            why = (f"{job.ats.title()} applications stay on {job.ats.title()}: apply by hand with this resume"
                   if job.ats in ON_PLATFORM else f"no adapter for this site ({job.ats}): apply by hand")
            return self._queue(None, job, fit, "manual", [], gating.Decision("review", [why]), notes, tailored, {},
                               tex=tex)

        def draft(f: forms.Field) -> str:
            ck = forms.cache_key(f)
            if ck not in drafts:
                drafts[ck] = tailor.write_answer(f.label, job, self.resume_source, models["tailor"])
            return drafts[ck]

        page = session.page
        fills: list[forms.Fill] = []
        try:
            adapter.open(page, job)
            for _ in range(MAX_PAGES):
                if blocker := self._clear(page, job):
                    return self._queue(page, job, fit, adapter.name, fills,
                                       gating.Decision("review", [f"{blocker.replace('_', ' ')} needed you"]),
                                       notes, tailored, drafts, tex=tex)
                fields = forms.extract_fields(page)
                mappings = forms.map_fields(fields, cfg.profile, cfg.bank, job, models["map_fields"], cfg.label_cache)
                page_fills = [forms.resolve(f, mappings.get(f.id), cfg.profile, cfg.bank, job, pdf, draft, overrides)
                              for f in fields]
                for f in page_fills:
                    if f.value is not None and not forms.fill(page, f):
                        f.tier, f.value, f.note = "unresolved", None, "the page didn't accept the value"
                fills += page_fills
                if adapter.on_last_page(page) or any(f.tier == "unresolved" and f.field.required for f in page_fills):
                    break
                adapter.next_page(page)
        except adapters.AdapterError as e:
            return self._queue(page, job, fit, adapter.name, fills, gating.Decision("review", [str(e)]), notes,
                               tailored, drafts, tex=tex)

        decision = gating.decide(job, fit, fills, adapter.name, self.history, policy, resume_problems, approved)
        if decision.action == "skip":
            self.history.record_job(job, adapter.name, "skipped")
            return decision
        if decision.action == "submit":
            if adapter.submit(page, lambda p: self._clear(p, job) is None):
                self.history.record_job(job, adapter.name, "submitted", auto=not approved)
                review_queue.resolve(paths, job.key, "submitted")
                return decision
            decision = gating.Decision("review", ["clicked submit but never saw a confirmation; check the page"])
        return self._queue(page, job, fit, adapter.name, fills, decision, notes, tailored, drafts, tex=tex)

    def _with_browser_agent(self, session, job, fit, tailored, tex, resume_text: str, pdf: Path,
                            notes: list[str]) -> gating.Decision:
        outcome = browser_agent.run(session, job, self.cfg.profile, self.cfg.bank, resume_text, pdf, self.s)
        try:
            print(f"\nThe browser agent filled the application for {job.title} at {job.company}.\n"
                  f"Its summary: {outcome.summary}\n"
                  "Check the form in the browser window. Fix anything you like there first.")
            answer = input("Submit it now? [y/N] ").strip().lower()
            if answer in ("y", "yes"):
                submitter = adapters.BaseAdapter(self.cfg.profile, self.s)
                if submitter.submit(outcome.page, lambda p: self._clear(p, job) is None):
                    self.history.record_job(job, "browser_agent", "submitted", auto=False)
                    return gating.Decision("submit", ["you confirmed the browser agent's form"])
                reasons = ["you confirmed, but no confirmation appeared; check the browser"]
            else:
                reasons = ["the browser agent filled the form; you chose not to submit yet"]
            return self._queue(outcome.page, job, fit, "browser_agent", [], gating.Decision("review", reasons),
                               notes + [f"agent: {outcome.summary}"] + outcome.notes, tailored, {}, tex=tex)
        finally:
            outcome.context.close()

    def _queue(self, page, job, fit, adapter: str, fills, decision: gating.Decision, notes, tailored,
               drafts, tex: str | None = None) -> gating.Decision:
        """Everything the review screen needs. Shown to you locally; none of it goes to a model."""
        shot = False
        if page is not None:
            try:
                page.screenshot(path=str(review_queue.screenshot_path(self.cfg.paths, job.key)), full_page=True)
                shot = True
            except Exception as e:
                log.debug("screenshot failed: %s", e)
        review_queue.save(self.cfg.paths, job=job, fit=fit, adapter=adapter, reasons=decision.reasons, notes=notes,
                          tailored=tailored, fills=fills, drafts=drafts, screenshot=shot, tex=tex)
        self.history.record_job(job, adapter, "queued")
        return gating.Decision("review", decision.reasons)

