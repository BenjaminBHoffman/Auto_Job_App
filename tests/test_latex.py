"""LaTeX mode without a model: placeholders, the sandboxed compile, and the text check (FR-G3, NFR-1.1, NFR-1.2)."""

from __future__ import annotations

import unittest

from assistant.plugins.jobs.latex_tailor import (
    Contact,
    PrivacyError,
    compile_tex,
    hide_contacts,
    pdf_text,
    restore_contacts,
    text_check,
)
from tests.helpers import TempDirTestCase

CONTACT = Contact(name="Jordan Rivera", email="jordan.rivera@example.com", phone="+1 (555) 010-4477",
                  location="Boston, MA", linkedin="https://www.linkedin.com/in/jordan-rivera-example",
                  github="https://github.com/jrivera-example")
RESUME = r"""\documentclass[11pt]{article}
\usepackage[margin=0.8in]{geometry}
\usepackage[hidelinks]{hyperref}
\begin{document}
\begin{center}
{\Large\bfseries Jordan~Rivera}\\
Boston, MA \textbullet{} +1~(555)~010~4477 \textbullet{}
\href{mailto:jordan.rivera@example.com}{jordan.rivera@example.com}\\
\href{https://www.linkedin.com/in/jordan-rivera-example}{linkedin.com/in/jordan-rivera-example} \textbullet{}
\href{https://github.com/jrivera-example}{github.com/jrivera-example}
\end{center}
\section*{Experience}
\textbf{Data Engineer}, Initech \hfill 2022--2026
\begin{itemize}
\item Built Python and SQL pipelines on Airflow that cut nightly batch time by 40\%.
\item Moved 30 Spark jobs to Kubernetes, with CI/CD in GitHub Actions and Node.js tooling.
\end{itemize}
\section*{Skills}
Python, SQL, Spark, Airflow, Docker, Kubernetes, C++, and .NET services for internal reporting tools.
\end{document}
"""
SECRETS = ("Jordan", "Rivera", "jordan.rivera", "555", "010", "4477", "jordan-rivera-example", "jrivera-example",
           "Boston")


class PlaceholderTests(unittest.TestCase):
    def test_no_contact_detail_reaches_the_model_and_restoring_is_exact(self) -> None:
        hidden = hide_contacts(RESUME, CONTACT)
        for secret in SECRETS:
            with self.subTest(secret=secret):
                self.assertNotIn(secret.casefold(), hidden.text.casefold())
        self.assertIn("Built Python and SQL pipelines", hidden.text)
        restored = restore_contacts(hidden.text, hidden)
        self.assertEqual((restored.text, restored.missing, restored.unknown), (RESUME, (), ()))

    def test_moderncv_style_commands_are_hidden_too(self) -> None:
        source = ("\\name{Jordan}{Rivera}\n\\email{jordan.rivera@example.com}\n\\phone[mobile]{+1~(555)~010~4477}\n"
                  "\\social[linkedin]{jordan-rivera-example}\n\\social[github]{jrivera-example}\n")
        hidden = hide_contacts(source, CONTACT)
        for secret in SECRETS[:-1]:
            with self.subTest(secret=secret):
                self.assertNotIn(secret.casefold(), hidden.text.casefold())
        self.assertEqual(restore_contacts(hidden.text, hidden).text, source)

    def test_escaped_values_and_capitals_are_hidden(self) -> None:
        contact = Contact(name="Jordan Rivera", email="j_rivera@example.com")
        hidden = hide_contacts("JORDAN RIVERA, j\\_rivera@example.com", contact)
        self.assertNotIn("rivera", hidden.text.casefold())

    def test_a_form_the_patterns_miss_is_caught_and_nothing_is_returned(self) -> None:
        with self.assertRaises(PrivacyError) as caught:
            hide_contacts("Write to jordan.rivera@{}example.com", CONTACT)
        self.assertIn("email", str(caught.exception))

    def test_dropped_and_invented_placeholders_become_problems_for_a_fix_round(self) -> None:
        hidden = hide_contacts(RESUME, CONTACT)
        reply = hidden.text.replace("PLACEHOLDEREMAIL", "").replace("PLACEHOLDERLOCATION", "PLACEHOLDERADDRESS")
        restored = restore_contacts(reply, hidden)
        self.assertEqual((restored.missing, restored.unknown), (("PLACEHOLDEREMAIL", "PLACEHOLDERLOCATION"),
                                                                ("PLACEHOLDERADDRESS",)))
        self.assertEqual(len(restored.problems), 2)


class CompileTests(TempDirTestCase):
    def test_the_resume_compiles_to_one_page_and_passes_the_text_check(self) -> None:
        hidden = hide_contacts(RESUME, CONTACT)
        built = compile_tex(restore_contacts(hidden.text, hidden).text)
        self.assertEqual((built.ok, built.pages, built.error), (True, 1, ""))
        assert built.pdf is not None
        self.assertTrue(built.pdf.startswith(b"%PDF"))
        self.assertIn("jordan.rivera@example.com", pdf_text(built.pdf))
        self.assertEqual(text_check(built.pdf, CONTACT, pages=1, max_pages=1, expected=set(hidden.fields.values())),
                         [])

    def test_the_text_check_lists_every_problem(self) -> None:
        broken = RESUME.replace(r"\href{mailto:jordan.rivera@example.com}{jordan.rivera@example.com}",
                                "PLACEHOLDEREMAIL").replace(r"\section*{Skills}", r"\newpage\section*{Skills}")
        built = compile_tex(broken)
        assert built.pdf is not None
        problems = text_check(built.pdf, CONTACT, pages=built.pages, max_pages=1, expected={"name", "email", "phone"})
        self.assertEqual(len(problems), 3)
        self.assertTrue(problems[0].startswith("The tailored resume runs to 2 pages"))
        self.assertIn("placeholder", problems[1])
        self.assertIn("email", problems[2])

    def test_errors_name_their_line(self) -> None:
        built = compile_tex("\\documentclass{article}\n\\begin{document}\nfine\n\\undefinedthing\n\\end{document}\n")
        self.assertEqual((built.ok, built.error), (False, "Line 4: Undefined control sequence."))

    def test_a_reply_cannot_read_files_outside_its_folder(self) -> None:
        secret = self.tmp / "secret.txt"
        secret.write_text("TOPSECRETVALUE\n")
        for document in (rf"\documentclass{{article}}\begin{{document}}\input{{{secret}}}\end{{document}}",
                         rf"\documentclass{{article}}\newread\r\begin{{document}}\openin\r={secret} \read\r to\x \x"
                         r"\end{document}"):
            with self.subTest(document=document[:60]):
                built = compile_tex(document, timeout=30)
                self.assertFalse(built.ok)
                self.assertIsNone(built.pdf)
        self.assertIn("outside its own folder", compile_tex(
            rf"\documentclass{{article}}\begin{{document}}\input{{{secret}}}\end{{document}}").error)

    def test_a_reply_cannot_run_commands(self) -> None:
        marker = self.tmp / "ran"
        built = compile_tex(rf"\documentclass{{article}}\begin{{document}}\immediate\write18{{touch {marker}}}x"
                            r"\end{document}")
        self.assertTrue(built.ok)
        self.assertFalse(marker.exists())

    def test_a_looping_document_times_out(self) -> None:
        built = compile_tex(r"\documentclass{article}\def\spin{\spin}\begin{document}\spin\end{document}", timeout=3)
        self.assertFalse(built.ok)
        self.assertIn("didn't finish", built.error)
