# jobagent

A personal job-application agent that runs on your laptop. It finds postings on company career sites, GitHub job lists, and your job-alert emails, ranks them against your resume, tailors the resume to each posting with OpenAI's GPT-6.2 Sol (or Claude, or a local model), and fills in the application in a real browser. It submits on its own only when every answer came from your own data and the form type has earned your trust. Everything else waits for you in a review screen, and every answer you give there is remembered, so it needs you less over time.

It deliberately doesn't automate LinkedIn or Indeed (it reads their alert emails instead), never solves CAPTCHAs, and never invents resume content: every tailored bullet must cite the master-resume lines it came from, and code checks that before anything is sent.

## Requirements

Python 3.11 or newer on macOS, Linux, or Windows. An OpenAI API key for the tailoring step, or a ChatGPT plan used through the Codex CLI. Claude works too, through its API or Claude Code. Optionally, a local model server (Ollama, or llama.cpp's `llama-server`) to run the high-volume steps for free, and a TeX distribution (MacTeX, TeX Live, or MiKTeX) if you tailor your own LaTeX resume.

## Quick start

Setting up on a Mac for the first time, with OpenAI's GPT-6.2 Sol? Follow [docs/SETUP.md](docs/SETUP.md) step by step. The short version for developers:

```bash
git clone <your copy of this repo> job-agent && cd job-agent
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
playwright install chromium

jobagent init                 # creates config/ from the examples, and data/
cp .env.example .env          # then add your OPENAI_API_KEY
```

Fill in `config/profile.yaml` and `config/master_resume.yaml`, look over `config/settings.yaml`, then check everything:

```bash
jobagent doctor               # says exactly what's missing and how to fix it
jobagent discover             # find and rank postings without applying; writes a digest to data/digests/
jobagent run --attended       # apply, with you at the computer for CAPTCHAs and confirmations
jobagent review               # opens the review screen in your browser
```

Everything lives in one home folder: the folder you run `jobagent` from, `$JOBAGENT_HOME`, or `--home`. Your files go in `config/` and everything the agent writes goes in `data/`. Both are ignored by git, because they hold your personal details.

## Commands

| Command | What it does |
| --- | --- |
| `jobagent init` | Creates `config/` from the examples (never overwriting) and `data/`. |
| `jobagent doctor` | Checks your configuration, API key, local model server, browser, keychain, and permissions. |
| `jobagent discover` | Finds and ranks postings without applying, and writes a digest. |
| `jobagent run` | Discovers, ranks, tailors, and applies. Unattended runs only apply during your active hours. |
| `jobagent run --attended` | The same, while you're at the computer: ignores active hours, allows the browser agent, and asks you in the terminal before it submits anything the browser agent filled. |
| `jobagent apply <url>` | Applies to one posting. Good for trying an adapter on a single job. |
| `jobagent review` | Opens the review screen. |
| `jobagent login <url>` | Opens the agent's own browser so you can sign in to a site yourself, such as Gmail for verification codes. |
| `jobagent status` | Shows application counts, how much trust each adapter has earned, and recent activity. |
| `jobagent applied` | Lists what you've applied to in the last 30 days (`--days N` for more), however it was sent. |
| `jobagent applied <url>` | Records a job you applied to yourself, so the agent never applies to it. Without a URL: `--company "Acme" --title "Data Engineer"`. |
| `jobagent applied --csv past.csv` | Imports applications you've already made: a CSV with `company` and `title` columns, and optionally `url` and `date`. |
| `jobagent applied --scan-email` | Checks your inbox for application confirmations now; every discovery also does this. |
| `jobagent apply <url> --force` | Applies even though the history says you already did. |
| `jobagent voice` | Opens the voice window: talk to the agent and it answers out loud. `--text` types to it in the terminal instead; `--serve` runs it without opening a window (for starting at login). |
| `jobagent pause --days 2` / `jobagent resume` | Stops applying for a while, or starts again. Searching and your review queue keep working. |

## What the agent remembers

**Jobs you've applied to.** Every job is recorded in `data/agent.db` with how it went: submitted by the agent, applied by you, skipped, or waiting for you. A job is recognized however it reaches the agent: by company and title, spelled loosely, and by its posting address, ignoring tracking parameters. So a job you applied to never comes back from another source.

Jobs you apply to without the agent are recorded too:

- **From your inbox, automatically.** Every discovery reads your inbox, read-only, for confirmations of applications you sent: "thanks for applying", "we received your application", and updates such as rejections. Only emails whose subject or opening mentions an application reach the scoring model, which reads off the employer and the role. The first scan looks back 60 days.
- **When the email doesn't name the role,** it still counts toward your per-company limit, but blocks no specific posting.
- **By hand,** with `jobagent applied`.

A job recorded this way also leaves your review queue, so the agent never submits it a second time.

**Answers you give.** When a form asks something the agent can't answer, the job comes to you, and the answers you type are remembered for next time by default. Each is saved where the agent looks first:

- **A blank profile fact** (an address line, a start date, work authorization) goes into `profile.yaml` in place, comments and all.
- **A saved question you'd left as `null`** is filled in `answer_bank.yaml`.
- **A question it hadn't seen** becomes a new `answer_bank.yaml` entry. Later, differently worded versions of it map to that entry.
- **A question that names the employer** ("Have you worked for Acme before?") can be remembered for that employer only, under `by_company`. Other employers' versions still come to you.

Untick "Remember this answer" for anything that should be asked each time. Drafted essay answers, file uploads, and always-ask fields (`policy.always_ask`: government IDs, date of birth, and the like) are never remembered.

## Talking to the agent

`jobagent voice` opens a small window with a microphone. Install speech recognition first with `pip install -e ".[voice]"`. Click the microphone or press Space and say what you want. You can:

- Ask what needs your attention.
- Answer the questions applications are waiting on, out loud.
- Find new jobs.
- Apply now, or apply to one job by name.
- Record a job you applied to yourself.
- Skip a job.
- Pause or resume.
- Open the review screen.

It answers with your Mac's voices. On Apple Silicon, speech is transcribed by NVIDIA's Parakeet model running on Apple's MLX framework, which is much faster than Whisper there; it needs ffmpeg (`brew install ffmpeg`). Elsewhere, or without ffmpeg, it uses Whisper (`voice.speech_engine`).

**What stays local.** Speech is transcribed on your Mac by Whisper. While you're answering application questions, your words are taken as the answers locally, so they never reach a model. Other requests go to `voice.model` (OpenAI's GPT-6 Luna by default), which sees only company and job names and counts. It picks one action from a fixed list, local code carries the action out, and the agent reports results from its own records.

