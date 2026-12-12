"""The review screen. Launch it with `jobagent review`.

Everything here stays on your laptop: it reads data/queue/ and writes your decisions back through review.py.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import streamlit as st

from jobagent import review, review_queue
from jobagent.config import ConfigError, Paths, load, resolve_home
from jobagent.history import History

ATTENTION = ("unresolved", "generated")


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home")
    return parser.parse_known_args()[0]


def _widget(field: dict, key: str):
    """An input that fits the question, prefilled with the agent's value when it had one."""
    label = field["label"] or "(unlabeled field)"
    if field["required"]:
        label += " (required)"
    value, options, kind = field["value"], field["options"], field["kind"]
    if kind == "checkbox":
        return st.checkbox(label, value=bool(value), key=key)
    if kind == "checkbox_group" and options:
        return st.multiselect(label, options, default=[v for v in (value or []) if v in options], key=key)
    if options:
        choices = [""] + options
        return st.selectbox(label, choices, index=choices.index(value) if value in choices else 0, key=key)
    if kind == "textarea" or field["tier"] == "generated":
        return st.text_area(label, value=value or "", height=160, key=key)
    return st.text_input(label, value="" if value is None else str(value), key=key)


def _questions(cfg, history: History, item: dict) -> None:
    job_key = item["job"]["key"]
    attention = [f for f in item["fields"] if f["tier"] in ATTENTION or f["flag"] != "none"]
    filled = [f for f in item["fields"] if f not in attention]
    if not item["fields"]:
        st.write("The agent didn't reach a form for this job. Apply with the tailored resume, then mark it applied.")
    company = item["job"]["company"]
    with st.form(f"answers:{job_key}"):
        answers, remember, scopes = {}, set(), {}
        for f in attention:
            ck = f["cache_key"]
            if f["note"]:
                st.caption(f["note"])
            answers[ck] = _widget(f, f"{job_key}:{ck}")
            target = review.where_saved(cfg, item, f)
            if target is None:
                if f["flag"] in cfg.settings["policy"]["always_ask"]:
                    st.caption("Asked every time (policy.always_ask), so it isn't remembered.")
                continue
            if review.names_company(f["label"], company):
                choice = st.radio("Remember it for", [f"{company} only", "every company"], horizontal=True,
                                  key=f"scope:{job_key}:{ck}")
                scopes[ck] = "company" if choice.endswith(" only") else "all"
            if st.checkbox("Remember this answer for next time", value=f["flag"] == "none",
                           key=f"remember:{job_key}:{ck}"):
                remember.add(ck)
            kind, key = target
            st.caption({"profile": f"Saved to profile.yaml as {key}", "bank": f"Saved to answer_bank.yaml as {key}",
                        "new": "Saved to answer_bank.yaml as a new question"}[kind])
        if filled:
            with st.expander(f"{len(filled)} fields the agent filled from your files"):
                for f in filled:
                    st.write(f"**{f['label'] or '(unlabeled)'}**: {f['value']}")
        left, right = st.columns(2)
        retry = left.form_submit_button("Save answers and try again", disabled=not attention)
        approve = right.form_submit_button("Approve and submit next run", type="primary",
                                           disabled=not review.approvable(item))
    if retry:
        saved = review.save_answers(cfg, history, item, answers, remember, scopes)
        st.success("Saved. The next run applies again with your answers."
                   + (f" Remembered for next time: {'; '.join(saved)}." if saved else ""))
        st.rerun()
    if approve:
        missing = review.missing_required(item, answers)
        if missing:
            st.error("Answer these required questions first: " + "; ".join(missing))
        else:
            saved = review.approve(cfg, history, item, answers, remember, scopes)
            st.success("Approved. The next run submits it as shown."
                       + (f" Remembered for next time: {'; '.join(saved)}." if saved else ""))
            st.rerun()


def _resume(cfg, item: dict) -> None:
    pdf = Path(item["resume_pdf"])
    if pdf.exists():
        st.download_button("Download the tailored resume", pdf.read_bytes(), file_name=pdf.name.replace(
            item["job"]["key"], f"{cfg.profile['identity']['last_name']}_resume"), mime="application/pdf")
    if item.get("tex"):
        st.caption("Tailored from your LaTeX resume with your prompt. The checks the agent ran are under Notes; "
                   "anything it couldn't match to your base resume is listed at the top of the page.")
        st.download_button("Download the .tex source", item["tex"].encode(), mime="text/x-tex",
                           file_name=f"{cfg.profile['identity']['last_name']}_resume.tex")
        with st.expander("LaTeX source"):
            st.code(item["tex"], language="latex")
        return
    st.caption("Each tailored bullet, with the lines from your master resume it was written from.")
    for heading, bullets in review.bullet_sources(item, cfg.master):
        st.markdown(f"**{heading}**")
        for text, sources in bullets:
            left, right = st.columns(2)
            left.write(text)
            right.caption(" / ".join(sources))


def main() -> None:
    st.set_page_config(page_title="Review queue", layout="wide")
    paths = Paths(resolve_home(_args().home))
    try:
        cfg = load(paths)
    except ConfigError as e:
        st.error(f"Configuration problem: {e}")
        return
    history = History(paths.db)
    try:
        items = review_queue.list_open(paths)
        st.title("Review queue")
        if not items:
            st.write("Nothing is waiting for you. After each run, applications that need a decision show up here.")
            return
        index = st.sidebar.radio(f"{len(items)} waiting", range(len(items)),
                                 format_func=lambda i: f"{items[i]['job']['title']} at {items[i]['job']['company']}")
        item = items[index]
        job, fit = item["job"], item.get("fit") or {}
        st.header(f"{job['title']} at {job['company']}")
        st.markdown(f"Fit score {fit.get('score', '?')}, {item['adapter']} form. [Open the posting]({job['url']})")
        if fit.get("summary"):
            st.caption(fit["summary"])
        st.subheader("Why it's waiting for you")
        st.markdown("\n".join(f"- {r}" for r in item["reasons"]))
        questions, resume, screenshot, notes = st.tabs(["Questions", "Resume", "Form screenshot", "Notes"])
        with questions:
            _questions(cfg, history, item)
        with resume:
            _resume(cfg, item)
        with screenshot:
            if item.get("screenshot") and Path(item["screenshot"]).exists():
                st.image(item["screenshot"])
            else:
                st.write("No screenshot for this one.")
        with notes:
            st.markdown("\n".join(f"- {n}" for n in item.get("notes", [])) or "No notes.")
        st.divider()
        left, right = st.columns(2)
        if left.button("I applied myself"):
            review.mark_applied(cfg, history, item)
            st.rerun()
        if right.button("Skip this job"):
            review.dismiss(cfg, history, item)
            st.rerun()
    finally:
        history.close()


main()
