# Build plan

This is the working plan for rebuilding the assistant described in `assistant-spec.md` (version 5). It is kept
current as the build moves. Requirement IDs (FR-…, NFR-…) refer to the spec; "§" refers to its sections.

## Status

| Phase | State | Proof |
| --- | --- | --- |
| 1. Foundations | **Done.** Every core module, settings, services, the `assistant` command, the doctor, and every model backend: local, OpenAI, Codex, Ollama, Magnitude, the Anthropic API, Claude Code, and decision models. | `python -m unittest discover -s tests -t .` (also collected by `pytest`); the Pydantic-dependent tests ran here against a stand-in. |
| 2. The voice core | **Done.** The task queue, the voice server and window, routing and the brain, serving and Terminal chat, and the speech engines: `speech.py` (Parakeet, else faster-whisper, with ffmpeg), `tts.py` (Kokoro), `wakeword.py` (openWakeWord). | `test_voice_server`, `test_voice_browser`, `test_assistant`, `test_speech` |
| 3. The job applier | **Done.** Discovery (feeds, lists, alerts, Hacker News), filtering, fit scoring, LaTeX and structured tailoring with claim checks, field mapping, answer tiers, the Greenhouse, Lever, Ashby, and Workday adapters, codes, accounts, the gate, the review screen, answering by voice, inbox updates, decision models, model comparison, the browser agent, and every `assistant jobs` command. | `test_jobs`, `test_flow_browser`, `test_workday_browser`, `test_tailoring`, `test_review`, `test_inbox`, `test_leads`, `test_decisions`, `test_evaluate`, `test_structured_browser`, `test_agent_browser`, and the earlier Phase 3 tests |
| 4. Research | **Done.** `research/config.py`, `search.py` (SearXNG and page reading), `plugin.py` (quick answers with sources, in-depth reports, Local Deep Research as an option), `cli.py` (`assistant research setup`, `ask`, `report`). | `test_research` |
| 5. Agency | **Done.** Tasks, the watcher, goals, reports, the brief, notifications, memory. | `test_tasks`, `test_triggers`, `test_goals`, `test_artifacts`, `test_memory`, `test_assistant` |
| 6. Learning | **Done.** `core/learning.py` (Hindsight banks, recall, weekly suggestions, consent), the jobs capability's outcome listener, notes retained, recall merged into the brain, the doctor's check. | `test_learning` |
| 7. Remote access | **Done.** Pairing, device keys, bearer keys for Siri, the allow-list, push, `assistant remote` and `assistant devices`. | `test_remote`, `test_voice_server`, `test_cli` |
| 8. Docs and packaging | **Done.** `SETUP.md` (23 steps), `PLUGINS.md` with the tested `examples/notes-plugin`, `requirements.txt`, the diagrams, the LaunchAgents and `assistant init --launch-agents`. | `test_docs`, `test_launchd` |

All 464 tests pass (`python -m unittest discover -s tests -t .`, also collected by `pytest`), with the six browser tests passing in five consecutive runs, with
no resource warnings in dev mode (`-X dev`), and again from a fresh extraction of the zip.

**Built ahead of order.** In session 3 the owner chose to keep building in the sandbox, so the modules of later
phases that need no Pydantic were built early, each with its tests, while Phase 1's Pydantic modules wait. A phase
still counts as done only when all its modules are in and its suite passes; the order of the remaining work is
unchanged.

**The Pydantic stand-in.** This sandbox still can't install packages. From session 8 on, code that needs Pydantic is
written to Pydantic v2's real API and exercised here against a small stand-in kept outside the repository (it is not
shipped). Those tests must be run once with real Pydantic on the Mac; until then, treat them as unproven there.

**Why Phase 1 was split.** The sessions so far ran in a sandbox with no package access: `pydantic`, `pytest`, `ruff`,
and the macOS tools could not be installed. Everything that could be proven there with the standard library (plus
PyYAML, which was present) was built and tested; everything that needs Pydantic waits, rather than shipping code
that has never run. Without ruff, line lengths (120), unused imports, and leftover markers were checked by script;
`ruff check` must still run once packages can be installed.

**Session log.**
- Session 1: read the spec, verified the 2026 interfaces this phase codes to (docs/DESIGN.md has the log), wrote
  this plan and the first modules.