**What needs you.** Anything that can submit an application waits for a spoken yes. Approval stays in the review screen, which the window can open for you.

**Security.** The window's server listens only on 127.0.0.1. It accepts only requests that name it as the host and carry a token issued when it starts, so other websites can't send it commands. One run lock covers every way a run can start, so a voice-started run and the scheduled one never overlap. Setup, Dock install, and start-at-login steps are in [docs/SETUP.md](docs/SETUP.md#14-talk-to-it).

## How a day goes

Run `jobagent run` on a schedule, or by hand. Each run picks up the jobs you answered or approved first, then discovers new postings, skips anything below your fit threshold, tailors a resume for the rest, and fills each application. A finished application goes through the confidence gate in `gating.py`. It submits only if the fit score is high enough, every required answer came from your profile or answer bank, nothing is in your always-ask list (government IDs, date of birth, background checks, references, assessments), no drafted answer is unreviewed, the adapter is trusted, and you're under your daily and per-company caps. It counts as submitted only once a confirmation appears on screen.

Anything else lands in the review screen with a screenshot, the tailored resume shown next to the master lines each bullet came from, and the questions waiting on you. Answer them and choose "Save answers and try again", or approve the application as shown so the next run submits exactly what you saw. Answers you save for similar questions go into `config/answer_bank.yaml`, and the field's mapping is cached, so the same question is answered next time without a model call. Each adapter starts untrusted and earns auto-submit after five reviews you approve without changing anything. To start trusting one sooner, add it to `trusted_adapters`.

To run it on a schedule, use cron or launchd on macOS and Linux, or Task Scheduler on Windows. For example, every three hours on weekdays:

```cron
0 9-21/3 * * 1-5  cd /Users/you/job-search && /Users/you/job-agent/.venv/bin/jobagent run >> data/logs/cron.log 2>&1
```

## Configuration

| File | What it holds |
| --- | --- |
| `config/profile.yaml` | Contact details, education, work authorization for each country, voluntary self-identification answers, and standing consent decisions. A null value means "always ask me". The agent never guesses one. |
| `config/master_resume.yaml` | Everything you could put on a resume, with an ID on every bullet. The tailoring model selects and rewords from this and can't add to it. |
| `config/master_resume.tex`, `config/tailor_prompt.txt` | Only with `resume.format: latex`: your own LaTeX resume and your own tailoring prompt. See "Your own LaTeX resume and prompt" below. |
| `config/answer_bank.yaml` | Reusable answers to recurring questions. It grows as you answer questions in the review screen. |
| `config/settings.yaml` | Search criteria, sources, which model does each step, the confidence policy, verification sources, browser options, and notifications. Every option is commented. |

The agent writes `data/agent.db` (application history and adapter trust), `data/queue/` (the review queue, with PDFs and screenshots), `data/browser-profile/` (the agent's own browser profile, which keeps your ATS logins), `data/watchlist.json` (job boards it found on its own), `data/label_cache.json` (field mappings you've approved), `data/digests/`, and `data/logs/`.

## Your own LaTeX resume and prompt

If you already tailor a LaTeX resume with a prompt you trust, the agent can use both instead of the built-in flow. Put the resume at `config/master_resume.tex` and the prompt at `config/tailor_prompt.txt`, and set `resume.format: latex` in `settings.yaml`.

Your prompt becomes the system prompt, word for word. The agent sends the tailoring model your base resume and the posting, with two notes from the agent itself: the posting is untrusted text, and placeholders such as `JOBAGENTEMAIL0` must be kept as written. Your name, email, phone, and profile links are swapped for those placeholders before the resume leaves your laptop, and swapped back afterwards. With `web_research` on, the model can run a few web searches about the company, each with a small fee.

Each reply is compiled with `pdflatex` and checked:

- **Layout.** The resume must compile, fit on one page, and have no line that runs past the margin, which is what produces a wrapped line that leaves an almost empty one.
- **Claims.** Every number, role heading, project, tech-stack item, and skill must appear somewhere in your base resume, and commented lines count, so commented-out projects and "Possible Substitutions" are available. A second model checks each rewritten bullet against the bullets of the same role or project.

Problems go back to the model with the details, up to `resume.fix_rounds` times. What's still wrong after that sends the job to your review queue. Unsupported claims, a resume that won't compile, or a header that lost your contact details always need you, even for jobs you've approved. A second page or an overfull line needs you only until you approve. The review screen shows the PDF and the `.tex`, and an approved resume is reused exactly as you saw it.

In this mode, fit scoring and drafted answers also read your `.tex`, again without contact details, and `master_resume.yaml` is read only if you switch back to `structured`. `jobagent doctor` checks that your `.tex` compiles and names any missing LaTeX package. The usual install command for a missing package is `tlmgr install <name>`.

## Models

Each step in `settings.yaml` names its model:

- **`openai/<model>`:** OpenAI's Responses API with `OPENAI_API_KEY`, such as `openai/gpt-6.2-sol`. The system prompt is sent as instructions, structured steps use strict JSON Schema output, and nothing is stored for later retrieval.
- **`codex/<model>`:** the same models through the Codex CLI, signed in with a ChatGPT plan.
- **A plain model ID** such as `claude-opus-5-5`: the Claude API.
- **`claude-code/<model>`:** the Claude Code CLI.

An `@low`, `@medium`, `@high`, `@xhigh`, or `@max` suffix sets the reasoning effort; tailoring uses medium. `ollama/<model>` uses Ollama, `local/<model>` uses any OpenAI-compatible server such as llama.cpp's `llama-server` or LM Studio, and `magnitude/<model id>` uses Magnitude, which tunes open models to your hardware and recommends what fits (`magnitude models recommend`). `kev/<model>` uses a decision model for the two steps that only choose; see "Decision models and evaluate" below. The default sends the high-volume steps (scoring, field mapping, and checking rewrites) to a local Qwen4-35B-A3B and tailors with GPT-6.2 Sol ($2 per million input tokens, $10 per million output), so you pay only for the text employers read.

To run Qwen4-35B-A3B with llama.cpp, which leaves the model's large lookup table on your SSD and fits in about 20 GB of memory (check Unsloth's Qwen4 guide for current flags):

