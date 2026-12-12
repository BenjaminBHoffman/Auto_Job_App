from __future__ import annotations

from types import SimpleNamespace

import pytest

from jobagent.agent.executor import NOT_EXECUTED, ActionError, Executor, Vault, _playwright_key, registrable

from helpers import fixture, serve


def test_vault_swaps_placeholders_in_and_values_out(profile, bank, job):
    vault = Vault(profile, bank, job)
    assert vault.substitute("Mail {{contact.email}}") == "Mail jordan.rivera@example.com"
    assert vault.substitute("{{work_auth.authorized}}") == "Yes"
    assert vault.redact("Reach me at jordan.rivera@example.com") == "Reach me at {{contact.email}}"
    with pytest.raises(KeyError):
        vault.substitute("{{contact.ssn}}")


def test_small_helpers():
    assert registrable("careers.acme.com") == "acme.com"
    assert _playwright_key("ctrl+a") == "Control+a" and _playwright_key("enter") == "Enter"


@pytest.mark.browser
def test_executor_guardrails(profile, bank, job, tmp_path):
    from playwright.sync_api import sync_playwright
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    other = tmp_path / "other.pdf"
    other.write_bytes(b"%PDF-1.4")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        serve(context, "https://apply.initrode.com/", {"/": fixture("agent_form.html")})
        page = context.new_page()
        ex = Executor(page, Vault(profile, bank, job), {"initrode.com"}, {resume})
        ex.handle("navigate", {"url": "https://apply.initrode.com/"})
        listing = ex.handle("read_page", {"filter": "interactive"})
        refs = {line.split('"')[1]: line.split("[")[1].split("]")[0] for line in listing.splitlines() if "[ref_" in line}
        assert "(empty)" in listing

        ex.handle("form_input", {"target": {"type": "ref", "ref": refs["Email address"]}, "value": "{{contact.email}}"})
        assert page.input_value("#email") == "jordan.rivera@example.com"
        after = ex.handle("read_page", {})
        assert "jordan.rivera@example.com" not in after and "(filled)" in after
        assert "{{contact.email}}" in ex.handle("get_page_text", {})           # the echo on the page is redacted

        ex.handle("form_input", {"target": {"type": "ref", "ref": refs["Gender"]},
                                 "value": "{{self_identification.gender}}"})
        assert page.eval_on_selector("#gender", "e => e.value") == "Decline to self-identify"
        ex.handle("form_input", {"target": {"type": "ref", "ref": refs["Yes"]}, "value": "{{work_auth.authorized}}"})
        assert page.is_checked('input[name="auth"][value="y"]')

        with pytest.raises(ActionError, match="approval"):
            ex.handle("left_click", {"target": {"type": "ref", "ref": refs["Submit application"]}})
        with pytest.raises(ActionError, match="approval"):
            ex.handle("left_click", {"target": {"type": "ref", "ref": refs["I agree to the terms"]}})
        page.focus("#email")
        with pytest.raises(ActionError, match="Enter"):
            ex.handle("key", {"text": "Enter"})
        with pytest.raises(ActionError, match="outside"):
            ex.handle("navigate", {"url": "https://evil.example.com/"})
        with pytest.raises(ActionError, match="limited"):
            ex.handle("file_upload", {"target": {"type": "ref", "ref": refs["Resume"]}, "paths": [str(other)]})
        ex.handle("file_upload", {"target": {"type": "ref", "ref": refs["Resume"]}, "paths": [str(resume)]})
        assert ex.paused_for_approval and page.evaluate("document.body.dataset.submitted") is None

        calls = [SimpleNamespace(id="a", name="left_click", input={"target": {"type": "ref", "ref": "ref_999"}}),
                 SimpleNamespace(id="b", name="type", input={"text": "hello"})]
        results = ex.run_batch(calls)
        assert results[0]["is_error"] and "stale" in results[0]["content"]
        assert results[1]["content"] == NOT_EXECUTED and results[1]["toolset_name"] == "browser"
        browser.close()
