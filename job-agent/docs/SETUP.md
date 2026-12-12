# Setting up jobagent on your Mac, with OpenAI's GPT-6.2 Sol

This guide takes you from nothing installed to a scheduled agent. It assumes macOS 13 or newer and the config files made for you (`jobagent-config.zip`). Commands go in Terminal (Applications > Utilities > Terminal). Lines starting with `#` are comments; don't type them.

The order matters: each step's check passes only if the steps before it worked. Plan on an evening for steps 1 to 8, then a few attended runs before you schedule anything.

## Contents

1. What you need before you start
2. Install the tools
3. Install jobagent
4. Make your home folder and add your config
5. Fill in the rest of your profile and answers
6. Review your settings
7. Credentials: what you need, and what job boards don't need
8. Check everything with `jobagent doctor`
9. First runs, with you watching
10. Schedule it
11. How the OpenAI connection works, and what it costs
12. File structure
13. Troubleshooting
14. Talk to it

---

## 1. What you need before you start

- **A way to reach OpenAI's models.** This guide sets up an **OpenAI API account** with billing (platform.openai.com). A paid **ChatGPT plan** used through the Codex CLI also works; step 2.3 covers both.
- **Your Gmail account** (hoffmanbb10@gmail.com) with access to Google Account security settings.
- **Disk space:** about 8 GB for the tools, plus 20 to 40 GB if you run the local model in step 2.5.
- **Your Mac's memory.** Apple menu > About This Mac > Memory. You'll use the number in step 2.5.

One privacy point first, which depends on how you connect:

- **With an API key:** OpenAI doesn't use what you send to train its models by default, and the agent asks it not to keep responses for later retrieval.
- **With a personal ChatGPT plan through Codex:** your ChatGPT training setting applies, and it's on by default for Free, Plus, and Pro. If you don't want your resume and applications used that way, turn off **Improve the model for everyone** under ChatGPT Settings > Data controls.

## 2. Install the tools

### 2.1 Homebrew

Homebrew installs the other tools. If `brew --version` prints a version, skip this.

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

At the end it prints two or three lines to add Homebrew to your PATH. Run them, then open a new Terminal window.

### 2.2 Python 3.12

```bash
brew install python@3.12
python3.12 --version            # expect Python 3.12.x
```

### 2.3 Connect to OpenAI

Pick one way. The settings made for you use the first.

**A. An API key (recommended).** OpenAI recommends API keys for scripted use, and it's the only way your tailoring prompt is used word for word as the model's instructions.

1. Sign in at platform.openai.com, open **API keys**, and create a key named `jobagent`. Copy it now; it's shown only once.
2. Under **Billing**, add a payment method or prepaid credit. GPT-6.2 Sol costs $2 per million input tokens and $10 per million output tokens; step 11 estimates what that comes to per application.
3. Keep the key handy for step 4, where it goes into `~/job-search/.env`.

**B. Your ChatGPT plan, through the Codex CLI.** No API key; usage counts against your plan's limits instead.

```bash
brew install node                        # skip if `npm --version` already works
npm install --global @openai/codex
codex login                              # opens your browser; choose Sign in with ChatGPT
codex login status
```

Then, in step 6, change `openai/` to `codex/` in the model names (for example `tailor: codex/gpt-6.2-sol@medium`), and in step 4 store where `codex` is. Two differences from the API:

- **Your prompt:** Codex keeps its own agent instructions, so your tailoring prompt opens the task instead of replacing them.
- **Predictability:** OpenAI recommends API keys for scripted use, so this is the less predictable route.

### 2.4 LaTeX, for your resume template

The simplest option installs the full TeX Live distribution without the GUI apps. It's a large download, about 6 GB.

```bash
brew install --cask mactex-no-gui
```

Open a **new** Terminal window, then:

```bash
pdflatex --version              # expect pdfTeX ... TeX Live 20xx
```

If you'd rather install the smaller BasicTeX, use `brew install --cask basictex` and then install your template's packages:

```bash
sudo tlmgr update --self
sudo tlmgr install titlesec marvosym enumitem fancyhdr fontawesome5 preprint babel-english
```

`jobagent doctor` (step 8) names any package that's still missing, and `sudo tlmgr install <name>` adds it.

### 2.5 A local model for the high-volume steps (decide by memory)

