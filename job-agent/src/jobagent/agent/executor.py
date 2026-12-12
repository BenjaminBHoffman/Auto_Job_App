"""Runs Claude's browser-use tool calls (browser_toolset_20260801) against a Playwright page, with guardrails.

Privacy: Claude never sees your values. It types placeholders such as {{contact.email}}, which the executor swaps for
the real value. Page text sent back has your name, contact details, and links swapped back to placeholders, along with
the option chosen for each self-identification question. Field contents are reported only as "(filled)" or "(empty)",
which radio or checkbox was picked is never reported, and screenshots are off so nothing leaks through pixels.

Safety: navigation stays on the job's own site and known ATS domains, uploads are limited to this job's resume,
scripts can't run, and clicking or pressing Enter on anything that would submit, apply, register, or agree is refused
so that you confirm it yourself.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from urllib.parse import urlparse

from .. import forms

log = logging.getLogger(__name__)

NOT_EXECUTED = "Not executed: an earlier action in this turn failed."
CONSEQUENTIAL = re.compile(r"\b(submit|send application|apply( now)?|create account|register|sign up|i agree|agree|"
                           r"accept|confirm and send|finish)\b", re.I)
PLACEHOLDER = re.compile(r"\{\{\s*([\w.]+)\s*\}\}")
DISABLED = ("screenshot", "zoom", "right_click", "middle_click", "double_click", "triple_click", "hover",
            "left_click_drag", "left_mouse_down", "left_mouse_up", "mouse_move", "hold_key",
            "new_tab", "list_tabs", "switch_tab", "close_tab")
TOOLSET = {"type": "browser_toolset_20260801",
           "configs": {**{name: {"enabled": False} for name in DISABLED}, "file_upload": {"enabled": True}},
           "cache_control": {"type": "ephemeral"}}
READ_CAP = 30000

READ_JS = r"""
(args) => {
  const root = args.scope ? document.querySelector(`[data-ba-ref="${args.scope}"]`) : document.body;
  if (!root) return null;
  const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) &&
                       getComputedStyle(e).visibility !== 'hidden';
  const text = e => ((e && (e.innerText || e.textContent)) || '').replace(/\s+/g, ' ').trim();
  const labelFor = e => e.id ? document.querySelector(`label[for="${CSS.escape(e.id)}"]`) : null;
  const field = e => ['INPUT', 'SELECT', 'TEXTAREA'].includes(e.tagName);
  const name = e => (e.getAttribute('aria-label') ||
      (e.getAttribute('aria-labelledby') || '').split(/\s+/).map(id => text(document.getElementById(id))).join(' ').trim() ||
      text(labelFor(e)) || (field(e) && e.closest('label') ? text(e.closest('label')) : '') ||
      e.placeholder || e.title || e.alt || (field(e) ? '' : text(e)) || e.name || '').slice(0, 120);
  const role = e => e.getAttribute('role') || ({A: 'link', BUTTON: 'button', SELECT: 'combobox', TEXTAREA: 'textbox'})[e.tagName] ||
      (e.tagName === 'INPUT' ? ({checkbox: 'checkbox', radio: 'radio', file: 'file upload', submit: 'button',
                                 button: 'button'})[e.type] || 'textbox' : e.tagName.toLowerCase());
  const INTERACTIVE = 'a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link], ' +
      '[role=checkbox], [role=radio], [role=combobox], [role=option], [role=tab], [role=switch], [role=menuitem], ' +
      '[contenteditable=true]';
  const CONTEXT = 'h1, h2, h3, h4, legend, p';
  window.__baNext = window.__baNext || 1;
  const lines = []; let size = 0, truncated = false;
  for (const e of root.querySelectorAll(args.interactive ? INTERACTIVE : INTERACTIVE + ', ' + CONTEXT)) {
    if (!visible(e)) continue;
    let line;
    if (!e.matches(INTERACTIVE)) {
      const t = text(e).slice(0, 300);
      if (!t) continue;
      line = `${e.tagName === 'P' ? 'text' : 'heading'} "${t.replace(/"/g, "'")}"`;
    } else {
      if (!e.hasAttribute('data-ba-ref')) e.setAttribute('data-ba-ref', `ref_${window.__baNext++}`);
      line = `${role(e)} "${name(e).replace(/"/g, "'")}" [${e.getAttribute('data-ba-ref')}]`;
      if ((e.tagName === 'INPUT' && !['checkbox', 'radio', 'submit', 'button', 'file'].includes(e.type)) ||
          e.tagName === 'TEXTAREA') line += e.value ? ' (filled)' : ' (empty)';
      if (e.tagName === 'SELECT') line += ' options: ' + [...e.options].slice(0, 15)
          .map(o => JSON.stringify(o.text.trim())).join(', ') + (e.selectedIndex > 0 ? ' (an option is chosen)' : '');
      if (e.required || e.getAttribute('aria-required') === 'true') line += ' required';
    }
    lines.push(line);
    size += line.length;
    if (size > args.cap) { truncated = true; break; }
  }
  return {lines, truncated};
}
"""
NAME_JS = r"""
e => (e.getAttribute('aria-label') || (e.id && document.querySelector(`label[for="${CSS.escape(e.id)}"]`)?.innerText) ||
      e.closest('label')?.innerText || e.value || e.innerText || e.title || '').replace(/\s+/g, ' ').trim().slice(0, 120)
