# Design

This records how the assistant is built, where it differs from `assistant-spec.md` (version 5), and why. Sections
6 to 8 of the spec are a strong default; every departure below meets the binding requirements (sections 4 and 5)
and says what it gains. Requirement IDs refer to the spec.

## Shape

The assistant is a core that capabilities plug into (FR-F1). The core owns the shared services: memory, the
action log, telemetry, model calls, redaction, and (in later phases) the task queue, triggers, goals, artifacts,
the brief, and remote access. Capabilities import from the core; the core finds capabilities by name at run time
and never imports one (NFR-8.1).

Three rules shape every module:

- **One adapter per external service** (NFR-8.2). Today that is `net.py` for HTTP, `llm.py` for local
  OpenAI-compatible servers, and `openai_models.py` for OpenAI and Codex. A change in an outside API is fixed in
  one place.
- **Dependencies come in as arguments.** Clocks, sleeps, backends, file paths, and binaries are parameters with
  sensible defaults, so tests substitute stand-ins without patching internals.
- **Fail safe.** When a model gives nothing usable, the result is empty and the caller asks, reverts, or waits
  (NFR-3.3). Errors are plain sentences that say what to do (NFR-8.5).

## Decisions and departures from the spec

1. **Tests are `unittest.TestCase` classes, collected by pytest.** Pytest stays the runner (`pytest`, `-m browser`,
   the marker registered in `pyproject.toml`), but the suite also runs with no test dependencies at all
   (`python -m unittest discover -s tests -t .`). That let the foundations be proven in a sandbox with no package
   access, and it costs nothing on the Mac.
2. **Backends return token usage in their result** instead of through a thread-local variable (spec §6.4). The
   value travels with the call, so it can't be read by the wrong call on a reused thread, and tests check it
   directly.
3. **`LLM.structured()` takes a JSON Schema and a `parse` function** rather than importing Pydantic itself. With a
   Pydantic model the call is `schema=Model.model_json_schema(), parse=Model.model_validate`. The model-calling
   layer stays independent of the validation library, and a reply that fails validation hands over to the next
   model like any other unusable reply.
4. **Reading OpenAI responses.** Only `message` items whose `phase` is absent or `final_answer` are read. GPT-6
   models can send commentary messages too, and joining every message (as the spec says) could mix commentary
   into JSON. Incomplete responses are discarded rather than used truncated.
5. **OpenAI billing errors.** OpenAI now reports a billing problem on HTTP 429 with `type: insufficient_quota` and
   a specific code: `credit_balance_exhausted`, `organization_spend_limit_exceeded`, `project_spend_limit_exceeded`,
   `api_key_spend_limit_exceeded`, or `organization_usage_limit_exceeded`. All of them, and any code under that
   type, raise `PlanLimitReached` before any retry logic runs; ordinary 429s retry and honor `Retry-After`
   (capped at 60 s). Checking only `code == insufficient_quota`, as the spec says, would retry an empty account.
6. **No retry after a timeout.** A request that timed out may already have been processed and billed, so only
   connection failures (where nothing was sent) are retried.
7. **Provider messages are scrubbed** before they appear in errors or logs, and the 401 message never includes
   OpenAI's text, which echoes part of the key.
8. **The Codex route** adds `--json` so token usage can be read from `turn.completed` events (with `-o` alone it is
   lost). The child process gets no `OPENAI_API_KEY`, so the route can only use the ChatGPT plan it was chosen for
   and can't silently bill the API key.
9. **Grammar-enforced schemas.** llama-server turns a JSON Schema into a grammar; the model never sees the field
   descriptions, and number bounds aren't enforced. So the local backend also puts the schema in the system prompt
   (`sees_schema = False`), and every result is validated in code.
10. **`strict()` refuses what strict mode can't express faithfully**: recursion, non-local references, a top level
    that isn't an object, and objects with free-form keys. Silently forcing `additionalProperties: false` on a
    dictionary field would make the model return empty dictionaries forever. References are inlined (OpenAI
    accepts `$defs`, but grammar converters vary), which keeps one schema portable to every provider.