Three steps run on every posting or form, not just the ones you apply to: fit scoring, form-field mapping, and checking rewritten bullets. On a local model they cost nothing, and postings and form labels stay on your Mac. Choose by your Mac's memory:

| Memory | Do this | Set in settings.yaml |
| --- | --- | --- |
| 48 GB or more | Ollama with Qwen4: `brew install ollama`, then `brew services start ollama`, then `ollama pull qwen4` (about 37 GB) | `score`, `map_fields`, `verify`: `ollama/qwen4` |
| 24 to 32 GB | llama.cpp with Unsloth's smaller Qwen4 build: `brew install llama.cpp`, then leave this running in its own window: `llama-server -hf unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS -c 16384 --reasoning-budget 0` | leave them as `local/qwen4` (already set) |
| 16 GB or less | No local model | `score`, `map_fields`, `verify`: `openai/gpt-6-luna@low` |

Any of these can be swapped for **Magnitude** (magnitude.dev), a free desktop app that profiles your Mac, recommends models that fit it, and tunes them for your chip. Install it, then:

```bash
magnitude models recommend --limit 5     # what fits this Mac
magnitude models pull "<MODEL_ID>"       # one of those
curl http://127.0.0.1:10100/inference/v1/models   # the exact id the agent should use
```

Set `score`, `map_fields`, and `verify` to `magnitude/<that id>`. `jobagent doctor` checks that it's running and that it returns valid JSON for the agent's schemas, which the local steps rely on.

For **form mapping and claim checks**, you can also try a **decision model**, Kev. It answers "which saved value fits this field" and "does this rewrite add anything" with calibrated probabilities, in milliseconds:

```bash
brew install llama.cpp                   # if you don't have it yet
llama serve -hf ggml-org/Kev-4B-GGUF     # leave running; port 9931
jobagent evaluate --model kev/default    # compare it with your current models first
```

If it does at least as well (fewer false passes on claim checks matters most), set `map_fields` and/or `verify` to `kev/default`.

With the last option, each posting that passes your filters costs a small OpenAI request (GPT-6 Luna is $0.10 per million input tokens), and postings and form labels go to OpenAI; your personal values never do. Keep the filters in step 6 tight, so a few dozen postings reach scoring each day instead of hundreds.

## 3. Install jobagent

Unzip `job-agent.zip` into your home folder. This creates `~/job-agent`.

```bash
cd ~ && unzip ~/Downloads/job-agent.zip
cd ~/job-agent
python3.12 -m venv .venv
source .venv/bin/activate      # your prompt now starts with (.venv)
pip install --upgrade pip
pip install -e .
playwright install chromium    # the browser the agent drives, about 200 MB
jobagent --version
```

Every new Terminal window needs `source ~/job-agent/.venv/bin/activate` before `jobagent` works. The scheduled runs in step 10 don't, because they use the full path to the command.

## 4. Make your home folder and add your config

Keep your data in its own folder, apart from the code:

```bash
mkdir -p ~/job-search
jobagent --home ~/job-search init
echo 'export JOBAGENT_HOME="$HOME/job-search"' >> ~/.zshrc && source ~/.zshrc
```

`init` creates `config/` with example files and `data/`. Replace the examples with your files:

```bash
cd ~/Downloads && unzip jobagent-config.zip
cp ~/Downloads/jobagent-config/* ~/job-search/config/
ls ~/job-search/config          # six files, listed below
```

| File | What it is |
| --- | --- |
| `profile.yaml` | Your contact details, education, work authorization, self-ID, and consents |
| `master_resume.tex` | Your LaTeX resume, exactly as you gave it; this is what gets tailored |
| `tailor_prompt.txt` | Your tailoring prompt, byte for byte |
| `master_resume.yaml` | The same resume as YAML; only used if you switch to structured mode |
| `answer_bank.yaml` | Answers to recurring application questions |
| `settings.yaml` | Search, sources, models, policy; LaTeX mode and GPT-6.2 Sol tailoring already set |

Finally, give the agent your OpenAI key. It lives in `~/job-search/.env`; the second command makes the file readable only by your account:

```bash
echo 'OPENAI_API_KEY=sk-...your key...' >> ~/job-search/.env
chmod 600 ~/job-search/.env
```