"""
INFO_JS = r"""
e => ({tag: e.tagName, type: (e.type || '').toLowerCase(), role: e.getAttribute('role') || '', name: e.name || '',
       options: e.tagName === 'SELECT' ? [...e.options].map(o => o.text.trim()) : []})
"""


IDENTIFYING = ("identity.first_name", "identity.last_name", "identity.preferred_name", "identity.full_name",
               "contact.email", "contact.phone", "contact.address.line1", "contact.address.line2",
               "contact.address.postal_code")


def _identifying(key: str) -> bool:
    """Values that identify you are redacted from page text. Generic ones (Yes, a city, a degree) are left alone,
    because hiding every "Yes" on a page would make it unreadable."""
    return key in IDENTIFYING or key.startswith("links.")


class Vault:
    """Your values, keyed by placeholder name. Swaps placeholders in and redacts values out."""

    def __init__(self, profile: dict, bank: list[dict], job):
        self.values: dict[str, object] = {}
        for key in forms.profile_keys(profile) + forms.COMPUTED_KEYS:
            value = forms.lookup(profile, key, job)
            if value is not None and not isinstance(value, (list, dict)):
                self.values[key] = value
        for entry in bank:
            answer = entry.get("answer")
            if isinstance(answer, str):
                answer = answer.replace("{company}", job.company).replace("{source}", forms.source_name(job))
            if answer is not None:
                self.values[f"bank.{entry['key']}"] = answer
        self._redact: dict[str, str] = {v: f"{{{{{k}}}}}" for k, v in self.values.items()
                                        if isinstance(v, str) and len(v) >= 3 and _identifying(k)}
        self.used: set[str] = set()

    def names(self) -> list[str]:
        return sorted(self.values)

    def value(self, name: str):
        if name not in self.values:
            raise KeyError(name)
        self.used.add(name)
        return self.values[name]

    def substitute(self, text: str) -> str:
        def swap(m: re.Match) -> str:
            value = self.value(m.group(1))
            return ("Yes" if value else "No") if isinstance(value, bool) else str(value)
        return PLACEHOLDER.sub(swap, text)

    def hide(self, shown: str, name: str) -> None:
        """Also redact the option label chosen for a self-identification question, wherever the page shows it."""
        if name.startswith("self_identification.") and len(shown) >= 4:
            self._redact[shown] = f"{{{{{name}}}}}"

    def redact(self, text: str) -> str:
        for value in sorted(self._redact, key=len, reverse=True):
            text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", self._redact[value], text)
        return text


KEY_NAMES = {"ctrl": "Control", "control": "Control", "cmd": "Meta", "command": "Meta", "meta": "Meta",
             "super": "Meta", "alt": "Alt", "option": "Alt", "shift": "Shift", "enter": "Enter", "return": "Enter",
             "esc": "Escape", "escape": "Escape", "tab": "Tab", "backspace": "Backspace", "delete": "Delete",
             "space": " ", "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
             "arrowup": "ArrowUp", "arrowdown": "ArrowDown", "arrowleft": "ArrowLeft", "arrowright": "ArrowRight",
             "home": "Home", "end": "End", "pageup": "PageUp", "pagedown": "PageDown"}


def _playwright_key(chord: str) -> str:
    """'ctrl+a' -> 'Control+a', 'enter' -> 'Enter': Claude's key names to Playwright's."""
    return "+".join(KEY_NAMES.get(part.lower(), part if len(part) == 1 else part[:1].upper() + part[1:])
                    for part in chord.split("+"))


def registrable(host: str) -> str:
    """careers.acme.com -> acme.com. Naive about two-part suffixes like .co.uk, which only makes it stricter."""
    parts = host.lower().split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host.lower()


def _allowed(host: str, allowed_hosts: set[str]) -> bool:
    return any(host == h or host.endswith("." + h) for h in allowed_hosts)


class Executor:
    def __init__(self, page, vault: Vault, allowed_hosts: set[str], upload_paths: set[Path]):
        self.page, self.vault = page, vault
        self.allowed_hosts = {h.lower() for h in allowed_hosts}
        self.upload_paths = {p.resolve() for p in upload_paths}
        self.paused_for_approval = False
        self.notes: list[str] = []
        page.context.on("page", self._on_new_page)

    # ---- the loop's entry point ----
    def run_batch(self, calls) -> list[dict]:
        results, failed = [], False
        for call in calls:
            result = {"type": "tool_result", "tool_use_id": call.id, "toolset_name": "browser"}
            if failed:
                result.update(content=NOT_EXECUTED, is_error=True)
            else:
                try:
                    content = self.handle(call.name, dict(call.input or {}))
                    result["content"] = content if isinstance(content, list) else [{"type": "text", "text": content}]
                except ActionError as e:
                    result.update(content=f"Error: {e}", is_error=True)
                    failed = True
                except Exception as e:                    # the page threw; tell Claude plainly and stop the batch
                    result.update(content=f"Error: {type(e).__name__}: {str(e)[:300]}", is_error=True)
                    failed = True
            results.append(result)
        return results

    def handle(self, member: str, args: dict):
        handler = getattr(self, f"_m_{member}", None)
        if handler is None:
            raise ActionError(f"{member} is not enabled in this environment.")
        return handler(**args)

    # ---- helpers ----
    def _element(self, target):
        ref = target.get("ref") if isinstance(target, dict) else None
        if not ref:
            raise ActionError("screenshots are off here, so coordinates aren't available; use a ref from read_page.")
        loc = self.page.locator(f'[data-ba-ref="{ref}"]')
        if not loc.count():
            raise ActionError(f"{ref} is stale or not found on the current page. Re-read the page to get fresh "
                              "references.")
        return loc.first

    def _guard(self, loc, action: str) -> None:
        name = loc.evaluate(NAME_JS) or ""
        if CONSEQUENTIAL.search(name):
            self.paused_for_approval = True
            raise ActionError(f"{action} {name!r} needs the candidate's approval. Stop here and reply with what you "
                              "filled and which required questions are still unanswered.")

    def _state(self) -> dict:
        def clean(s: str) -> str:
            return re.sub(r"[\x00-\x1f\x7f\u2028\u2029]", " ", s)[:4096]
        return {"type": "browser_state",
                "tabs": [{"tab_id": "tab-1", "title": clean(self.vault.redact(self.page.title())) or " ",
                          "url": clean(self.page.url), "active": True}]}

    def _on_new_page(self, new_page) -> None:
        try:
            new_page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        host = urlparse(new_page.url).hostname or ""
        if _allowed(host, self.allowed_hosts):
            self.page = new_page
            self.notes.append(f"followed a new tab to {host}")
        else:
            new_page.close()
            self.notes.append(f"closed a new tab that opened {host}")

    def _read(self, interactive: bool, scope: str | None = None) -> str:
        data = self.page.evaluate(READ_JS, {"interactive": interactive, "scope": scope, "cap": READ_CAP})
        if data is None:
            raise ActionError(f"{scope} is stale or not found on the current page. Re-read the page.")
        text = "\n".join(data["lines"]) or "(no visible elements)"
        if data["truncated"]:
            text += f"\n(output capped at {READ_CAP} characters; read a smaller part with ref, or use find)"
        return self.vault.redact(text)

    # ---- members ----
    def _m_navigate(self, url: str, tab_id: str | None = None):
        if url in ("back", "forward", "reload"):
            {"back": self.page.go_back, "forward": self.page.go_forward, "reload": self.page.reload}[url]()
        else:
            parsed = urlparse(url if "://" in url else f"https://{url}")
            host = parsed.hostname or ""
            if parsed.scheme not in ("http", "https") or not _allowed(host, self.allowed_hosts):
                raise ActionError(f"{host or url!r} is outside the sites allowed for this application.")
            self.page.goto(parsed.geturl(), wait_until="domcontentloaded")
        return [{"type": "text", "text": f"Navigated to {self.page.url}"}, self._state()]

    def _m_read_page(self, filter: str | None = None, depth: int | None = None, ref: str | None = None,
                     tab_id: str | None = None):
        return self._read(interactive=filter == "interactive", scope=ref)

    def _m_find(self, query: str, tab_id: str | None = None):
        words = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2}
        lines = [line for line in self._read(interactive=True).splitlines() if "[ref_" in line]
        scored = sorted(lines, key=lambda line: -sum(w in line.lower() for w in words))
        best = [line for line in scored if any(w in line.lower() for w in words)][:20]
        return "\n".join(best) or "No matching elements. Try read_page."

    def _m_get_page_text(self, tab_id: str | None = None):
        text = self.page.locator("body").inner_text()[:READ_CAP]
        return self.vault.redact(text) or "(the page has no visible text)"

    def _m_left_click(self, target: dict, modifiers: str | None = None, tab_id: str | None = None):
        loc = self._element(target)
        self._guard(loc, "Clicking")
        loc.click()
        self.page.wait_for_timeout(500)
        return f"Clicked element {target['ref']}."

    def _m_type(self, text: str, tab_id: str | None = None):
        try:
            value = self.vault.substitute(text)
        except KeyError as e:
            raise ActionError(f"unknown placeholder {{{{{e.args[0]}}}}}; use one of the listed placeholders.") from e
        self.page.keyboard.type(value)
        return "Typed the text."

    def _m_key(self, text: str, repeat: int = 1, tab_id: str | None = None):
        chords = [_playwright_key(chord) for chord in text.split()]
        if "Enter" in chords and self.page.evaluate("() => !!document.activeElement?.closest('form')"):
            self.paused_for_approval = True
            raise ActionError("pressing Enter inside the form could submit it. Move between fields with clicks, and "
                              "stop when the form is filled.")
        for _ in range(max(1, min(int(repeat or 1), 100))):
            for chord in chords:
                self.page.keyboard.press(chord)
        return f"Pressed {text}."

    def _m_form_input(self, target: dict, value, tab_id: str | None = None):
        loc = self._element(target)
        self._guard(loc, "Setting")
        info = loc.evaluate(INFO_JS)
        raw = str(value)
        whole = PLACEHOLDER.fullmatch(raw.strip())
        try:
            if info["tag"] == "SELECT":
                choice = self._choice(whole.group(1), info["options"]) if whole else \
                    (raw if raw in info["options"] else forms.match_option(raw, info["options"]))
                if choice is None:
                    raise ActionError("none of this dropdown's options matches; leave it for the candidate.")
                loc.select_option(label=choice)
                return f"Chose an option in {target['ref']}."
            if info["type"] == "radio" or info["role"] == "radio":
                return self._pick_radio(loc, info, whole, raw, target["ref"])
            if info["type"] == "checkbox" or info["role"] == "checkbox":
                truthy = self.vault.value(whole.group(1)) if whole else raw
                loc.set_checked(forms._canonical(truthy) == "true", force=True)
                return f"Set checkbox {target['ref']}."
            loc.fill(self.vault.substitute(raw))
            return f"Set the value of {target['ref']}."
        except KeyError as e:
            raise ActionError(f"unknown placeholder {{{{{e.args[0]}}}}}; use one of the listed placeholders.") from e

    def _choice(self, name: str, options: list[str]) -> str:
        canonical = self.vault.value(name)
        choice = forms.match_option(canonical, options)
        if choice is None:
            raise ActionError("the candidate's answer doesn't clearly match these options; leave it for them.")
        self.vault.hide(choice, name)
        return choice

    def _pick_radio(self, loc, info: dict, whole, raw: str, ref: str) -> str:
        if info["type"] == "radio" and info["name"]:
            members = self.page.locator(f'input[type="radio"][name="{info["name"]}"]')
        else:
            members = loc.locator("xpath=ancestor::*[@role='radiogroup'][1]").locator('[role="radio"]')
        labels = [members.nth(i).evaluate(NAME_JS) for i in range(members.count())]
        choice = self._choice(whole.group(1), labels) if whole else forms.match_option(raw, labels)
        if choice is None:
            raise ActionError("none of these options matches; leave it for the candidate.")
        target = members.nth(labels.index(choice))
        if info["type"] == "radio":
            target.check(force=True)
        else:
            target.click()
        return f"Answered the question at {ref}."

    def _m_scroll(self, target: dict | None = None, scroll_direction: str = "down", scroll_amount: int = 3,
                  tab_id: str | None = None):
        dy = {"down": 1, "up": -1}.get(scroll_direction, 0) * 120 * int(scroll_amount or 3)
        dx = {"right": 1, "left": -1}.get(scroll_direction, 0) * 120 * int(scroll_amount or 3)
        self.page.mouse.wheel(dx, dy)
        return f"Scrolled {scroll_direction}."

    def _m_scroll_to(self, target: dict, tab_id: str | None = None):
        self._element(target).scroll_into_view_if_needed()
        return f"Scrolled {target['ref']} into view."

    def _m_wait(self, duration: float, tab_id: str | None = None):
        self.page.wait_for_timeout(int(min(max(float(duration), 0), 30) * 1000))
        return f"Waited {duration} seconds."

    def _m_file_upload(self, target: dict, paths: list[str] | None = None, document_ids: list[str] | None = None,
                       tab_id: str | None = None):
        chosen = [Path(p).resolve() for p in paths or []]
        if not chosen or any(p not in self.upload_paths for p in chosen):
            raise ActionError("uploads are limited to the tailored resume for this application.")
        self._element(target).set_input_files([str(p) for p in chosen])
        return f"Uploaded {chosen[0].name}."


class ActionError(Exception):
    """An action the executor refused or couldn't do; Claude receives it as an error result."""
