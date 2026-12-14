"""The review screen's page (FR-G10), run by Streamlit through ``assistant jobs review``.

Every rule lives in ``review.py`` (tested); this page only lays the queue out and passes the owner's choices on.
Changes are attributed to ``review`` in the action log.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import streamlit as st

from assistant.core.actionlog import ActionLog, source
from assistant.core.settings import resolve_home
from assistant.plugins.jobs.config import JobsPaths
from assistant.plugins.jobs.history import History
from assistant.plugins.jobs.latex_tailor import pdf_text
from assistant.plugins.jobs.review import Question, Review, ReviewError
from assistant.plugins.jobs.review_queue import QueueItem

KEEP = {"Don't remember": None, "In my profile": "profile", "In the answer bank": "bank",
        "For this company only": "company"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home")
    args, _rest = parser.parse_known_args(sys.argv[1:])
    home = resolve_home(args.home)
    paths = JobsPaths(home.root)
    log = ActionLog(home.actions)
    review = Review(paths, history=History(paths.agent_db, log=log), log=log)
    st.set_page_config(page_title="Review applications", layout="wide")
    st.title("Applications waiting for you")
    items = review.waiting()
    if not items:
        st.success("Nothing is waiting for your review.")
        return
    labels = [f"{item.job.get('company')}, {item.job.get('title')}" for item in items]
    chosen = st.sidebar.radio("Application", list(range(len(items))), format_func=lambda n: labels[n])
    with source("review"):
        show(items[int(chosen or 0)], review, paths)


def show(item: QueueItem, review: Review, paths: JobsPaths) -> None:
    st.header(f"{item.job.get('company')}: {item.job.get('title')}")
    st.markdown(f"[The posting]({item.job.get('url')}) · fit {item.job.get('score', '?')}")
    for reason in item.reasons:
        st.warning(reason)
    for note in item.notes:
        st.info(note)
    answers: dict[str, object] = {}
    keep: dict[str, tuple[str | None, str]] = {}
    for question in review.questions(item):
        answers[question.key] = widget(question)
        if question.storable:
            where = st.selectbox("Remember this answer", list(KEEP), key=f"keep-{question.key}")
            name = st.text_input("Profile field (for a new one)", key=f"name-{question.key}") \
                if KEEP[where] == "profile" and not question.source.startswith("profile:") else ""
            keep[question.key] = (KEEP[where], name)
    left, right = st.columns(2)
    if Path(item.resume_pdf).exists():
        data = Path(item.resume_pdf).read_bytes()
        left.download_button("The resume to be sent", data, file_name="resume.pdf", mime="application/pdf")
        left.text_area("Its text", pdf_text(data), height=300, disabled=True)
    if paths.master_tex.exists():
        right.text_area("Your master resume (the source bullets)", paths.master_tex.read_text(encoding="utf-8"),
                        height=340, disabled=True)
    if item.screenshot and Path(item.screenshot).exists():
        st.image(item.screenshot, caption="The filled form")
    save, approve, applied, skip = st.columns(4)
    try:
        if save.button("Save"):
            remember(review, item, answers, keep)
            review.save(item.key, answers)
            st.success("Saved.")
        if approve.button("Approve", type="primary"):
            remember(review, item, answers, keep)
            review.approve(item.key, answers)
            st.success("Approved: it will be submitted on the next run.")
            st.rerun()
        if applied.button("Mark as applied"):
            review.mark_applied(item.key)
            st.rerun()
        if skip.button("Skip"):
            review.skip(item.key)
            st.rerun()
    except ReviewError as exc:
        st.error(str(exc))


def widget(question: Question) -> object:
    label = question.label + (" *" if question.required else "")
    if question.tier == "generated":
        label += " (drafted: read it before approving)"
    if question.kind == "checkbox":
        return st.checkbox(label, value=bool(question.value), key=question.key)
    if question.options:
        options = ["", *question.options]
        index = options.index(question.value) if question.value in options else 0
        return st.selectbox(label, options, index=index, key=question.key) or None
    if question.kind == "textarea" or question.tier == "generated":
        return st.text_area(label, value=str(question.value or ""), key=question.key) or None
    return st.text_input(label, value=str(question.value or ""), key=question.key) or None


def remember(review: Review, item: QueueItem, answers: dict[str, object],
             keep: dict[str, tuple[str | None, str]]) -> None:
    for key, (where, name) in keep.items():
        value = answers.get(key)
        if where and value not in (None, ""):
            st.toast(review.remember(item.key, key, value if isinstance(value, bool) else str(value),
                                     where=where, name=name))  # type: ignore[arg-type]


main()