With Codex (option B) instead, store where `codex` is. Scheduled runs start with a short PATH and wouldn't find it otherwise:

```bash
echo "JOBAGENT_CODEX_BIN=$(which codex)" >> ~/job-search/.env
```

You don't need an Anthropic key, Claude Code, or a Claude plan.

## 5. Fill in the rest of your profile and answers

Open the files in any text editor, for example `open -e ~/job-search/config/profile.yaml`. A value of `null` means "always ask me": the agent never guesses it, so anything you leave null comes to your review queue whenever a form asks. Keep the two-space indentation and the quotes around text.

### profile.yaml

Your name, email, phone, LinkedIn, GitHub, school, degree, minor, honors, GPA, graduation date, and coursework are already filled in. These are still open:

| Field | What to enter | Notes |
| --- | --- | --- |
| `identity.preferred_name` | `"Ben"`, or leave `null` | Used only when a form asks for a preferred name |
| `identity.pronouns` | for example `"he/him"`, or `null` | Optional |
| `contact.address.line1`, `line2`, `city`, `postal_code` | The mailing address you want on applications | Many forms require an address; with null they all come to you |
| `contact.address.state`, `state_code` | `"Pennsylvania"` and `"PA"`, or wherever you live | Both forms exist because some dropdowns use the full name |
| `links.portfolio` | A portfolio URL, or `null` | Optional |
| `education[0].start` | When you started at Pitt, as `"MM/YYYY"` | Forms ask for it often |
| `work_authorization.US.authorized` | `true` or `false` | Are you legally authorized to work in the US? |
| `work_authorization.US.needs_sponsorship_now` | `true` or `false` | Do you need visa sponsorship to start? |
| `work_authorization.US.needs_sponsorship_future` | `true` or `false` | Will you need it later (for example, after OPT)? |
| `self_identification.*` | Keep `decline`, or choose from the values in each line's comment | Voluntary EEO questions. Never sent to any model |
| `consents.privacy_notice` | `true` or `false` | `true` lets the agent tick "I have read the privacy notice" and create Workday accounts. With null, every such box comes to you, and Workday sites can't be applied to automatically |
| `consents.certify_accurate` | `true` or `false` | `true` lets it tick "I certify this information is accurate". Set it once you've reviewed enough applications to trust what it fills |
| `consents.marketing_emails`, `sms_updates` | Keep `false` | Talent-community sign-ups and texts |

If you'll apply to jobs outside the US, add a block under `work_authorization` for each country code (for example `CA:`) with the same three fields. A posting in an unlisted country always comes to you.

### answer_bank.yaml

These are answers to questions that come up on many applications. The review screen adds and fills entries here as you answer new questions (step 9). An entry can also hold answers for particular employers under `by_company`, which win over its general `answer` for those employers.

| Key | Current value | What to decide |
| --- | --- | --- |
| `willing_to_relocate` | null | `"Yes"`, `"No"`, or keep null to answer per job |
| `onsite_ok` | null | Whether you can work onsite; null asks each time |
| `earliest_start` | null | For example `"May 2027, after I graduate in April 2027"` |
| `previously_employed` | "No", with "Yes" for Freddie Mac, University of Pittsburgh, and Nettology (`by_company`) | Add any future employer under `by_company`, so this is never asked |
| `referred` | "No" | Change it when you have a referral |
| `how_heard` | "{source}" | Filled in from where the agent found the posting |
| `salary_expectation` | null | A range such as `"$X to $Y, negotiable"`, or null to answer per job |
| `non_compete` | "No" | Confirm your internship agreement has no non-compete |
| `at_least_18` | "Yes" | Confirm |

### master_resume.tex

Three fixes, so they don't show up in a tailored resume:

- The commented-out Spotify Mock Database bullet still says "spanning [N] tables". Put in the real number, or delete that phrase. The agent flags the placeholder, but it's better gone.
- "Endocder LLMs" in the last commented skills line should be "Encoder LLMs".
- "RLHP" in the same line: if you meant RLHF, fix it.

## 6. Review your settings

Open `~/job-search/config/settings.yaml`. Every option has a comment. These are the ones to look at now:

- **`search.titles_include`**: pre-filled with software, ML, AI, and data roles. A title must contain one of these anywhere (`"engineer"` also matches "Engineering").
- **`search.titles_exclude`**: pre-filled with senior-level words and `intern`. These match whole words only, so `intern` doesn't exclude "Internal Tools Engineer".
- **`search.locations`**: empty means anywhere. To limit it, use something like `["remote", "pittsburgh", "new york"]`. Each entry matches any posting location that contains it.
- **`search.max_age_days`** (14) and **`exclude_companies`**: as you like.
- **`sources.ats_watchlist`**: the companies the agent polls directly. See step 7 for how to find a company's token.
- **`sources.github_lists`**: SimplifyJobs' New-Grad-Positions list is set up, which fits a 2027 graduate.
- **`sources.hn_whos_hiring`**: `true` adds Hacker News' monthly "Who is hiring" thread.
- **`models`**: `tailor` is `openai/gpt-6.2-sol@medium`. Set the other three according to step 2.5. `@low` effort tailors for less; `@high` thinks longer on hard postings. With Codex, write `codex/` in place of `openai/`.
- **`resume.ats_target`**: 90, from your prompt. When a tailored resume scores below that, the tailoring model is sent the posting's terms that your base resume contains, never ones it doesn't.
- **`resume`**: LaTeX mode is on. With `web_research: true`, GPT-6.2 Sol searches the web about each company, as your prompt asks, which adds a small fee per search; `false` turns it off. `fix_rounds: 2` is how many times a layout or claim problem goes back to the model before the job comes to you.
- **`policy`**: leave the defaults for now. Everything goes to your review queue until each site's adapter has earned trust: 5 approvals where you changed nothing.
- **`notify.ntfy_topic`**: for alerts on your phone, install the ntfy app, subscribe to a hard-to-guess topic name, and put the same name here.

## 7. Credentials: what you need, and what job boards don't need

**No job board needs an API key.** The agent uses only public data and your own email:

| Source | What it needs | Notes |
| --- | --- | --- |
| Greenhouse, Lever, Ashby boards | Nothing | Public job-board feeds. You choose companies in `ats_watchlist`, and boards that other sources link to are added automatically |
| GitHub job lists | Nothing | Public files on GitHub |
| Hacker News "Who is hiring" | Nothing | Public search API |
| LinkedIn, Indeed, Glassdoor, Handshake, others | Their **alert emails** in your Gmail | The agent never logs in to these sites or crawls them. For LinkedIn and Indeed, it looks for the same job on the employer's own Greenhouse, Lever, or Ashby board and applies there. Jobs from other boards come to your queue with a tailored resume, for you to apply by hand |
| Workday and other application sites | Nothing in advance | The agent creates one account per site with a generated password stored in your Keychain. It needs `consents.privacy_notice: true` to do this. For a site where you already have an account, run `jobagent login <url>` and sign in yourself once |
| OpenAI | Your API key in `~/job-search/.env` (step 4), or your Codex sign-in | The one paid service |
| Gmail (alert emails and verification codes) | An app password (below) | Stored in your Keychain |

**Find a company's board token.** Open the company's careers page and click any job. The address tells you the system and the token:

| The job's address looks like | Add this line under `ats_watchlist:` |
| --- | --- |
| `boards.greenhouse.io/acme/jobs/...` or `job-boards.greenhouse.io/acme/...` | `- {ats: greenhouse, token: acme, name: Acme}` |
| `jobs.lever.co/acme/...` | `- {ats: lever, token: acme, name: Acme}` |
| `jobs.ashbyhq.com/acme/...` | `- {ats: ashby, token: acme, name: Acme}` |

Workday companies (`*.myworkdayjobs.com`) can't be polled this way; their jobs arrive through alert emails and GitHub lists.

**Set up Gmail for alert emails and verification codes:**

1. **Turn on 2-Step Verification:** myaccount.google.com > Security > 2-Step Verification. An app password requires it.
2. **Create an app password:** go to myaccount.google.com/apppasswords, name it `jobagent`, and select Create. Copy the 16-character password, without the spaces. Google cancels app passwords when you change your Google password; if that happens, make a new one and repeat the next step.
3. **Store it in your Keychain**, with your venv active:
   ```bash
   keyring set jobagent:imap hoffmanbb10@gmail.com
   ```
   Paste the app password at the prompt. Nothing shows as you paste; that's normal. If macOS later asks whether Python may use this Keychain item, choose Always Allow.