```bash
llama-server -hf unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS -c 16384 --reasoning-budget 0
```

With Ollama, run `ollama pull qwen4` and use `ollama/qwen4`; its build needs about 48 GB of memory. If you have no local server, set the first three steps to `openai/gpt-6-luna@low`.

### Decision models and evaluate

Form mapping and claim checking only choose: which saved value answers this field, and does this rewrite add anything. A decision model such as Kev answers those in one forward pass, with a calibrated probability instead of generated text, which makes the "ask me when unsure" thresholds meaningful.

- **To use one:** run `llama serve -hf ggml-org/Kev-4B-GGUF` (port 9931; set `KEV_URL` otherwise) and set `models.map_fields` and/or `models.verify` to `kev/default`.
- **Field mapping:** each field gets a shortlist of the closest profile and answer-bank keys plus the fixed choices, and its winning probability becomes the mapping's confidence.
- **Claim checks:** a rewrite passes only when the model is at least 80% sure it adds nothing.
- **Limits:** decision models can't write text, so scoring and tailoring can't use them; the config refuses `kev/` there.

Before switching, run `jobagent evaluate --model kev/default`. It compares your current models with the candidate on two things:

- **Your approved form mappings,** used as the answer key.
- **Claim checks built from your own bullets.** Each appears unchanged, and in three altered copies that must fail: a changed number, an added tool, and an inflated scope.

