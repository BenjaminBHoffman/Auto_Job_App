"""Imitation job sites for end-to-end tests (NFR-9.1): local servers that look and behave like the real ones."""

from __future__ import annotations

import html
import secrets
import threading
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote

JOB_PATH = "/acme/jobs/127817"
REQUIRED = {
    "job_application[first_name]": "First Name", "job_application[last_name]": "Last Name",
    "job_application[email]": "Email", "job_application[answers_attributes][1][text_value]": "Why Acme",
    "job_application[answers_attributes][2][text_value]": "Years of experience", "authorized": "Work authorization",
    "country": "Country", "privacy": "The privacy notice",
}
FORM = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Data Engineer at Acme</title></head><body>
<h1 class="app-title">Data Engineer</h1><p class="company-name">at Acme</p>{errors}
<form id="application_form" method="post" enctype="multipart/form-data" action="{path}" novalidate>
  <div class="field"><label for="first_name">First Name *</label>
    <input id="first_name" name="job_application[first_name]" type="text" required></div>
  <div class="field"><label for="last_name">Last Name *</label>
    <input id="last_name" name="job_application[last_name]" type="text" required></div>
  <div class="field"><label for="email">Email *</label>
    <input id="email" name="job_application[email]" type="email" required></div>
  <div class="field"><label for="phone">Phone</label><input id="phone" name="job_application[phone]" type="tel"></div>
  <div class="field"><label for="resume">Resume/CV *</label>
    <input id="resume" name="job_application[resume]" type="file" accept=".pdf" required></div>
  <div class="field"><label for="linkedin">LinkedIn Profile</label>
    <input id="linkedin" name="job_application[answers_attributes][0][text_value]" type="url"></div>
  <div class="field"><label for="why">Why do you want to work at Acme? *</label>
    <textarea id="why" name="job_application[answers_attributes][1][text_value]" required></textarea></div>
  <div class="field"><label for="experience">Years of experience with Python *</label>
    <select id="experience" name="job_application[answers_attributes][2][text_value]" required>
      <option value="">Please select</option><option>Less than 2 years</option><option>2-4 years</option>
      <option>5 to 7 years</option><option>8+ years</option></select></div>
  <fieldset class="field"><legend>Are you legally authorized to work in the United States? *</legend>
    <label><input type="radio" id="authorized_yes" name="authorized" value="yes" required> Yes</label>
    <label><input type="radio" id="authorized_no" name="authorized" value="no"> No</label></fieldset>
  <div class="field"><label for="country">Country *</label>
    <input id="country" name="country" role="combobox" aria-controls="country-options" aria-expanded="false"
           autocomplete="off" required>
    <ul id="country-options" role="listbox" hidden><li role="option">United Kingdom</li>
      <li role="option">United States of America</li><li role="option">Canada</li></ul></div>
  <div class="field"><label><input type="checkbox" id="privacy" name="privacy" required>
    I have read the privacy notice *</label></div>
  <button id="submit_app" type="submit">Submit Application</button>