4. **Create the label.** In Gmail's left sidebar, select **+** next to Labels and name it exactly `Job Alerts`. It must match `email_alerts.mailbox` in settings.yaml.
5. **Turn on job alerts.** On LinkedIn: Jobs, search for a role, then turn on the alert and choose daily email. Do the same on Indeed and Handshake for your target roles.
6. **Route the alerts to the label.** When the first alert email from each site arrives, open it and choose ⋮ > Filter messages like these > Create filter. Tick "Apply the label: Job Alerts" (and "Skip the Inbox" if you like), then Create filter.

IMAP is on by default for Gmail accounts now. If your Gmail settings still show an IMAP switch under Forwarding and POP/IMAP, make sure it's on.

**Optional extra verification sources** (`verification.sources` in settings.yaml):

- `webmail`: reads codes from a Gmail tab in the agent's own browser. Run `jobagent login https://mail.google.com` once and sign in.
- `sms`: reads texted codes from macOS Messages. This needs Text Message Forwarding from your iPhone (iPhone Settings > Messages > Text Message Forwarding), and Full Disk Access for Terminal in System Settings > Privacy & Security > Full Disk Access.

## 8. Check everything with `jobagent doctor`

```bash
jobagent doctor
```

It reads your config and checks each piece. On a ready setup you'll see lines like these:

```
  ok    configuration: /Users/you/job-search/config
  ok    OpenAI API key
  ok    OpenAI request: openai/gpt-6.2-sol@medium
  ok    local model server: http://localhost:8080/v1/models
  ok    LaTeX resume: compiles with pdflatex (2 pages; fine for a master, and each tailored version must fit on one)
  ok    IMAP password in keychain
  ok    Playwright Chromium
```

The "OpenAI request" line sends one tiny test request, which costs a fraction of a cent. Work through every `FIX` line; each one says what to do. `note` lines remind you which questions will always come to you because their answers are still null.

## 9. First runs, with you watching

Start small, and read what the agent produces before letting it act alone.

0. **Tell it what you've already applied to,** so it doesn't apply again. Every discovery reads the last 60 days of your inbox for application confirmations, and you can run that now with `jobagent applied --scan-email`. For anything older, or applications that never sent an email, list them in a spreadsheet with columns `company`, `title`, and optionally `url` and `date`. Save it as CSV, then run:
   ```bash
   jobagent applied --csv ~/Downloads/past-applications.csv
   jobagent applied --days 365                 # check what's recorded
   ```
   After you apply somewhere yourself, record it with `jobagent applied <posting url>`. The inbox scan catches most of these on its own.

1. **Find and rank jobs, without applying:**
   ```bash
   jobagent discover
   ```
   This writes a ranked digest to `~/job-search/data/digests/` (open the newest `.md` file). If it's empty, loosen `search` in settings.yaml or add companies to the watchlist.
2. **Apply to one posting you pick, watching the browser:**
   ```bash
   jobagent apply "https://boards.greenhouse.io/<company>/jobs/<id>" --attended
   ```
   It tailors your resume with your prompt, compiles it, checks it, and fills the form. While adapters are untrusted, it stops before submitting and puts the job in your queue.
3. **Review it:**
   ```bash
   jobagent review
   ```
   This opens the review screen in your browser. Read the tailored resume (PDF and `.tex`) and the checks under Notes, answer anything it asked, then approve, skip, or mark "I applied myself". An approved job is submitted on the next run with exactly what you saw.

   Each answer has **Remember this answer for next time** ticked, with a note saying where it will be saved. A blank profile fact goes into `profile.yaml`; anything else goes into `answer_bank.yaml`. For a question that names the employer, you also choose "only this company" or "every company". Untick it for anything you want asked every time. The success message lists what was remembered.
4. **A small real run:**
   ```bash
   jobagent run --limit 3 --attended
   ```
5. **See where things stand:** `jobagent status`.

Review the first few dozen tailored resumes closely, since a subtle embellishment can get past any automatic check. Each site's adapter starts auto-submitting only after 5 approvals where you changed nothing.

## 10. Schedule it