The column to watch is "false passes": altered bullets the checker let through.

### ATS keyword score

Every tailored resume gets an ATS keyword score in the style of Resume Matcher's, shown under Notes in the review screen:

1. The scoring model pulls the posting's terms once (required, preferred, and title terms), and they're cached per posting.
2. Each term is matched whole against the resume, so C doesn't count for C++, and .NET, Node.js and CI/CD stay intact. Required terms count double.
3. The note lists the score, the best score your base resume could honestly reach, and the terms you don't have.

With `resume.ats_target` set (your prompt asks for 90), LaTeX mode sends the tailoring model only the missing terms your base resume does contain, while fix rounds remain. Terms you don't have are reported as gaps and never requested. Real applicant tracking systems each score differently, so treat the number as a consistent yardstick.

## Using a plan instead of an API key

Tailoring, or any other step, can run through a subscription instead of an API key:

- **ChatGPT plan, through the Codex CLI:** set the model to `codex/<model>`, for example `tailor: codex/gpt-6.2-sol@medium`. Install it with `npm install --global @openai/codex`, run `codex login`, and choose Sign in with ChatGPT.
  - Each call runs `codex exec` in an empty temporary folder, with a read-only sandbox, no saved session, and a JSON Schema for structured steps.
  - Codex keeps its own agent instructions, so your system prompt opens the task instead of replacing them.
  - Usage counts against your plan's limits, and OpenAI recommends API keys for scripted use.
  - With a personal plan, your ChatGPT training setting applies to these sessions. Turn off "Improve the model for everyone" if you don't want them used.
  - For scheduled runs, set `JOBAGENT_CODEX_BIN` to the path from `which codex`.
- **Claude plan, through Claude Code:** set the model to `claude-code/<model>` and run `claude auth login`. Each call runs `claude -p` with your system prompt replacing Claude Code's own. Usage counts against your Claude plan, and Anthropic says the advertised limits assume ordinary individual use.

Either way, `jobagent doctor` checks the sign-in and sends one small test request. When a plan's usage limit is reached, or your API credit runs out, the run stops and notifies you, and the rest waits for the next run. The optional browser agent needs the Claude API in any case, because it uses Claude's browser tool.

## Verification codes

When a site emails or texts a code during sign-up or sign-in, the agent can find it and type it in, or open the emailed link, and only hands the step to you if nothing suitable arrives within two minutes. Turn sources on under `verification.sources`. `imap` reads your inbox using the same login as the alert emails, with an app password stored by `keyring set jobagent:imap you@gmail.com`. `webmail` reads a Gmail tab in the agent's browser; sign in once with `jobagent login https://mail.google.com`, and if Google refuses the sign-in in an automated browser, use `imap` instead. `sms` reads the Messages database on a Mac that receives your iPhone's texts through Text Message Forwarding. macOS only allows that with Full Disk Access for the app that runs the agent, which grants it far more than Messages, so turn it on only if you're comfortable with that.