11. **Model strings fail early.** A string without a prefix must be a Claude model ID (`claude-...`); `gpt-6.2-sol`
    without `openai/` is a configuration error with a suggestion, not a request to Anthropic. Effort levels are
    checked against the documented set, only on providers that take one, and `gpt-6.2-sol@none` is refused before
    any money is spent.
12. **Redaction does more than the spec lists** (NFR-1.3): API keys with known prefixes, passwords written after
    "password", standalone opaque tokens, and passwords in link user-info are also removed. Codes count only within
    seven words of a trigger word in the same sentence, and a protecting label ("Job ID", "Order number", "#")
    keeps an ID. UUIDs and readable slugs stay, because Lever, Ashby, and Workday use them in public job links that
    the posting extractor must return unchanged.
13. **Memory notices file edits by content hash**, not modification time (FR-C3). Two writes within one clock tick
    share a modification time, so a time-based check can miss an edit; a hash can't. Every change syncs the file
    first, so `forget` never overwrites a line the owner just typed. The first sync between a database and a file
    only adds, so a stale or migrated `memory.md` can't wipe notes.
14. **YAML edits are line edits verified by re-parsing** (NFR-8.4), instead of a round-trip library. The edited
    text must parse to the original data with only the target value changed, or nothing is written. Unusual
    layouts are refused with a message, never guessed at.
15. **One HTTP client on the standard library** (`urllib`): every call needs a timeout, bodies are size-capped, only
    http and https are opened (redirects included), and loopback requests never go through a proxy.
16. **Telemetry prices** are the December 2026 list prices. Two honest gaps: the cache-write premium is left out
    until the usage field that reports written tokens is confirmed, and above 272K input tokens all input (cached or
    not) is doubled, so the estimate errs high. Models without a known price get no estimate, never a guess.
17. **Vague amounts aren't numbers.** `number("a few")` is `None`, so an action that would change something asks
    instead of guessing.

18. **Queued tasks keep their own context.** The context (the action-log source, the telemetry tag) is captured
    when a task is submitted, not when it starts, because a waiting task is started by whichever worker thread
    frees up, and that thread carries the previous task's context. `wait()` also waits for the end-of-task report,
    so a caller never sees "idle" before the owner has been told.
19. **The watcher keeps no shared state with the brief.** `info` events are only marked seen; the brief gets the
    same news from each capability's `brief()`, which owns that data. That avoids two processes (the voice server's
    watcher and `assistant brief`) writing one file. Each source has its own window, and a failing source keeps
    its window's start, even before its first success, so nothing is skipped. Delivery is at least once: a crash
    between delivering and saving could repeat one notification, which is better than losing one.
20. **Goals ask rather than guess.** "May" counts as a month only after a preposition ("by May"), so "I may get an
    offer" sets no date. Vague counts ("a few"), metric ties, and dates already past are questions back to the
    owner. "February" means the end of the coming February.
21. **Report names are ASCII and can't leave the folder**: no slash, no leading dot, and the resolved path must be
    inside `data/artifacts/`, which also stops symbolic links; a rebuilt index skips links.
22. **Remote access details.** Pairing codes avoid 0, O, 1, I, L, and U. A device name is checked before the code,
    so a typo in the name doesn't use up one of the five tries. "Last seen" is written at most hourly, because the
    page polls every two seconds. The allow-list fails closed: with `allowed_logins` set, a request without
    `Tailscale-User-Login` is refused, which covers tagged devices (Serve sends them no identity) and anything that
    didn't come through Serve; RFC 2047-encoded values are decoded first, as Tailscale's docs warn they may be.
    Remote setup requires MagicDNS, which Serve's certificates need. When `tailscale` isn't on the PATH, the macOS
    app's command-line binary is tried; that path still needs checking on the Mac.
23. **The ATS score is literal.** "ASP.NET" doesn't count as ".NET", and "APIs" doesn't count as "API", so the score
    never flatters. A term found in the tailored text but not in the base resume is reported separately, for the
    claim check. Percentages round half up (12.5 becomes 13).