</form>
<script src="/combobox.js"></script>
</body></html>
"""
COMBOBOX = """
for (const input of document.querySelectorAll("[role=combobox]")) {
  const list = document.getElementById(input.getAttribute("aria-controls"));
  const options = [...list.querySelectorAll("[role=option]")];
  const show = () => {
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    const typed = input.value.toLowerCase();
    for (const option of options) option.style.display = option.textContent.toLowerCase().includes(typed) ? "" : "none";
  };
  for (const event of ["focus", "click", "input"]) input.addEventListener(event, show);
  for (const option of options) {
    option.addEventListener("click", () => {
      input.value = option.textContent;
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
    });
  }
}
"""
CONFIRMED = ("<!doctype html><html><body><h1>Thank you for applying to Acme!</h1>"
             "<p>Your application has been submitted.</p></body></html>")
LIMBO = "<!doctype html><html><body><p>We're processing your request.</p></body></html>"


def parse_form(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    """A multipart/form-data body as its text fields and its files (name to filename and bytes)."""
    message = BytesParser(policy=default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1") + body)
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    for part in message.iter_parts():
        name = str(part.get_param("name", header="content-disposition"))
        data = part.get_payload(decode=True) or b""
        if part.get_filename() is not None:
            files[name] = (str(part.get_filename()), data)
        else:
            fields[name] = data.decode("utf-8")
    return fields, files


class ImitationGreenhouse:
    """A Greenhouse-like job page and application form. ``confirm=False`` answers with neither thanks nor errors."""

    def __init__(self, *, confirm: bool = True) -> None:
        self.confirm = confirm
        self.posts: list[tuple[dict[str, str], dict[str, tuple[str, bytes]]]] = []
        self.submissions: list[tuple[dict[str, str], dict[str, tuple[str, bytes]]]] = []

    def __enter__(self) -> ImitationGreenhouse:
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/combobox.js":
                    self._send(COMBOBOX, "text/javascript")
                elif self.path == JOB_PATH:
                    self._send(FORM.format(path=JOB_PATH, errors=""))
                else:
                    self._send("Not found", "text/plain", 404)

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fields, files = parse_form(self.headers.get("Content-Type", ""), body)
                site.posts.append((fields, files))
                missing = [label for name, label in REQUIRED.items() if not fields.get(name, "").strip()]
                filename, data = files.get("job_application[resume]", ("", b""))
                if not filename or not data:
                    missing.append("A resume")
                if missing:
                    errors = "".join(f'<div class="error" role="alert">{html.escape(label)} is required.</div>'
                                     for label in missing)
                    self._send(FORM.format(path=JOB_PATH, errors=errors))
                    return
                site.submissions.append((fields, files))
                self._send(CONFIRMED if site.confirm else LIMBO)

            def _send(self, text: str, kind: str = "text/html", status: int = 200) -> None:
                data = text.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", f"{kind}; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}{JOB_PATH}"


WORKDAY_JOBS = {"R123": "Data Engineer", "R456": "Analytics Engineer"}
STEPS = {
    1: ("My Information", [("firstName", "First Name", "legalNameSection_firstName"),
                           ("lastName", "Last Name", "legalNameSection_lastName"), ("phone", "Phone", "phone-number")]),
    2: ("My Experience", []),
    3: ("Application Questions", []),
    4: ("Review", []),
}


class ImitationWorkday:
    """A Workday-like tenant: Apply, Apply Manually, a new account with an emailed code or a sign-in, then four
    steps."""

    def __init__(self) -> None:
        self.accounts: dict[str, str] = {}
        self.codes: list[tuple[str, str]] = []
        self.sessions: dict[str, str] = {}
        self.drafts: dict[tuple[str, str], dict[str, Any]] = {}
        self.submissions: list[dict[str, Any]] = []
        self.created = 0
        self.sign_ins = 0

    def latest_code(self) -> str | None:
        return self.codes[-1][1] if self.codes else None

    def url(self, job: str = "R123") -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/en-US/acme/job/{job}"

    def __enter__(self) -> ImitationWorkday:
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                path, _, query = self.path.partition("?")
                params = {k: v[0] for k, v in parse_qs(query).items()}
                parts = path.strip("/").split("/")
                if len(parts) == 4 and parts[:3] == ["en-US", "acme", "job"]:
                    self._page(f'<h1>{WORKDAY_JOBS[parts[3]]}</h1><a data-automation-id="adventureButton" '
                               f'href="{path}/apply">Apply</a>')
                elif len(parts) == 5 and parts[4] == "apply":
                    self._page(f'<a data-automation-id="applyManually" href="{path}/applyManually">Apply Manually</a>')
                elif len(parts) == 6 and parts[5] == "applyManually":
                    if self._email():
                        self._redirect(f"/apply/{parts[3]}/step/1")
                    else:
                        self._page(_CREATE.format(job=parts[3]))
                elif path == "/verify":
                    self._page(_VERIFY.format(job=params["job"], email=html.escape(params["email"])))
                elif path == "/sign-in":
                    self._page(_SIGN_IN.format(job=params["job"]))
                elif len(parts) == 4 and parts[0] == "apply" and parts[2] == "step":
                    if not self._email():
                        self._redirect(f"/en-US/acme/job/{parts[1]}/apply/applyManually")
                    else:
                        self._page(_step(parts[1], int(parts[3])))
                else:
                    self._page("Not found", 404)

            def do_POST(self) -> None:
                path, _, query = self.path.partition("?")
                params = {k: v[0] for k, v in parse_qs(query).items()}
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                kind = self.headers.get("Content-Type", "")
                files: dict[str, tuple[str, bytes]] = {}
                if kind.startswith("multipart/"):
                    fields, files = parse_form(kind, body)
                else:
                    fields = {k: v[0] for k, v in parse_qs(body.decode("utf-8")).items()}
                if path == "/create-account":
                    if fields.get("consent") != "on" or fields.get("password") != fields.get("verifyPassword"):
                        self._page(_CREATE.format(job=params["job"]) + _ERROR.format("Agree to the privacy notice."))
                        return
                    site.accounts[fields["email"]] = fields["password"]
                    site.created += 1
                    site.codes.append((fields["email"], f"{secrets.randbelow(900000) + 100000}"))
                    self._redirect(f"/verify?job={params['job']}&email={quote(fields['email'])}")
                elif path == "/verify":
                    if fields.get("code") != site.latest_code():
                        self._page(_VERIFY.format(job=params["job"], email=params["email"]) +
                                   _ERROR.format("That code isn't right."))
                        return
                    self._signed_in(params["email"], f"/apply/{params['job']}/step/1")
                elif path == "/sign-in":
                    if site.accounts.get(fields.get("email", "")) != fields.get("password"):
                        self._page(_SIGN_IN.format(job=params["job"]) + _ERROR.format("Wrong email or password."))
                        return
                    site.sign_ins += 1
                    self._signed_in(fields["email"], f"/apply/{params['job']}/step/1")
                else:
                    parts = path.strip("/").split("/")
                    job, step, email = parts[1], int(parts[3]), self._email()
                    draft = site.drafts.setdefault((email, job), {})
                    missing = _missing(step, fields, files)
                    if missing:
                        self._page(_step(job, step, missing))
                        return
                    draft.update(fields)
                    draft.update({f"file:{name}": value for name, value in files.items()})
                    if step < 4:
                        self._redirect(f"/apply/{job}/step/{step + 1}")
                    else:
                        site.submissions.append({"email": email, "job": job, "fields": dict(draft)})
                        self._page("<h1>Application Submitted</h1><p>Thank you for applying to Acme.</p>")

            def _email(self) -> str:
                cookie = self.headers.get("Cookie", "")
                token = next((p.split("=", 1)[1] for p in cookie.split("; ") if p.startswith("wd_session=")), "")
                return site.sessions.get(token, "")

            def _signed_in(self, email: str, target: str) -> None:
                token = secrets.token_hex(8)
                site.sessions[token] = email
                self.send_response(303)
                self.send_header("Location", target)
                self.send_header("Set-Cookie", f"wd_session={token}; Path=/; HttpOnly")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _redirect(self, target: str) -> None:
                self.send_response(303)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _page(self, inner: str, status: int = 200) -> None:
                data = f"<!doctype html><html><body>{inner}</body></html>".encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


_ERROR = '<div data-automation-id="errorMessage" role="alert">{}</div>'
_CREATE = """<h2>Create Account</h2><form method="post" action="/create-account?job={job}">
<label for="email">Email Address *</label><input id="email" name="email" type="email" data-automation-id="email">
<label for="password">Password *</label>
<input id="password" name="password" type="password" data-automation-id="password">
<label for="verify">Verify New Password *</label>
<input id="verify" name="verifyPassword" type="password" data-automation-id="verifyPassword">
<label><input type="checkbox" name="consent" data-automation-id="createAccountCheckbox"> Yes, I have read and consent to
the privacy notice *</label>
<button type="submit" data-automation-id="createAccountSubmitButton">Create Account</button></form>
<a data-automation-id="signInLink" href="/sign-in?job={job}">Sign In</a>"""
_SIGN_IN = """<h2>Sign In</h2><form method="post" action="/sign-in?job={job}">
<label for="email">Email Address</label><input id="email" name="email" type="email" data-automation-id="email">
<label for="password">Password</label>
<input id="password" name="password" type="password" data-automation-id="password">
<button type="submit" data-automation-id="signInSubmitButton">Sign In</button></form>"""
_VERIFY = """<h2>Verify your email</h2><form method="post" action="/verify?job={job}&email={email}">
<label for="code">Verification code</label><input id="code" name="code" data-automation-id="verificationCode">
<button type="submit" data-automation-id="verifyButton">Verify</button></form>"""


def _step(job: str, step: int, missing: list[str] | None = None) -> str:
    title, inputs = STEPS[step]
    errors = "".join(_ERROR.format(f"{label} is required.") for label in missing or [])
    enctype = ' enctype="multipart/form-data"' if step == 2 else ""
    body = "".join(f'<label for="{name}">{label} *</label><input id="{name}" name="{name}" required '
                   f'data-automation-id="{auto}">' for name, label, auto in inputs)
    if step == 2:
        body = ('<label for="resume">Resume/CV *</label><input id="resume" name="resume" type="file" required '
                'data-automation-id="file-upload-input-ref">')
    if step == 3:
        body = ('<label for="authorized">Are you legally authorized to work in the United States? *</label>'
                '<select id="authorized" name="authorized" required><option value="">Select One</option>'
                '<option>Yes</option><option>No</option></select>'
                '<label for="heard">How did you hear about us?</label><select id="heard" name="heard">'
                '<option value="">Select One</option><option>LinkedIn</option><option>Referral</option></select>')
    if step == 4:
        body = "<p>Review your application, then submit it.</p>"
    button = "Submit" if step == 4 else "Next"
    return (f"<h2>{title}</h2>{errors}<form method=\"post\" action=\"/apply/{job}/step/{step}\"{enctype} novalidate "
            f"data-automation-id=\"applyFlowPage\">{body}<button type=\"submit\" "
            f"data-automation-id=\"bottom-navigation-next-button\">{button}</button></form>")


def _missing(step: int, fields: dict[str, str], files: dict[str, tuple[str, bytes]]) -> list[str]:
    if step == 1:
        return [label for name, label, _auto in STEPS[1][1] if not fields.get(name, "").strip()]
    if step == 2:
        return [] if files.get("resume", ("", b""))[1] else ["Resume/CV"]
    if step == 3:
        return [] if fields.get("authorized") else ["Work authorization"]
    return []
