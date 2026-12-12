"""Test helpers: stand-in HTTP responses, model outputs, and sites served inside Playwright."""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

FIXTURES = Path(__file__).parent / "fixtures"


class FakeResponse:
    def __init__(self, payload=None, text: str = ""):
        self._payload, self.text = payload, text

    def json(self):
        return self._payload

    def raise_for_status(self):
        return self


class FakeHTTP:
    """Maps URL substrings to JSON payloads or page text."""

    def __init__(self, routes: dict):
        self.routes, self.calls = routes, []

    def get(self, url, params=None, **_):
        self.calls.append(url)
        for fragment, payload in self.routes.items():
            if fragment in url:
                return FakeResponse(payload, payload if isinstance(payload, str) else "")
        import httpx
        raise httpx.HTTPError(f"no stand-in for {url}")


def serve(context, base: str, pages: dict[str, str]) -> list[str]:
    """Serve fixture HTML for URLs starting with `base`; keys are paths. Returns the list of requested URLs."""
    hits: list[str] = []

    def handler(route):
        url = route.request.url
        hits.append(url)
        path = re.sub(r"^https?://[^/]+", "", url).split("?")[0]
        body = pages.get(path)
        if body is None:
            route.fulfill(status=404, body="not found")
        else:
            route.fulfill(status=200, content_type="text/html", body=body)

    context.route(base + "**", handler)
    return hits


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def keyword_mapper(rules: list[tuple[str, str, str]]):
    """A stand-in field-mapping model: (label regex, source, key) rules, first match wins."""
    from jobagent.forms import Mapping, Mappings

    def mappings(user: str):
        payload = json.loads(user)
        out = []
        for f in payload["fields"]:
            for pattern, source, key in rules:
                if re.search(pattern, f["label"], re.I):
                    out.append(Mapping(field_id=f["id"], source=source, key=key, flag="none", confidence=0.95))
                    break
            else:
                out.append(Mapping(field_id=f["id"], source="skip", key="", flag="none", confidence=0.9))
        return Mappings(mappings=out)
    return mappings


def fake_models(monkeypatch, master: dict, mapper, answer: str = "I build reliable backend systems.") -> list:
    """Replace llm.structured / llm.text with deterministic stand-ins. Returns a log of (output type, model)."""
    from jobagent import llm, matching, tailor
    calls = []

    def structured(model, system, user, output, max_tokens=4000):
        calls.append((output.__name__, model))
        if output.__name__ == "Mappings":
            return mapper(user)
        if output.__name__ == "Tailored":
            first = master["experience"][0]
            return tailor.Tailored(summary="", gaps=["Rust"], skills=["Python", "Kafka"], entries=[
                tailor.Entry(entry_id=first["id"], bullets=[tailor.Bullet(text=b["text"], source_ids=[b["id"]])
                                                            for b in first["bullets"][:3]])])
        if output.__name__ == "Checks":
            return tailor.Checks(results=[])
        if output.__name__ == "FitScore":
            return matching.FitScore(score=90, country_code="US", matched=["Python"], missing=[], dealbreaker="",
                                     summary="Strong match.")
        raise AssertionError(f"unexpected structured call for {output.__name__}")

    def text(model, system, user, max_tokens=4000):
        calls.append(("text", model))
        return answer

    monkeypatch.setattr(llm, "structured", structured)
    monkeypatch.setattr(llm, "text", text)
    return calls


def session_for(browser, base_context=None):
    """A stand-in for BrowserSession: one context and page, plus the same browser for PDFs."""
    context = base_context or browser.new_context()
    page = context.new_page()
    return SimpleNamespace(page=page, pdf_browser=browser, context=context, fresh_context=browser.new_context)