24. **Which gate reasons the owner's approval clears** (FR-G9 says hard reasons stand but doesn't list them). Approval
    clears judgment calls: a low fit, unreviewed drafts, and an untrusted adapter, since reviewing is exactly what
    approval does. These stand: unanswered required or always-ask fields (a form can't be sent without them), a
    failed resume check, the daily and per-company caps, and the active hours. Treating the caps and hours as hard
    is the cautious reading; if the owner prefers that an approval may override them, it's a one-line change in
    `gating.py`.

25. **Remote requests are recognized without trusting Host alone.** Serve terminates HTTPS and forwards plain HTTP
    with `X-Forwarded-For` (Tailscale later added `X-Forwarded-Proto` and `X-Forwarded-Host`), but whether it keeps
    the original Host isn't documented. So any forwarding or Tailscale identity header also marks a request remote. A
    local browser never sends them, and a forged one only makes the request need a device key.
26. **No inline code anywhere.** The window's script and styles are separate files, so the CSP needs neither
    `'unsafe-inline'` nor nonces; settings reach the page as a JSON data block, escaped so it can't end its element.
    Beyond `default-src 'self'`, the CSP allows `blob:` audio (the spec's own sentence-by-sentence playback needs it)
    and forbids framing, `<base>`, and posting forms elsewhere. It is strict enough to block Playwright's in-page
    eval, which is why the browser tests poll from Python.
27. **The microphone uses echo cancellation but not noise suppression or automatic gain.** Barge-in needs the first;
    the other two would change the very levels the endpointing and barge-in thresholds measure. The 300 ms
    calibration accounts for room noise instead.
28. **Barge-in is armed only once the owner has used the microphone in that window**, so someone who only types never
    gets a microphone prompt because a reply started playing.
29. **The server depends on interfaces.** The assistant is a `Conversation`, and speech, voice, and wake word are
    `Transcriber`, `Speaker`, and `WakeDetector`. The real adapters (Parakeet or Whisper, Kokoro, openWakeWord) and
    the assistant itself plug in later, each checked against its documentation first.
30. **Hands-free uses an AudioWorklet in a 16 kHz audio context** (the browser resamples), rather than the deprecated
    ScriptProcessor the spec names. Chunks go to the Mac one at a time, in order.
31. **Two renderers, both safe by construction.** The server escapes everything before adding the few tags it allows;
    the window builds DOM nodes and sets only `textContent`, so a reply can't become markup. Both are tested with a
    script tag and a `javascript:` link.
32. **What a remote visitor without a key can load:** the health check, the manifest, the icons, and the stylesheet
    (the pairing page uses it). The window's script, the worklet, the API, and reports all need a key.

33. **History keeps a submission time apart from the latest status time.** The spec's `applications` table has one
    `ts`, which moves on every status change, so a job submitted yesterday that got an interview today would count
    as submitted today. The added `submitted` column keeps the gate's daily and per-company counts right.
34. **Trust means clean approvals since the last edited one.** An edited approval shows the adapter got something
    wrong, so the count of 5 starts again, the stricter reading of "5 clean approvals".
35. **URL normalization keeps job IDs.** `gh_jid` identifies a Greenhouse job on a company's own careers page, so
    only known tracking parameters are stripped (`utm_*`, `gh_src`, `lever-source`, `ref`, `source`, click IDs).
36. **pdflatex runs sandboxed.** Besides `-no-shell-escape`, kpathsea's paranoid mode (`openin_any=p`,
    `openout_any=p`, set in the environment) stops a reply from reading files outside its folder, such as
    `\input{/etc/passwd}`, into a PDF bound for an employer. Probed and tested: the read fails and nothing leaks.
37. **Placeholders are checked twice.** After the precise replacement, a broader net looks for every contact detail
    in the text with LaTeX escapes, braces, and spacing commands removed. Anything still visible stops the send with
    `PrivacyError` instead of reaching the model.
38. **The resume text check** (FR-G9 names it but doesn't define it) reads the PDF with pypdf, as structured mode
    already does, and checks the page count against the original, that no placeholder is left, that the name,
    email, and phone are readable, that there are no unresolved references, and that there's enough text for an ATS.
39. **Codes and options never guess.** Two different codes in one email, or two options that fit a value equally,
    give `None`, so the owner decides (NFR-3.3). Option matching adds number ranges ("5 to 7 years") to the spec's
    whole-word matching.
40. **ATS sender domains for codes are a setting.** The spec says "known ATS domains" without listing them; the
    default is the four adapters' platforms (Greenhouse, Lever, Ashby, Workday), subdomains included, and needs
    checking against real verification emails.

41. **Discovery reads only public feeds**, never pages and never an account. Lever's EU boards answer on
    `api.eu.lever.co`, so a watchlist entry carries its region; Ashby's unlisted roles are skipped. Lever and Ashby
    feeds don't name the company, so the name comes from the watchlist or from the source that linked the board.
42. **The watchlist grows from links**, as FR-G1 asks: any posting, from any source, whose URL is on a Greenhouse,
    Lever, or Ashby board adds that board, with the company name the linking source gave.
43. **The SimplifyJobs list is read from its `dev` branch**, which SimplifyJobs' repositories use as their default;
    the URL is a setting, and the branch needs a live check.
44. **LaunchAgents are generated, not hand-written.** Each is built in code and checked after it's written: absolute
    program paths (launchd neither expands `~` nor searches a shell PATH), a PATH that includes Homebrew and TeX,
    logs in `$ASSISTANT_HOME/logs`, and servers on 127.0.0.1 only. The kept-alive servers are marked `Interactive` so
    macOS doesn't throttle the voice and model servers in the background.
45. **Hindsight's agent is written only when learning is on.** It sets `HINDSIGHT_API_HOST=127.0.0.1`, the one
    Hindsight setting verified so far; its model-provider settings join in Phase 6, once checked against its docs.

46. **Fields are read by meaning, not by per-site selectors**: labels (`<label for>`, wrapping labels,
    `aria-label`, `aria-labelledby`), fieldset legends for radio groups, and `role=combobox` widgets with their
    listboxes. An adapter names only its form, its submit button, and its confirmation wording, which keeps the
    Lever, Ashby, and Workday adapters small.
47. **A combobox's typed search is cleared when no option fits**, so the search text is never submitted as an answer.
    Options are read only while visible, because a hidden option's `innerText` still holds its text.
48. **A submission counts only on the confirmation wording.** Greenhouse's real wording is matched loosely ("Thank
    you for applying", "Your application has been submitted") and needs a live check; every adapter starts
    untrusted anyway (FR-G9).
49. **Playwright is a runtime dependency**, since the adapters drive it. `forms.py` imports it only for type
    checking, so option matching still works without a browser.

50. **The owner's Mac** is an M4 Max with 64 GB of memory and over 100 GB free: the spec's defaults (Qwen4 at
    about 20 GB, MLX speech engines, two parallel model slots) fit as designed, so none was changed.
51. **The command line uses `argparse`**, from the standard library, rather than a third-party parser: one less
    dependency, and every command's configuration problem is caught in one place and exits with code 2.
52. **Serving lives in `voice/app.py`**, apart from `voice/server.py`, so the server stays about HTTP and security
    while wiring (the assistant, the watcher, announcements, SIGTERM from launchd) sits in one small module.
53. **An unquoted `wake_word: off` still means off.** YAML 1.1 reads it as `false`, so the setting accepts a string or
    a boolean, and `wake_phrase` treats both as off.
54. **Announcements reach every open window and a notification**, as FR-B5 and FR-E1 ask for finished tasks and
    notify events; a failing channel is logged and never stops the caller.
55. **The doctor's model checks spend a few output tokens per paid model**, as FR-I1 asks (one tiny request each),
    and check every model only once across all fallback lists.

56. **Fields kept by country are offered to the mapping model as one name** (`work_authorization`), and the job's
    country picks the answer (FR-G2). Found by the end-to-end test: the exact-name check discarded a correct mapping.
57. **An unreachable model in a job step means "nothing usable"**: unmapped fields go to the owner, claims count as
    unchecked, drafts aren't made, and tailoring falls back to the owner's own resume. Only running out of credit
    stops a run. Found by a test: the model layer raises when every model fails, and mapping let that escape.
58. **A clean approval corrects nothing the applier filled** from the owner's data or drafted. Answering an
    unresolved or always-ask field isn't a correction, so it still counts toward the adapter's trust (FR-G9).
59. **`latest_matches.json` keeps each match's country and posting text** (at most 8,000 characters), so a later run
    can tailor and pick work-authorization answers without fetching the posting again.
60. **Approved jobs go first**, reuse the resume the owner reviewed, and the owner's overrides fill their fields.
61. **Consent boxes are always-ask unless the profile records that consent** under `consents.`; government IDs,
    dates of birth, and signatures always come to the owner, whatever the mapping says.
62. **Imitation sites get a test subclass of the real adapter** with a local host list; the shipped adapters accept
    only their real hosts.

63. **The review screen's rules live in `review.py`**, tested here; `review_app.py` only lays the queue out and passes
    the owner's choices on. It binds 127.0.0.1:8501. It has never run here, since Streamlit can't be installed.
64. **A remembered answer goes where the applier found its question** by default: the field's profile entry, its
    saved question, or a new answer-bank question named by its label. A new profile field must be named.
65. **Answering by voice skips government IDs, dates of birth, and signatures** (they wait for the screen), uploads,
    and drafts. Spoken numbers become digits before matching, which a test showed was needed.
66. **A text message qualifies by naming a known ATS**, since texts come from phone numbers rather than domains.
67. **Messages' newer `attributedBody` is decoded by a heuristic** (the string after `NSString`); it needs checking
    against the owner's real database, and plain `text` is used when present.
68. **The Keychain is reached through `keyring`** (the Security framework) rather than the `security` command, so a
    password never appears in a process listing.
69. **Multi-step forms move on only when a step is complete.** Otherwise the job goes to review from that step, and
    the run after approval continues from the start with the owner's answers.
70. **Lever counts its own thanks page** (by wording or a `/thanks` address); a company's own success page isn't
    recognized, so that job goes to the owner instead of counting as submitted.
71. **Workday's `data-automation-id` names, Gmail's row classes, and Lever's and Ashby's confirmation wording** are
    encoded in the adapters and the imitation sites from current understanding, not from live sites. Each needs a
    live check before its adapter is trusted (every adapter starts untrusted).

72. **Decision models follow llama.cpp's `/v1/systemone` format** (verified against its announcement, PR 29818): a
    `state` and named `questions`; `choice` answers carry `choice`, `probabilities`, and `confidence`, and `noul`
    answers the probability of yes. Questions go 32 to a request, and a missing answer fails the call so the next
    model can take over. Kev's default address is port 9931 (`KEV_URL`).
73. **Decision models in a list are tried first, then the language models** (spec §6.4); a step that lists only
    decision models falls back to nothing, so the owner decides.
74. **Comparing models counts false passes first**: a mapping that fills a field wrongly, or an altered bullet
    accepted. The label cache now keeps each approved field's kind and options, so the answer key can be rebuilt.
75. **Structured mode renders with a separate headless Chromium in its own thread**, since the application browser
    may be visible; overlong pages are trimmed by halving the number of bullets to drop, about seven renders at most
    for seventy bullets.
76. **Leads count only once found on an employer's own board**, by the posting's link or the company's name, so
    LinkedIn and Indeed jobs are applied to at the employer, and the board joins the watchlist. Hacker News comments
    are read once.

77. **SearXNG's two failures read differently**: unreachable means start the container; a 403 means the JSON format is
    off (verified: SearXNG answers 403 for a format that isn't enabled), so run `assistant research setup`.
78. **Quick answers are given in the conversation**, since they take seconds; in-depth reports run as tasks. A
    report's sources list is built by code from the sources its text actually cites, numbered across sub-questions.
79. **Local Deep Research is called through its Python API** (`generate_report`, with `search_tool="searxng"`);
    when it isn't installed or fails, the built-in pipeline writes the report.
80. **The jobs capability turns its own outcomes into experiences** through an action-log listener, so the core's
    `Learning` service knows nothing of jobs. Experiences name the company, role, fit, and how it was sent; never
    answers or personal data.
81. **Hindsight's replies are read defensively** (a string, or `text`, `answer`, or `content`; recall as `results`),
    since the client's return types weren't documented where verified.

82. **Speech engines are verified library calls behind the window's interfaces**: parakeet-mlx's
    `from_pretrained(...).transcribe(path).text`, faster-whisper as the fallback, mlx-audio's Kokoro `load_model` and
    `generate`, and openWakeWord's `Model(...).predict(frame)`. They load in background threads; until ready, the
    window types or uses the Mac's voices.
83. **ffmpeg converts the browser's recording to 16 kHz mono WAV first**, so every engine reads the same format and
    the conversion is tested with the real ffmpeg.
84. **Claude Code runs without the Anthropic key in its environment**, so it uses the owner's plan; its isolation
    flags (`--tools ""`, `--strict-mcp-config`, an empty `--mcp-config`, `--no-session-persistence`,
    `--setting-sources ""`, `--system-prompt-file`) come from secondary references and need `claude --help` on the Mac.
85. **The Anthropic backend sends `output_config` through the SDK's `extra_body`**, so structured output and effort
    reach the API even through an SDK release that predates them; the API version noted is 2026-10-21.
86. **The browser agent follows Anthropic's browser use tool documentation** (`browser_toolset_20260801`): ordered
    batches, one result per call echoing `toolset_name`, the exact halt text, references from the executor's own page
    reads, and the security guidance: a host allowlist re-checked after every action, http and https only, uploads
    limited to the tailored resume, and the owner's confirmation before any submit click.
87. **The browser agent never sees the owner's values**: they're placeholders (`{{email}}`) typed in by the
    executor, and every page read, page text, and title is redacted back to placeholders; screenshots mask form values.

88. **`assistant init --launch-agents` installs the background services**, a small addition to the spec's command
    list, so the setup guide never asks a non-expert to run Python by hand; it writes each plist, checks it, and
    prints the `launchctl bootstrap` commands.
89. **The setup guide is tested**: its 23 steps are numbered in order, it names every LaunchAgent, and every
    `assistant` command in it parses with the real command parser, so it can't drift from the code.
90. **The example plug-in's own tests run in the main suite** (through `load_tests` in `test_docs.py`), so the
    example in PLUGINS.md is always one that works.
91. **`keyring` is a regular dependency**, since Workday accounts and the IMAP password need the Keychain; the speech
    engines, learning, Claude, and Local Deep Research are optional extras.

92. **The LaTeX sandbox no longer depends on the TeX configuration.** Found on the owner's Mac: kpathsea's paranoid
    mode allows absolute paths under `TEXMFOUTPUT` (or `TEXMF_OUTPUT_DIRECTORY`), and an inherited value let a compile
    read a file in macOS's temporary folder. `TEXMFOUTPUT` is now pinned to the compile folder and
    `TEXMF_OUTPUT_DIRECTORY` removed from pdflatex's environment, and pdflatex's `-recorder` list is checked after
    every compile: a read outside the folder and TeX's own trees (from
    `kpsewhich`), or a write outside the folder, rejects the result, and a missing list fails closed.
93. **Extracted PDF text spells ligatures out** (NFKC normalization, so "ﬂ" reads "fl"), and structured resumes are
    rendered without ligatures. Found on the owner's Mac, where Chromium's fonts turned "fl" into one glyph; left
    alone, the ATS score would have missed "Airflow", and real ATS parsers may stumble on it the same way.

94. **`TEXMF_OUTPUT_DIRECTORY` is removed, never set.** Since TeX Live 2024, pdfTeX uses it as `--output-directory`
    when the option isn't given; set to the compile folder, it made pdfTeX open the resume by its absolute path, so
    error lines named that path and the parser missed them (found on the owner's Mac; TeX Live 2023 ignores the
    variable). Removing it also keeps an inherited value from widening paranoid mode. The parser now accepts any path
    to the resume, and names errors in other files (such as a `.cls`) too.

95. **The local model sleeps when idle** (`--sleep-idle-seconds 600`, verified against llama.cpp's server
    documentation): after 10 minutes without requests it frees the model's memory and reloads it on the next request,
    so background work keeps it awake and nothing else has to manage it. MTP is never combined with it, since
    llama.cpp can fail to reload an MTP model after sleeping. Every model timeout leaves room for the reload.

96. **Each speech engine runs every model call on its own worker thread**, the one it loaded on. MLX ties GPU
    streams to the thread that created them, so loading Parakeet in the background and transcribing on HTTP request
    threads failed with "There is no Stream(gpu, 0) in current thread" (found on the owner's Mac; the tests' stand-ins
    didn't care about threads, and now one does). Kokoro had the same flaw, hidden by its fallback to the Mac's
    voices. The worker is a daemon thread, so a model still downloading never holds up shutdown.
97. **Errors say where they happened.** A failed transcription's message carries its reason, and the window says
    it couldn't reach the Mac only when no answer came back; otherwise it shows the Mac's own message.

98. **Live conversation uses PersonaPlex as the conversational front end, and hands actions to the assistant** (the
    owner chose "most natural talk, actions via handoff"). PersonaPlex can be wrong, so it never acts: each finished
    utterance is transcribed on the Mac and given to the assistant's instant commands and brain, which reply only for
    actions (or answers to one in progress); everything else stays with PersonaPlex.
99. **The engine runs in PersonaPlex Edge's own pinned environment**, as its own LaunchAgent, never in the
    assistant's; its host script imports nothing from the assistant, so MLX versions can't conflict (after session
    17's MLX thread bug).
100. **A persona's voice from a recording is built the way PersonaPlex's voice prompts are**: encoded with the model's
    codec and replayed on the assistant's channel with the text padded, saved in Edge's voice format (`embeddings`,
    `cache`) and keyed by the recording's SHA-256. Edge's server is reused unchanged: the host wraps the artifact's
    voice lookup and extends its voice list. Building uses Edge's internal generator steps (revision 9ef3ef7), so it's
    a live check after any Edge update.
101. **Personas are files** (`config/personas/*.yaml`): role prompt, reply style, voice, and handoff voice. A recording
    needs a written rights statement; cloning real people's voices without consent, including actors', is out of
    scope.
102. **WebSocket without a dependency.** The voice server is built on the standard library's HTTP server, so RFC 6455
    is implemented in `voice/wsproto.py` (handshake, masking rules, fragments, pings, size limits). The window's token
    travels as a subprotocol, since browsers can't set WebSocket headers; the origin and device checks are the same as
    every API's. The page policy names the server's own `ws://` and `wss://` address, which older Safari doesn't count
    as `'self'`.
103. **While the assistant holds the floor, PersonaPlex hears silence and isn't heard**, so it doesn't react to the
    assistant's speech; a question (a confirmation) keeps the floor until the owner answers.
104. **Handoff replies use Kokoro with the persona's handoff voice**, not the recording's voice: a known gap. The same
    voice would need either a cloning text-to-speech model or forcing PersonaPlex's text channel, both left for later.

## Decisions made now for later phases

- **The local model server** (Phase 8, NFR-6.1). Unsloth's guide keeps Qwen4's Engram table on the SSD with
  `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU`; the spec's command lacks these, and without them
  the model may need about 30 GB instead of 20. The LaunchAgent will use them, with `--host 127.0.0.1`, and SETUP.md
  will say to confirm every flag with `llama-server --help` on the installed build.
- **Hindsight** (Phase 6). Its server binds to `0.0.0.0` by default, so the LaunchAgent passes `--host 127.0.0.1`
  (NFR-2.1). Its documented providers don't include `llamacpp`, so it will use the OpenAI-compatible provider
  pointed at llama-server, which the spec names as the fallback.
- **Claude** (Phase 1, optional). The API docs now live at platform.claude.com. The current API version is
  `2026-10-21`, and `Authorization: Bearer` is the primary header. Structured outputs use `output_config.format`
  and are generally available for `claude-opus-5-5`. The adapter will use the official SDK, which sends the right
  headers. Claude Code's flags and the effort parameter's place get checked before that adapter is written.
- **Kev** (Phase 3). The `/v1/systemone` question types are `noul` (yes or no), `choice`, and `score`.

## Verification log

Checked on December 13 and 14, 2026. "Secondary" means a source that cites the official one, used where the
official page wasn't fetched.

| Interface | What was checked | Source |
| --- | --- | --- |
| OpenAI structured outputs | `text.format` with `json_schema`, `name`, `strict`; refusals; `incomplete`; message phases | developers.openai.com/api/docs/guides/structured-outputs |
| OpenAI error codes | billing codes on 429 under `insufficient_quota`; `slow_down`; no retry for billing | developers.openai.com/api/docs/guides/error-codes; help.openai.com/en/articles/5955598 |
| `gpt-6.2-sol`, `gpt-6-luna` | IDs, prices, two cache-write tiers, long-context pricing | secondary: openrouter.ai, models.litellm.ai, and others citing OpenAI's pricing page |
| Reasoning effort | none, minimal, low, medium, high, xhigh, max; Sol rejects none | secondary: articles citing OpenAI's reasoning guide; AWS Bedrock's GPT-6 Sol model card |
| Codex CLI | `exec`, `--sandbox read-only`, `--ephemeral`, `--skip-git-repo-check`, `-o`, `--output-schema`, `--json` events | developers.openai.com/docs/non-interactive-mode |
| llama-server | OpenAI-compatible chat, `response_format` as a grammar, `-np`, `--reasoning`, `--reasoning-budget`, `reasoning_effort: none` | llama.cpp server README; github.com/ggml-org/llama.cpp/pull/26045 |
| Qwen4-35B-A3B | the Unsloth `UD-IQ4_XS` GGUF in two shards; Engram flags | huggingface.co/unsloth/Qwen4-35B-A3B-GGUF; unsloth.ai/docs/models/qwen4 |
| Claude API | API version header, auth headers, structured outputs, model list | platform.claude.com/docs/en/api/overview; platform.claude.com/docs/en/build-with-claude/structured-outputs |
| Kev | `/v1/systemone`, question types, `llama serve -hf ggml-org/Kev-4B-GGUF` | huggingface.co/blog/ggml-org/decision-models-in-llamacpp |
| Hindsight | `retain`, `recall`, `reflect`; default bind host; provider names | github.com/vectorize-io/hindsight; pypi.org/project/hindsight-api |
| Tailscale Serve | adds `Tailscale-User-Login`, `-Name`, `-Profile-Pic`; strips client copies; none for tagged devices or Funnel; RFC 2047 values | tailscale.com/docs/features/tailscale-serve |
| `tailscale status --json` | `BackendState` values, `Self.DNSName` (with a trailing dot), `CurrentTailnet.MagicDNSEnabled` | Tailscale's source: ipn/ipnstate/ipnstate.go |
| Greenhouse Job Board API | list endpoint and shape, `location.name`, `absolute_url` (it can be the company's own page with `gh_jid`), `content` | developers.greenhouse.io/job-board.html |
| Lever Postings API | `/v0/postings/SITE?mode=json` as a bare list; `text`, `categories`, `hostedUrl`, `applyUrl`; the EU host | github.com/lever/postings-api (EU host and `createdAt` in ms: secondary) |
| Ashby Posting API | the endpoint; `jobUrl`, `publishedAt`, `descriptionPlain`, `isRemote`, `workplaceType` | developers.ashbyhq.com/docs/public-job-posting-api (`isListed`: secondary) |
| SimplifyJobs `listings.json` | fields, `active` and `is_visible`, dates in Unix seconds | SimplifyJobs' schema docs; New-Grad-Positions' branch unconfirmed |
| arXiv 2608.26171 | the 96.7% fabrication finding | secondary only (a newsletter describing the study); the arXiv ID itself is not yet confirmed |

Still to verify before coding to them: the macOS Tailscale app's CLI path; where Codex's `--search` flag goes and
the wording of its usage-limit message (both implemented as the spec describes and marked for a live check); OpenAI's
usage field for cache writes; Claude Code's flags; Magnitude; SearXNG; Local Deep Research; mlx-audio; parakeet-mlx;
openWakeWord; the Hacker News Algolia API; the SimplifyJobs branch; and Claude's browser tool.
