# Handoff: finishing on the Mac

Every feature in the spec is built and tested in a sandbox that had no package access and no Mac. What's left is to
run it for real on the owner's Mac: install the packages, run the suite with real Pydantic, run `ruff`, and make the
live checks below. Copy `assistant-spec.md` and `build-prompt.md` into `docs/spec/` first, so a later session can
read the spec and the rules it was built under. Then read `docs/BUILD_PLAN.md` (status, and the acceptance
checklist item by item) and `docs/DESIGN.md` (104 decisions, and the log of every interface verified).

## Where it stands

- 464 tests pass with no network: unit tests, HTTP stand-ins for every service, fake CLIs, real pdflatex compiles,
  real ffmpeg conversions, and Chromium tests of the voice window, the imitation Greenhouse and Workday sites, the
  structured resume's PDF, the Gmail reader, and the browser agent. They are `unittest.TestCase` classes, collected
  by pytest.
- Run here only against a small Pydantic stand-in (kept outside the repository): every test of settings, the
  assistant, the command line, and the job applier's model steps. They must pass once with real Pydantic.
- Never run here: `ruff` (line length, unused imports, and leftover markers were checked by script), Streamlit (the
  review page), and the real speech engines, Hindsight, Kev, SearXNG, Ollama, Magnitude, Claude, and Codex.

## First steps

1. Follow `docs/SETUP.md` steps 1 to 6 (they install everything, including `pip install -e '.[dev,speech]'`).
2. `pytest`: expect 464 passed. Any failure in the Pydantic-dependent tests is where real Pydantic differs from the
   stand-in; fix the code, not the test, unless the test asserts Pydantic's own wording.
3. `ruff check .`: fix what it reports, then run `pytest` again.
4. Continue with `docs/SETUP.md` from step 7.

## Live checks still owed

Each is noted where it matters in `docs/DESIGN.md`:

- **Flags and wording:** the llama-server flags on the installed build (`llama-server --help`); Claude Code's
  isolation flags (`claude --help`); Codex's `--search` placement and its usage-limit wording; OpenAI's usage field
  for cache writes.
- **Sites:** Greenhouse's, Lever's, and Ashby's confirmation wording; Workday's `data-automation-id` names; Gmail's
  row classes; the sender domains of real verification emails; the SimplifyJobs branch. Every adapter starts
  untrusted, so the first real applications wait in review either way.
- **Mac specifics:** Messages' `attributedBody` decoding against the real database; the Tailscale CLI path from the
  Mac app; the review page under real Streamlit; the speech engines' first downloads and warm-up.
- **Live conversation:** listen to a persona voice built from a recording (decision 100); Converse in Safari
  (a 24 kHz AudioContext and the worklets); whether speakers' echo causes false handoffs (headphones are advised), and
  the loudness threshold for utterances (`SPEECH_RMS` in `voice/duplex.py`); how long a handoff takes (transcription
  plus the brain).
- **Services:** Hindsight's provider settings (point it at llama-server as an OpenAI-compatible provider) and its
  `--host 127.0.0.1`; Kev on port 9931; Magnitude's address.

## Conventions to keep

- Every external service sits behind one module; everything a module depends on comes in as an argument (clocks,
  fetchers, backends, binaries), so tests use stand-ins (`tests/helpers.py`, `tests/voice_fakes.py`,
  `tests/sites.py`, `tests/fixtures.py`).
- Browser tests live in `*_browser.py` files (marked `browser` by `tests/conftest.py`) and poll from Python, because
  the window's Content-Security-Policy blocks Playwright's in-page eval.
- Errors are plain sentences that say what to do. Messages and logs never contain answers, contact details, codes,
  or keys. Personal values never reach a model.
- Fail safe: when something is ambiguous or a model returns nothing usable, ask the owner, revert, or wait.