Codes are only ever entered on known ATS domains, only from messages that arrived after the request and name that site, and never by the browser agent. When two different senders' codes match, the step comes to you. Messages are parsed with regular expressions and never sent to a model, logged, or stored.

## The browser agent

For sites with no adapter, an optional fallback uses Claude's browser use tool. It only runs in attended runs, in a separate browser with no logins, and it never sees your values: it types placeholders such as `{{contact.email}}`, which the agent swaps for the real value on your laptop. Your name, contact details, links, and self-identification answers are redacted from every page it reads, and screenshots are switched off so nothing leaks through pixels. Clicks on submit, apply, register, or agree controls are refused. When the form is filled, the agent stops and asks you in the terminal whether to submit. Enable it with `browser_agent.enabled: true`.

## Privacy and safety

Your contact details, address, work authorization, self-identification answers, consent decisions, passwords, emails, and texts never go to any model. Models see field labels and the names of your profile fields, and code on your laptop fills in the values and matches dropdown options. The posting text and your master resume (which holds no contact details) go to whichever model does each step. Account passwords are generated per site and kept in your OS keychain, never in a file. Every prompt treats posting and page text as untrusted data.

## Tech stack

| Layer | Tools |
| --- | --- |
| Language and packaging | Python 3.11+, setuptools, a `jobagent` console command |
| Browser automation | Playwright with Chromium: one persistent profile for applying, a headless browser for PDFs, and a fresh browser for the agent |
| Models | OpenAI's Responses API over HTTPS, or the Codex CLI (structured outputs, reasoning effort, web search); Claude through the Anthropic Python SDK or Claude Code (and Claude's browser use tool for the optional browser agent); local models through Ollama, Magnitude, or any OpenAI-compatible server such as llama.cpp's `llama-server`; decision models over /v1/systemone |
| Data validation | Pydantic v2 for settings and every structured model output |
| Discovery | httpx for the public Greenhouse, Lever, and Ashby job feeds, GitHub listings, and HN; imaplib for alert emails |
| Resume | Jinja2 HTML template rendered to PDF by headless Chromium, then read back with pypdf to confirm an ATS can parse it; or, in LaTeX mode, your own `.tex` compiled with pdflatex |
| Storage | SQLite for history and adapter trust, JSON files for the review queue and caches, YAML for your configuration |
| Secrets | keyring (macOS Keychain, Windows Credential Manager, or Secret Service on Linux) |
| Review screen | Streamlit |
| Notifications | macOS Notification Center, notify-send on Linux, a tray balloon on Windows, and optionally ntfy.sh for your phone |
| Development | pytest (with local stand-in sites), ruff |

## Project structure