On a Mac, use a LaunchAgent rather than cron. A LaunchAgent runs in your logged-in session, so it can reach your Keychain (where your Gmail and site passwords live) and open the browser window, and it catches up after the Mac wakes from sleep. Runs only apply during `policy.active_hours` (9:00 to 21:00), when you're around for a CAPTCHA.

Paste this whole block into Terminal. It runs at 10:00, 14:00, and 18:00, with up to 10 applications each time.

```bash
mkdir -p ~/Library/LaunchAgents ~/job-search/data/logs
cat > ~/Library/LaunchAgents/com.jobagent.run.plist << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.jobagent.run</string>
  <key>ProgramArguments</key>
  <array>
    <string>$HOME/job-agent/.venv/bin/jobagent</string>
    <string>run</string><string>--limit</string><string>10</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>JOBAGENT_HOME</key><string>$HOME/job-search</string>
    <key>PATH</key><string>$HOME/.local/bin:/Library/TeX/texbin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>
    <dict><key>Hour</key><integer>14</integer><key>Minute</key><integer>0</integer></dict>
    <dict><key>Hour</key><integer>18</integer><key>Minute</key><integer>0</integer></dict>
  </array>
  <key>StandardOutPath</key><string>$HOME/job-search/data/logs/launchd.out</string>
  <key>StandardErrorPath</key><string>$HOME/job-search/data/logs/launchd.err</string>
</dict>
</plist>
EOF
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jobagent.run.plist
```

Useful commands:

```bash
launchctl kickstart gui/$(id -u)/com.jobagent.run          # run it now, to test
tail -f ~/job-search/data/logs/agent.log                   # watch a run
launchctl bootout gui/$(id -u)/com.jobagent.run            # turn the schedule off
```

If you used llama-server in step 2.5, it has to be running at those times. Either start it when you log in, or switch those three steps to Ollama, which runs as a background service.

## 11. How the OpenAI connection works, and what it costs

Steps whose model starts with `openai/` go to OpenAI's Responses API with your key:

- **Your prompt:** sent as the model's instructions, word for word.
- **Structured steps:** scoring, mapping, and checking, if you put them on OpenAI, use strict JSON Schema output, so replies always have the fields the agent expects.
- **Web search:** with `resume.web_research` on, tailoring can use OpenAI's web search tool to research the company.
- **Storage:** requests are sent with storage off, so OpenAI doesn't keep the responses for later retrieval. API data isn't used for training by default.
- **Your details:** your name, email, phone, and profile links are replaced with placeholders before anything is sent, and put back on your Mac. The rest of your resume, including education, is sent so the model can tailor it.
- **Effort:** `@medium` is the reasoning effort. `@low` is cheaper and faster; `@high`, `@xhigh`, and `@max` think longer and cost more.

**What it costs.** GPT-6.2 Sol is $2 per million input tokens and $10 per million output tokens, and its reasoning counts as output.
- **Per application:** my rough estimate in LaTeX mode is 10 to 25 cents at medium effort, plus a small fee per web search, and more when fix rounds run.
- **Caching:** OpenAI bills a cache write each time it caches a prompt, so the base resume you resend with every posting saves less than the cached-input price suggests.

Check your usage at platform.openai.com after the first few runs.

**When something stops it.**
- **Out of credit:** the run stops at once and notifies you. Nothing is lost; the next run continues once you add credit.
- **Busy moments** (rate limits, brief outages) are retried a few times automatically.

**With Codex** (`codex/` models), each request runs `codex exec` in a new, empty temporary folder:
- **Isolation:** a read-only sandbox and no saved session.
- **Your prompt:** opens the task, since Codex keeps its own instructions.
- **Limits:** usage counts against your ChatGPT plan, and when Codex reports a usage limit, the run stops and notifies you the same way.

**To spend less**, these change cost the most:
- `resume.web_research: false`
- `@low` effort for tailoring
- `resume.fix_rounds: 1`
- a lower `--limit` in the schedule
- a local model, not OpenAI, for scoring, mapping, and checking

The optional browser agent, for sites without an adapter, uses Claude's browser tool, so it would need an Anthropic API key. It's off by default, and nothing else in the agent needs Anthropic.

## 12. File structure

### The repository (`~/job-agent`)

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

### Your home folder (`~/job-search`)