- Session 2: wrote the tests and `llm.py` and `openai_models.py`. Review and tests found and fixed: memory changes
  that could overwrite unsynced `memory.md` edits, a modification-time check that could miss edits, redirects to
  non-http schemes, telemetry counting failed calls as unpriced, long-context pricing of cached input, phone
  numbers with spaces being mistaken for codes, and a half-second shutdown delay in the test stand-ins (the suite
  went from 18 s to 3 s).
- Session 3: built the task queue, the watcher, reports, goals, remote access, the ATS score, and the submit gate,
  and verified Tailscale Serve's identity headers and `tailscale status --json`. Tests found and fixed: a failing
  source whose window slid forward on each retry (it now keeps its start), and an impossible ISO date (month 13)
  crashing while the error message was built.
- Session 4: built the voice server and the window, with browser tests in real Chromium fed speech-like audio, and
  checked how Tailscale Serve forwards requests. Found and fixed: a test helper that never sent the empty Host it
  claimed to; and the CSP proved strict enough to block Playwright's in-page polling, so the tests poll from Python
  and the CSP stays as it is. The window was reviewed in screenshots, light and dark.
- Session 5: built history, the LaTeX placeholders and sandboxed compile, code extraction, option matching, and run
  control, after re-reading the spec's FR-G sections. Probed pdflatex first: kpathsea honours `openin_any=p` from the
  environment, absolute reads fail, and `\write18` runs nothing. Tests found and fixed: a code followed by a comma
  was ignored, and a refused file read was reported only as "Emergency stop" (kpathsea writes the reason to
  pdflatex's output, not the log).
- Session 6: verified the Greenhouse, Lever, and Ashby feeds and the SimplifyJobs list against their documentation,
  then built discovery and the LaunchAgent generator. All their tests passed on the first run; the assertions were
  reviewed to make sure they pin down exact behaviour rather than merely running the code.
- Session 7: built field reading and filling and the Greenhouse adapter, against an imitation Greenhouse site in
  Chromium. Writing the site exposed a combobox flaw (typed search text would have been submitted when no option
  fit), fixed before the tests ran. Wrote docs/HANDOFF.md for continuing on the Mac.
- Session 8: the owner's Mac is an M4 Max with 64 GB and over 100 GB free, so the spec's defaults stand. Built
  settings, service wiring, notifications, the brief, the doctor, the `assistant` command, and the assistant's
  routing, brain, and core actions; then the jobs settings and examples, filters, fit scoring, and the jobs
  capability. Tests found a test mistake (recent turns legitimately mention a note that recall correctly left out),
  an assertion that couldn't fail, and a privacy test that checked too little; all fixed.
- Session 9: built applying: tailoring's checks and fix rounds, term extraction, mapping, answer tiers, the review
  queue, the browser profile, and the pipeline. The end-to-end acceptance test passes: review, approval, then
  submission on the next run, with no profile value in any prompt. Tests found two real problems (a correct
  country-group mapping was discarded; an unreachable model failed a whole application instead of handing its fields
  to the owner), both fixed with regression tests.
- Session 10: built the review screen's rules and page, answering by voice, the code readers, Keychain accounts,
  and the Lever, Ashby, and Workday adapters, with an imitation Workday tenant. The Workday acceptance tests passed
  on the first run. A test found that spoken numbers ("five to seven years") didn't match choices; fixed. Then inbox
  updates, where reading the history's record type first caught a wrong field name before any test ran.
  A test that failed once in six runs was traced and fixed: it recorded an application before setting the goal
  that counts it, and passed only when both fell in the same second.
- Session 11: verified the /v1/systemone format against llama.cpp's announcement, then built decision models,
  model comparison, structured mode, and leads from alert emails and Hacker News. Tests caught a wrong field name
  (ModelRef has `model`, not `name`); trimming an overlong page was made about four times faster by halving; and the
  structured resume check now really requires one page.
- Session 12: verified SearXNG's search API, Local Deep Research's Python API, and Hindsight's client, then built
  research (Phase 4) and learning (Phase 6). The research tests passed on the first run; a learning test had an
  assertion that couldn't fail, made real before it counted.
- Session 13: verified parakeet-mlx, mlx-audio's Kokoro, openWakeWord, Claude Code's flags (secondary sources), and
  Anthropic's browser use tool (its documentation), then built the speech engines, the Ollama, Magnitude, Anthropic,
  and Claude Code backends, and the browser agent. Tests caught a wrong field name (`json_schema`), a test's frame
  count, and a startup moment that logged a traceback for an expected state; all fixed.
- Session 14: wrote SETUP.md (23 steps, every command checked against the real parser), PLUGINS.md around the tested
  example plug-in, requirements.txt, and the diagrams; added `assistant init --launch-agents` and the spec's
  `research deep` name. Every feature in the spec is now built; what remains is the live checks in HANDOFF.md.
  A test that failed once in four fresh runs was the earlier goal-order mistake, repeated in the example plug-in's
  test; fixed and checked over 25 runs.
- Session 15: the owner's first `pytest` on the Mac failed 4 subtests in 2 tests. The LaTeX sandbox let a compile read a
  file in macOS's temporary folder (an inherited TEXMFOUTPUT); it's now pinned and backed by a recorder check that
  doesn't depend on TeX's configuration. Chromium's Mac fonts produced the "ﬂ" ligature in extracted text; text is
  now normalized and structured resumes avoid ligatures. Three regression tests added.
- Session 16: on the Mac, the sandbox fix broke one test: setting TEXMF_OUTPUT_DIRECTORY made TeX Live 2024+ treat it as
  --output-directory, so errors named the resume by its absolute path and the parser missed the line. The variable
  is now removed instead, and the parser accepts any path. Two regression tests added.
- Session 17: the local model now sleeps when idle. Speech recognition failed on the owner's Mac: MLX models were
  loaded on one thread and used on request threads ("There is no Stream(gpu, 0) in current thread"). Each engine now
  runs every model call on its own worker thread; a test with an MLX-like model reproduces the failure without the
  fix. Errors now carry their reason, and the window no longer blames the connection for the Mac's own errors.
- Session 18: live conversation. Researched PersonaPlex (NVIDIA), its MLX port PersonaPlex Edge, and the open-jarvis
  and open-ultron projects; built personas (Jarvis first, swappable files, a rights rule for recordings), the engine
  host (Edge unchanged, in its own environment, plus persona voices from recordings), a dependency-free WebSocket
  layer, the bridge with the handoff to the assistant for actions, and the window's Converse mode, tested end to end
  with a fake engine, including in Chromium.

## How each phase ends

A phase is done only when the whole suite passes, `ruff check` is clean at a line length of 120, and this file and
`docs/DESIGN.md` record what changed. Tests never touch the network: every external service has a stand-in
(NFR-9.1). Browser tests are marked `browser` and drive real Chromium with fake media (NFR-9.2).

## Phase 1: Foundations

| Module | Requirements | State |
| --- | --- | --- |
| `pyproject.toml`, `src/assistant/` layout | NFR-8.1 (the core never imports a capability) | done |
| `core/fsutil.py`: atomic writes, private files | build rules (atomic state writes), NFR-2.3 | done |
| `core/net.py`: the one HTTP client | NFR-4.5 (timeouts), NFR-9.1 | done |
| `core/redact.py`: `scrub()` | NFR-1.3 | done |
| `core/actionlog.py`: append-only log, source context, listeners | FR-I2, FR-D5, NFR-7.4 | done |
| `core/telemetry.py`: calls table, prices, `timed()`, `tag()`, `report()` | FR-I3, NFR-5.1, NFR-5.2 | done |
| `core/memory.py`: SQLite notes, BM25, `memory.md` sync | FR-C1, FR-C2, FR-C3 | done |
| `core/plugin.py`: results, `Action`, `Plugin`, `load_plugins`, `number` | FR-F1, FR-F2, FR-B1 (pattern matching) | done |
| `core/yamledit.py`: `set_scalar()` keeping comments | NFR-8.4 | done |
| `core/modelref.py`: the model-string grammar | §6.4 | done |
| `core/llm.py`: fallback lists, `strict()`, `text/chat/structured`, the local backend | §6.2, §6.4, NFR-7.1, FR-B6 | done |
| `core/openai_models.py`: Responses API and Codex CLI | §6.3, NFR-1.4, NFR-5.3 | done |
| `core/claude_models.py`: Anthropic SDK and `claude -p` | §6.6 | to do (verify flags first) |
| Ollama and Magnitude backends in `llm.py` | §6.4 | to do (verify Magnitude first) |
| `core/settings.py`: home layout, `CoreSettings`, `load_dotenv`, `ConfigError` | NFR-8.3, NFR-2.3, §7.2, §7.3 | to do (needs Pydantic) |
| `core/services.py`: `start()` wiring | §6.3 (key loading), FR-I2, FR-I3 | to do |
| `cli.py`: `assistant init / memory / log / telemetry / plugins`, exit code 2 on config errors | §7.8, FR-C1, FR-I2, FR-I3 | to do |
| `core/doctor.py` skeleton: models de-duplicated, port free | FR-I1 | to do |

Tests that prove it: `test_fsutil_net`, `test_redact`, `test_actionlog`, `test_modelref`, `test_telemetry`,
`test_memory`, `test_plugin`, `test_yamledit`, `test_llm`, `test_openai` (done, 137 tests); `test_config`, `test_cli`,
`test_claude_code`, and a Pydantic round-trip of `Intent` (to do). The privacy part of §11 starts here: redaction keeps dates, salaries, and job IDs.

## Phase 2: The voice core

| Module | Requirements |
| --- | --- |
| `voice/assistant.py`: routing (dialog, then confirmation, then instant commands, then the brain), core actions, `_present`, 12 turns kept and 6 shown to the brain | FR-B1 to FR-B6, FR-A4, §7.4 |
| `core/tasks.py`: `TaskRunner` with a parallel limit, a queue, de-duplication, and the action-log source carried into workers | FR-B5, NFR-7.4 |
| `voice/server.py`: every endpoint in §7.5; Host, token, Origin, CSP, `nosniff`, a 25 MB cap; `voice.json` at chmod 600; push refused for remote requests | NFR-2.1, NFR-2.2, NFR-2.3 |
| `voice/page.html`: endpointing (300 ms calibration, 1.2 s quiet, 7 s no-speech, 30 s cap), Kokoro by the sentence with one prefetched, follow-up listening, barge-in (5 of the last 8 checks at 50 ms), hands-free, quick replies, light and dark themes, PWA manifest | FR-A1, FR-A3 to FR-A7, FR-A9, NFR-10 |
| `voice/speech.py`, `voice/tts.py`, `voice/wakeword.py` behind adapters; background warm-up | FR-A2, FR-A3, FR-A7, NFR-4.4 |
| `assistant voice --serve / --text` | FR-A8 |

Tests: routing order, confirmations (yes, no, anything else), dialogs never reaching a model, instant commands
under 100 ms with no model call (NFR-4.1), two tasks in parallel and a third queued, and every server security check.
Browser tests (`browser`): links render escaped, Kokoro is requested per sentence, the page listens after a
question, barge-in with a speech-like WAV via `--use-file-for-fake-audio-capture`, and the wake word starts listening.

## Phase 3: The job applier

| Modules | Requirements |
| --- | --- |
| `discovery.py` (Greenhouse, Lever, Ashby feeds; SimplifyJobs lists; alert emails; HN via Algolia), `matching.py` | FR-G1, FR-G2, FR-C4 |
| `latex_tailor.py` (placeholders, pdflatex, page count, claim checks, fix rounds), `tailor.py` (structured mode, citations, HTML to PDF), `ats.py` (cached terms, whole-term matching, ceiling) | FR-G3, FR-G4, FR-G5, NFR-1.2, NFR-3.1, NFR-3.2 |
| `forms.py`, `kev.py`, `core/decisions.py` (Kev's `/v1/systemone`) | FR-G6, §6.5, NFR-1.1 |
| `codes.py`, `accounts.py` (Keychain behind an adapter) | FR-G7, FR-G8 |
| `gating.py`, `review*.py` (Streamlit), `actions.py` (answering by voice) | FR-G9, FR-G10, FR-G11 |
| `applied.py`, `inbox.py`, `history.py`, `control.py`, `evaluate.py`, `doctor.py` | FR-G12 to FR-G14, FR-G17, FR-I1 |
| `adapters/` (Greenhouse, Lever, Ashby, Workday), `browser.py`, the optional `agent/` | FR-G15, FR-G16, NFR-2.5 |

Tests: every gate condition blocks and hard reasons stand after approval; privacy tests proving that no personal
value reaches any prompt during mapping, tailoring, or inbox reading; placeholders are restored; codes never reach
a model; end-to-end runs on imitation Greenhouse (queued, approved, submitted next run) and Workday sites (account
creation and submission; sign-up stops without recorded consent).

## Phase 4: Research

`plugins/research/` with `search.py` (SearXNG JSON) behind an adapter; pages read in parallel (4 workers, 15 s each),
text capped at 6,000 characters and scrubbed; `Answer{say, answer, used}` with [n] citations; in-depth reports saved
as artifacts (`core/artifacts.py` storage lands here); the optional Local Deep Research engine with the built-in
pipeline as the fallback; `assistant research setup`. Requirements: FR-H1 to FR-H4, NFR-4.5. Tests: answers cite
only the sources used, deep reports are saved, LDR is used when chosen, and both SearXNG failures are explained.

## Phase 5: Agency

`core/triggers.py` (deliver-once, 2,000 keys), `core/goals.py` (metrics by wording, number words, plain-language
due dates), artifact listing and `/artifacts/<name>`, `core/brief.py` (compose, deliver, token-protected push),
`core/notify.py` (osascript, ntfy). Requirements: FR-E1 to FR-E5. Tests: events notify once, goals parse dates and
count progress, `memory.md` edits sync both ways, and reports are listed and linked.

## Phase 6: Learning

`core/learning.py`: `available()`, `retain()`, `recall()`, `reflect()` behind the Hindsight client; the action-log
listener that turns outcomes into experiences; weekly reflection into at most 3 pending suggestions; accept and
dismiss. Requirements: FR-C5, NFR-1.6. Tests: outcomes are retained without personal data, suggestions stay pending
until accepted, accepting creates a memory, and with learning off or unreachable nothing changes.

## Phase 7: Remote access

`core/remote.py`: pairing codes (`ABCD-EFGH`, 10 minutes, 5 tries), device keys as SHA-256 hashes compared in
constant time, bearer keys for Siri, `allowed_logins`, `tailscale status --json`; the pairing page; `assistant remote`
and `assistant devices`. Requirements: FR-D1 to FR-D6, NFR-2.2. Tests: every remote item in §11.

## Phase 8: Docs and packaging

`docs/SETUP.md` (from a fresh Mac to Siri Shortcuts; every LaunchAgent parsed by `plistlib` in a test, and
`plutil -lint` in the guide), `docs/PLUGINS.md` built around `examples/notes-plugin` with its tests (FR-F3),
`docs/DESIGN.md`, `README.md`, `requirements.txt` generated from `pyproject.toml`, and a final zip with one root
folder. Requirements: FR-I4, FR-I5, NFR-11.

## External interfaces

Each one sits behind a single adapter module. "Verified" means checked against current official documentation
in this build; details and sources are in `docs/DESIGN.md`.

| Interface | Phase | State |
| --- | --- | --- |
| OpenAI Responses API, strict structured outputs, error codes | 1 | verified (differences recorded) |
| `gpt-6.2-sol`, `gpt-6-luna`: IDs, prices, effort values | 1 | verified |
| Codex CLI (`codex exec` flags, `--json` usage events) | 1 | verified, except where `--search` goes and the usage-limit wording |
| llama-server (OpenAI-compatible chat, `response_format`, `-np`, reasoning flags) | 1, 8 | verified (Engram flags missing from the spec) |
| Qwen4-35B-A3B and Unsloth's `UD-IQ4_XS` GGUF | 1, 8 | verified |
| Claude API (structured outputs, API version header), Claude Code CLI | 1 | partly verified; CLI flags and effort placement before coding |
| Kev decision models (`/v1/systemone`) | 3 | verified |
| Hindsight client and server | 6 | verified (bind host and provider names differ from the spec) |
| Magnitude | 1 | to verify |
| SearXNG JSON API, Local Deep Research | 4 | to verify |
| mlx-audio Kokoro, parakeet-mlx, openWakeWord | 2 | to verify |
| Tailscale Serve and its identity headers; `tailscale status --json` | 7 | verified (the macOS app's CLI path is still to check) |
| Playwright with fake media flags | 2, 3 | verified in use: `--use-file-for-fake-audio-capture` drives endpointing and barge-in in Chromium 158 |
| Greenhouse, Lever, Ashby feeds; SimplifyJobs | 3 | verified (the SimplifyJobs branch is still to check live) |
| Hacker News "Who is hiring" (Algolia API) | 3 | to verify |
| Claude's browser tool for the optional agent | 3 | to verify that it exists in this form |

## Risks

1. **Environment.** Without package access, nothing that needs Pydantic can run. The remaining phases need an
   environment that can install dependencies and, for live checks, macOS (Keychain, `osascript`, launchd, MLX).
2. **Memory (NFR-6.1).** The spec's `llama-server` command lacks the flags that keep Qwen4's Engram table on the
   SSD (`--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU`, per Unsloth's guide). Without them the
   model may need about 30 GB instead of 20. SETUP.md must include them, and the doctor should measure memory.
3. **Hindsight binds to `0.0.0.0` by default.** The LaunchAgent must pass `--host 127.0.0.1` (NFR-2.1), and the
   doctor should check what each port listens on.
4. **Cost estimates.** OpenAI now bills cache writes separately; the usage field that reports them is not yet
   confirmed, so estimates leave out the write premium until it is.
5. **Codex route.** The usage-limit message is matched by wording, which needs a live check; the child process gets
   no `OPENAI_API_KEY`, so the route can only use the ChatGPT plan it was chosen for.
6. **Prompt injection** through postings, emails, and pages. Mitigated by marking data in every prompt, the fixed
   action registry, schema validation, and the submit gate; the browser agent stays off by default.
7. **Browser-test timing** (barge-in, endpointing). Thresholds are deterministic; any flaky test is run repeatedly
   to prove the cause before it is fixed.
8. **Imitation sites** can drift from real Greenhouse and Workday; every adapter starts untrusted (FR-G9).
9. **iOS** may block the microphone in Home Screen web apps; Safari itself is the fallback (§10.2).

## Acceptance checklist (§11) to tests

| §11 item | Phase | Tests |
| --- | --- | --- |
| `pytest` passes with no network | all | whole suite |
| `assistant init`, then `assistant doctor`, with no traceback | 1 | `test_cli` |
| Privacy: no personal value in prompts; placeholders restored; redaction | 1, 3, 4 | `test_redact`, `test_latex` (done: placeholders hide every form and restore exactly; a leak stops the send; codes never meet a model); `test_forms` mapping, `test_inbox`, `test_research` (to do) |
| The submit gate | 3 | `test_gating` (done) |
| End-to-end on imitation sites | 3 | `test_flow` (browser) |
| The voice window | 2 | `test_voice_browser` (done: safe links, a voice request per sentence, listening after a spoken question, barge-in, short sounds ignored, the wake word) |
| Remote access | 7 | `test_remote`, `test_voice_server` (done: pairing page, wrong codes, secure cookie, key and token, bearer keys, allow-list, revocation, local-only push, escaped reports) |
| Agency | 2, 5 | `test_tasks`, `test_triggers`, `test_goals`, `test_artifacts`, `test_memory` (done) |
| Learning | 6 | `test_learning` |
| Research | 4 | `test_research` |
| Docs | 8 | `test_docs` (plists, the example plug-in) |

## Acceptance checklist, item by item

Every item in the spec's acceptance checklist (§11) has tests. They all pass here; those that need Pydantic ran
against the stand-in described above and must pass once more with real Pydantic on the Mac.

| Item | Tests |
| --- | --- |
| `pytest` passes with no network; stand-ins for every service; browser tests marked | the whole suite (`tests/conftest.py` marks `*_browser.py`) |
| `assistant init`, then `assistant doctor`, with no traceback and every failure naming its fix | `test_cli.InitAndDoctorTests` |
| Privacy: no personal value in mapping, tailoring, inbox, or research prompts | `test_flow_browser`, `test_tailoring`, `test_jobs`, `test_inbox`, `test_leads`, `test_research`, `test_agent_browser` |
| Privacy: placeholders restored after tailoring | `test_tailoring`, `test_latex` |
| Privacy: redaction removes codes, cards, IDs, and tokens, and keeps dates, salaries, and job IDs | `test_redact` |
| The submit gate blocks every FR-G9 condition, and hard reasons stand after approval | `test_gating` |
| Greenhouse: to review, approved, submitted on the next run | `test_flow_browser` |
| Workday: account creation and submission; a sign-up stops without consent | `test_workday_browser` |
| The voice window: links, Kokoro per sentence, listening again, barge-in, the wake word | `test_voice_browser`, `test_speech` |
| Remote access: pairing, wrong codes, secure cookie, key and token, bearer keys, allow-list, revocation, local-only push, escaping, paths | `test_voice_server`, `test_remote` |
| Agency: parallel tasks and a queue, events once, goals and progress, `memory.md` sync | `test_tasks`, `test_triggers`, `test_goals`, `test_memory` |
| Learning: outcomes without personal data, pending suggestions, accepting makes a memory | `test_learning` |
| Research: only cited sources, reports saved, Local Deep Research when chosen, SearXNG problems explained | `test_research` |
| Docs: `SETUP.md` from a fresh Mac, every LaunchAgent a valid plist, `PLUGINS.md`'s example tested | `test_docs` (runs the example's own tests too), `test_launchd` |