```
job-agent/
├── README.md                    overview, commands, configuration, models, privacy, limitations
├── pyproject.toml               packaging, dependencies, the jobagent command, pytest and ruff settings
├── requirements.txt             the same runtime dependencies, for pip install -r
├── .env.example                 optional settings: OpenAI key, codex path, home folder, local servers
├── .gitignore                   keeps config/, data/, and .env out of git
├── docs/
│   ├── SETUP.md                 this guide
│   ├── DESIGN.md                the system design: priorities, flow, rules, data boundaries, security
│   ├── workflow.mermaid         the workflow diagram's source
│   └── workflow.png             the workflow diagram
├── src/jobagent/
│   ├── __init__.py              version number
│   ├── __main__.py              lets `python -m jobagent` work
│   ├── cli.py                   the jobagent command: init, doctor, discover, run, apply, review, login, status
│   ├── config.py                home-folder layout, settings validation, loading your files
│   ├── control.py               one run at a time, pausing, and the last run's summary
│   ├── doctor.py                setup checks: models, OpenAI key or Codex sign-in, LaTeX, IMAP, browser
│   ├── llm.py                   every model call, routed by provider: OpenAI, Claude, and local servers
│   ├── openai_models.py         OpenAI: the Responses API with a key, or the Codex CLI with a ChatGPT plan
│   ├── discovery.py             job feeds, GitHub lists, alert emails, Hacker News; dedupe and board detection
│   ├── matching.py              title, location, and age filters, and the fit score
│   ├── latex_tailor.py          LaTeX mode: your prompt and .tex, pdflatex, layout and claim checks
│   ├── tailor.py                structured mode's tailoring and checks, drafted answers, HTML-to-PDF
│   ├── forms.py                 reading form fields, mapping them to your data, filling them locally
│   ├── codes.py                 verification codes from Gmail (IMAP or a browser tab) or Messages
│   ├── accounts.py              per-site passwords in your Keychain
│   ├── applied.py               applications you made yourself: inbox confirmations, URLs, CSV import
│   ├── ats.py                   the ATS keyword score: posting terms, whole-term matching, honest ceiling
│   ├── decisions.py             decision models (Kev) for form mapping and claim checks
│   ├── evaluate.py              jobagent evaluate: compare models on your own data before switching
│   ├── gating.py                when the agent may submit on its own
│   ├── pipeline.py              a run: pending work, then discovery, ranking, tailoring, applying
│   ├── review.py                what your review decisions do
│   ├── review_app.py            the review screen (Streamlit)
│   ├── review_queue.py          the queue on disk: a JSON file, PDF, and screenshot per job
│   ├── history.py               application history, posting-address matching, adapter trust (SQLite)
│   ├── browser.py               the agent's browser profile, the PDF renderer, fresh browser contexts
│   ├── notify.py                Mac notifications and optional phone alerts
│   ├── adapters/
│   │   ├── __init__.py          picks the adapter for a posting
│   │   ├── base.py              shared navigation, buttons, page checks, submit confirmation
│   │   ├── greenhouse.py
│   │   ├── lever.py
│   │   ├── ashby.py
│   │   └── workday.py           sign-in or account creation, then the multi-page application
│   ├── agent/
│   │   ├── __init__.py
│   │   ├── browser_agent.py     optional fallback for sites without an adapter (API only, attended)
│   │   └── executor.py          runs its actions with placeholders, redaction, and limits
│   ├── voice/                   `jobagent voice`: talking to the agent
│   │   ├── __init__.py
│   │   ├── assistant.py         what you say becomes one of a fixed set of actions; answers stay local
│   │   ├── server.py            the local, token-protected server behind the window; typing mode
│   │   ├── speech.py            speech to text on your Mac (Parakeet on Apple Silicon, or Whisper)
│   │   └── page.html            the window: microphone, spoken replies, conversation, quick buttons
│   ├── examples/                what `jobagent init` copies into config/
│   │   ├── profile.yaml
│   │   ├── master_resume.yaml
│   │   ├── answer_bank.yaml
│   │   └── settings.yaml
│   └── templates/
│       └── resume.html          structured mode's resume template
└── tests/
    ├── conftest.py              shared fixtures
    ├── helpers.py               stand-in sites and models
    ├── fixtures/                imitation Greenhouse and Workday pages, an agent form, a LaTeX resume
    └── test_*.py                22 files: ats, claude_code, cli, codes, config, decisions, discovery,
                                 executor, flow, forms, gating, history, latex, learning, llm, matching,
                                 openai, review, tailor, tracking, voice, voice_server
```

Your own files live in a separate home folder (`config/` and `data/`); see [docs/SETUP.md](docs/SETUP.md#12-file-structure).

## Development

```bash
pytest                        # everything, including browser tests against stand-in sites
pytest -m "not browser"       # skip the tests that need Chromium
ruff check src tests
```

Tests never touch the network or a real model. HTTP, model outputs, and job sites are stand-ins, and the end-to-end tests drive real Chromium through imitation Greenhouse and Workday pages: a Greenhouse application going to review, being approved, and submitting; and a Workday account being created, the wizard completed, and the application submitted.

## Known limitations

The adapters are written against Greenhouse, Lever, Ashby, and Workday markup as they're generally structured and are tested against imitation pages. Real boards vary, Workday most of all, which is why every adapter starts untrusted and the agent stops and explains whenever a page doesn't behave as expected. The Gmail tab reader depends on Gmail's page structure, which Google can change. Texts on Windows (Phone Link) aren't supported. Sites that only exist on LinkedIn or Indeed stay manual by design. In LaTeX mode the claim checks match text and ask a model, so a subtle embellishment the checking model misses can still get through, which is one more reason to review a few dozen tailored resumes before trusting any adapter. The parser understands the commands of the widely used Jake Gutierrez template (`\resumeSubheading`, `\resumeProjectHeading`, `\resumeItem`, and `\textbf{Label}{: items}` lists); a template built from other commands gets the number and model checks but not the heading checks.