```
job-search/
├── .env                         OPENAI_API_KEY (step 4); readable only by your account
├── config/                      yours; never committed anywhere
│   ├── profile.yaml
│   ├── master_resume.tex
│   ├── tailor_prompt.txt
│   ├── master_resume.yaml
│   ├── answer_bank.yaml
│   └── settings.yaml
└── data/                        written by the agent
    ├── agent.db                 every job: applied (by the agent, you, or your inbox), skipped, or waiting
    ├── confirmations.json       which inbox emails were already read for confirmations
    ├── pause.json               while applying is paused: until when
    ├── last_run.json            when the last run finished and what it did
    ├── run.lock                 held while a run is going, so two never overlap
    ├── queue/                   the review queue: one JSON, PDF, and screenshot per job
    ├── browser-profile/         the agent's own browser profile, with its site logins
    ├── latex-cache/             your compiled base resume, by version
    ├── ats-cache/               each posting's ATS terms, so they're extracted once
    ├── watchlist.json           job boards the agent found on its own
    ├── label_cache.json         form-field mappings you've approved
    ├── digests/                 ranked lists of postings, one per run
    └── logs/agent.log           what each run did
```

Site passwords never sit in these folders. They're in your macOS Keychain, under names starting with `jobagent:`: the Gmail app password and each site's account password. The one secret in `.env` is your OpenAI key, and `chmod 600` keeps that file private to your account. Codex, if you use it, keeps its own sign-in.

## 13. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `jobagent: command not found` | `source ~/job-agent/.venv/bin/activate` |
| doctor: "OpenAI API key" | Put `OPENAI_API_KEY=sk-...` in `~/job-search/.env` (step 4) |
| doctor: "OpenAI request" says the key was rejected | Create a new key at platform.openai.com and replace it in `.env` |
| doctor: "OpenAI request" says the model isn't available | Check which models your OpenAI account can use, or set another model id |
| `codex: command not found` | `npm install --global @openai/codex` (needs Node: `brew install node`), then open a new window |
| doctor: "Codex sign-in" | `codex login`, then `codex login status` |
| Runs stop with "Usage limit reached" | Your OpenAI credit ran out (add credit), or Codex hit your plan's limit; the next run continues. See step 11 to use less |
| doctor: `pdflatex isn't installed` | Open a new Terminal window after installing MacTeX; the tools are in `/Library/TeX/texbin` |
| doctor: "File `x.sty' not found" | `sudo tlmgr install x` |
| doctor: IMAP password | Repeat step 7, parts 2 and 3. A changed Google password cancels app passwords |
| doctor: local model server not reachable | Start llama-server, or check `brew services list` for Ollama |
| doctor: Playwright Chromium | `playwright install chromium` with the venv active |
| A scheduled run does nothing | Check `~/job-search/data/logs/launchd.err`, and whether the time was outside `active_hours` |
| Keychain keeps asking for permission | Choose Always Allow; it asks once per item |
| The voice window says the microphone isn't available | Allow it for the page (Chrome: the icon at the left of the address bar, then Site settings) and for the browser in System Settings > Privacy & Security > Microphone |
| The voice window says speech recognition isn't installed | `pip install -e "$HOME/job-agent[voice]"` with the venv active, then restart `jobagent voice` |
| Replies aren't spoken | Check `voice.speak_replies` and your volume. To change the voice, pick one in System Settings > Accessibility > Spoken Content and put its name in `voice.voice_name` |
| doctor: "decision model isn't answering" | Start it: `llama serve -hf ggml-org/Kev-4B-GGUF`, or set `KEV_URL` to where it runs |
| doctor: "Magnitude not reachable" | Open the Magnitude app, or run `magnitude serve` |
| doctor: "didn't return valid JSON for a schema" | That model or server ignores JSON schemas; pick another (`jobagent doctor` tests each local one) |
| The voice window is slow to answer | Each request is a round trip to OpenAI. If you run the local model, set `voice.model: local/qwen4` (or `ollama/qwen4`), which also keeps what you say on your Mac |
| A form question keeps coming back | Answer it in the review screen with "Remember this answer" ticked. If it names the employer, choose "every company" |
| The agent wants a job you already applied to | `jobagent applied <url>`; for many, the CSV import in step 9 |

## 14. Talk to it

The voice window is a small app window on your desktop. Click the microphone or press Space, say what you want, and it answers out loud.

- **Transcription:** your speech is turned into text on your Mac by Whisper.
- **Understanding:** a model picks one of a fixed set of actions from what you said.
- **Doing it:** the agent carries out that action and tells you the result.

You can also type in the box at the bottom.

### 14.1 Install speech recognition

With the venv active:

```bash
pip install -e "$HOME/job-agent[voice]"
```

For the fastest transcription on Apple Silicon, also install ffmpeg:

```bash
brew install ffmpeg
```

With ffmpeg and an Apple Silicon Mac, the window uses Parakeet. Without them it uses Whisper. The first time you talk, it downloads the speech model. Your settings already have `voice.enabled: true`. `jobagent doctor` now checks the voice setup too.

### 14.2 Open the window

```bash
jobagent voice
```

It opens in Chrome as its own window, or in your default browser if you don't have Chrome. Keep the Terminal window open while you use it, or have it start at login (14.4).

The first time, the browser asks to use the microphone: choose Allow. macOS may then ask whether the browser can use the microphone: choose OK.

### 14.3 What to say

You don't need exact wording. These are examples:

| Say | What happens |
| --- | --- |
| "What needs my attention?" | Lists the jobs waiting in your review queue |
| "Let's answer questions" | Reads out each question an application is waiting on, and you answer out loud. Say "skip", "undo", or "stop" at any point. Your answers are saved and remembered, as in the review screen |
| "Find new jobs" | Searches now, and tells you the best matches when it's done |
| "Apply now", or "Apply to up to three jobs" | Starts a run (up to 5 applications if you don't say a number), once you say yes |
| "Apply to the Stripe job" | Applies to one job from the last search or your queue, once you say yes |
| "I applied to Google's software engineer job" | Records it, so the agent never applies there |
| "Skip the Acme job" | Removes it from your review queue, once you say yes |
| "How many applications this week?" | Counts, your queue, and the last run |
| "Pause for two days", or "Resume" | Stops or restarts applying; searching keeps going |
| "Open the review screen" | Opens it, for approving applications and reading drafted answers |
| "Help" | Lists what it can do |

What stays on your Mac and what doesn't:

- **Your speech** never leaves your Mac to be transcribed.
- **Your answers to application questions** are handled on your Mac and never sent to any model.
- **Everything else you say** goes to `voice.model`, which is OpenAI's GPT-6 Luna by default, with a summary of the agent's state: company and job names, and counts, but none of your personal details.

What it won't do:

- **Approving an application** needs the review screen, where you can see the form and resume. Say "open the review screen".
- **Sensitive questions** (always-ask) and drafted essays stay in the review screen too.
- **Starting a run or applying to a job** always waits for a spoken yes, unless you turn off `voice.confirm_runs`.

To try it without a microphone, run `jobagent voice --text` and type to the same assistant in Terminal.

### 14.4 Put it on your Dock and start it at login

**Start the voice server when you log in**, so the window works whenever you open it. Paste this whole block into Terminal:

```bash
mkdir -p ~/Library/LaunchAgents ~/job-search/data/logs
cat > ~/Library/LaunchAgents/com.jobagent.voice.plist << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.jobagent.voice</string>
  <key>ProgramArguments</key>
  <array>
    <string>$HOME/job-agent/.venv/bin/jobagent</string><string>voice</string><string>--serve</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>JOBAGENT_HOME</key><string>$HOME/job-search</string>
    <key>PATH</key><string>$HOME/.local/bin:/Library/TeX/texbin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>StandardOutPath</key><string>$HOME/job-search/data/logs/voice.out</string>
  <key>StandardErrorPath</key><string>$HOME/job-search/data/logs/voice.err</string>
</dict>
</plist>
EOF
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jobagent.voice.plist
```

To turn it off: `launchctl bootout gui/$(id -u)/com.jobagent.voice`.

**Make it an app on your Dock.** Open http://127.0.0.1:8765, then do one of these:

- **Safari** (macOS 14 or later): File > Add to Dock.
- **Chrome:** the ⋮ menu has an "Install page as app" option, under "Cast, save, and share" or "Save and share" depending on the version.

Either gives you a Job Agent icon you can click any time, like any other app. Allow the microphone when it first asks.

If a scheduled run is going when you ask it to apply, it tells you and waits for you to try again. Two runs never overlap.
