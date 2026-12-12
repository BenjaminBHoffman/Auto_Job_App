# Job-application agent: system design, v3 (December 2026)

This is a personal agent that runs on the candidate's laptop. It finds job postings, ranks them, tailors the resume to each one with a cloud model (OpenAI's GPT-6.2 Sol by default), fills applications in a real browser, clears emailed and texted verification steps, and submits on its own only when every answer came from the candidate's own data. Anything else waits in a review queue. Version 2 adds automatic verification codes and links, moves the high-volume model steps to a local model, and isolates the optional browser agent from the candidate's logins. Version 2.1 moves tailoring to Claude Opus 5.5 at medium effort and tightens the fabrication rules based on published research on resume pipelines. Version 3 is the full implementation, and its December 2026 revision makes the cloud provider a setting, with OpenAI's GPT-6.2 Sol as the default and Claude still supported: the four ATS adapters, the review screen with an approval path, the browser agent's guarded executor, and the `jobagent` command. The README covers setup and use; this document covers how the system decides.

## Priorities

When goals conflict, the earlier one wins: never submit a false or unverified answer; protect the candidate's accounts; keep personal data on the laptop; save the candidate's time; keep cost low. That ordering explains most of the design. The agent hands a CAPTCHA to the candidate instead of solving it, asks instead of guessing a work-authorization answer, and refuses to type a verification code into any site it can't identify.

## Architecture

A scheduled run moves each posting through six stages: discover, filter and rank, tailor, fill, decide, and review. Most of the system is ordinary Python. Models are called at five points, and each call can go to a local model or a cloud model (OpenAI or Claude). Models only ever propose; code checks every proposal and does all of the acting. The one agentic component, Claude's browser use tool for sites without an adapter, is optional, runs in an isolated browser, and never submits.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 460, "nodeSpacing": 40, "rankSpacing": 45}}}%%
flowchart TD
    subgraph LEGEND["Legend"]
        direction LR
        Lc["Code, no model"]:::code
        Ll["Local model, free per token"]:::local
        La["Cloud model API: GPT-6.2 Sol by default, paid per token"]:::cloud
        Lh["Needs you"]:::human
        Le["Outside system"]:::ext
    end

    subgraph DISCOVER["1 · Discover, every few hours"]
        RUN(("Scheduled run")):::code
        ATS["Public ATS job feeds<br/>Greenhouse · Lever · Ashby watchlist"]:::ext
        GH["GitHub job lists<br/>SimplifyJobs listings.json"]:::ext
        MAIL["Job-alert emails over IMAP<br/>LinkedIn · Indeed · Glassdoor · niche boards"]:::ext
        HN["Hacker News Who is hiring thread"]:::ext
        EXTRACT["Extract postings from free text"]:::local
        FIND{"Same job on the<br/>employer's own ATS?"}:::code
        POOL["All postings this run"]:::code
        SNOW["Add newly seen boards<br/>to the watchlist"]:::code
    end

    subgraph RANK["2 · Filter and rank"]
        DEDUPE["Dedupe on company + title<br/>keep the copy with the full description"]:::code
        SEEN{"Already applied<br/>or queued?"}:::code
        FILTERS{"Hard filters pass?<br/>title keywords · location · age<br/>excluded companies · sponsorship flags"}:::code
        SCORE["Fit score 0-100<br/>requirements met and missing<br/>dealbreaker · job's country"]:::local
        FIT{"Score 60+ and<br/>no dealbreaker?"}:::code
        SKIP(["Skip"]):::code
    end

    subgraph TAILOR["3 · Tailor the resume"]
        WRITE["Pick, order, and reword bullets for this posting<br/>every bullet cites its master-resume bullet IDs<br/>missing requirements reported, never added"]:::cloud
        CHECKS["Code checks: unknown IDs dropped<br/>new numbers or unlisted skills revert<br/>titles, dates, employers come from your file"]:::code
        VERIFY["Second check: does any rewrite<br/>claim more than its sources?<br/>unsupported rewrites revert"]:::local
        PDF["Render PDF in headless Chromium<br/>then extract the text to confirm<br/>an ATS can read every bullet"]:::code
    end

    subgraph APPLY["4 · Fill the application"]
        ADAPT{"Adapter for<br/>this ATS?"}:::code
        OPEN["Open the form in a dedicated, visible browser profile<br/>sign in or create the account<br/>unique password in the OS keychain"]:::code
        BLOCK{"Verification<br/>step?"}:::code
        KNOWN{"On a known<br/>ATS domain?"}:::code
        FETCH["Look for the code or link for up to 2 minutes<br/>only messages after the request that name this site<br/>texts first when the page says it texted you"]:::code
        INBOX["Your inbox<br/>IMAP · Gmail tab in the agent's browser"]:::ext
        TEXTS["Texts on your Mac<br/>Messages, via iPhone forwarding"]:::ext
        ONE{"Exactly one site's<br/>code or link found?"}:::code
        ENTER["Type the code or open the link<br/>never logged, never sent to a model"]:::code
        CLEAR{"Step<br/>cleared?"}:::code
        WAIT{"Pinged you and waited<br/>up to 10 minutes.<br/>Cleared?"}:::human
        READ["Read every field on the page<br/>label · type · options · required"]:::code
        CACHE{"Mapping approved<br/>before?"}:::code
        MAP["Map each field to a source<br/>sees labels and profile field names only"]:::local
        VALUES["Fill values locally<br/>profile · work authorization for the job's country<br/>self-ID answers · answer bank · resume upload<br/>dropdown options matched in code"]:::code
        DRAFT["Draft open-ended answers<br/>from resume facts only"]:::cloud
        TYPE["Enter values on the page"]:::code
        MORE{"Another page, and every<br/>required field answered?"}:::code
        BAGENT["Optional, attended runs only: Claude's browser use tool<br/>in a fresh browser with no logins, typing placeholders<br/>executor blocks submit, agree, and off-site moves"]:::cloud
        PRIV["Never sent to any model:<br/>contact details · address · work authorization<br/>self-ID answers · passwords<br/>email and text contents · verification codes"]:::note
    end

    subgraph GATE["5 · Decide"]
        GATECHK["Auto-submit only if all hold:<br/>fit 80+ scored on the full posting<br/>every required answer from your profile or answer bank<br/>no always-ask field: government ID, date of birth,<br/>background check, references, assessment<br/>no drafted answer awaiting review<br/>adapter trusted · resume passed the ATS check<br/>fewer than 15 auto-submits today<br/>fewer than 2 earlier applications here in 30 days"]:::code
        OK{"All hold?"}:::code
        SUBMIT["Submit"]:::ext
        CONF{"Confirmation<br/>seen?"}:::code
        DONE(["Logged as submitted"]):::code
    end

    subgraph LEARN["6 · Review and learn"]
        MANUAL["Apply by hand: Easy Apply, Indeed Apply,<br/>sites with no adapter<br/>tailored PDF and drafted answers ready"]:::human
        QUEUE["Review queue<br/>screenshot · tailored PDF · reasons · open questions"]:::human
        ANSWER["You answer, approve, apply yourself, or skip"]:::human
        SAVE["Saved for next time:<br/>answers to the answer bank<br/>approved mappings to the label cache<br/>clean approvals build adapter trust"]:::code
        RETRY["Retry with your answers, or submit if approved<br/>using the exact resume and drafts you saw"]:::code
    end

    %% 1 · Discover
    RUN --> ATS & GH & MAIL & HN
    MAIL --> EXTRACT
    HN --> EXTRACT
    EXTRACT -->|"from alert emails"| FIND
    EXTRACT -->|"from HN"| POOL
    FIND -->|"yes: use the ATS copy"| POOL
    FIND -->|"no: keep the platform copy"| POOL
    ATS --> POOL
    GH --> POOL
    POOL --> SNOW
    SNOW -.->|"next run"| ATS

    %% 2 · Filter and rank
    POOL --> DEDUPE --> SEEN
    SEEN -->|"yes"| SKIP
    SEEN -->|"no"| FILTERS
    FILTERS -->|"no"| SKIP
    FILTERS -->|"yes"| SCORE --> FIT
    FIT -->|"no"| SKIP

    %% 3 · Tailor
    FIT -->|"yes, best matches first"| WRITE --> CHECKS --> VERIFY --> PDF

    %% 4 · Fill
    PDF --> ADAPT
    ADAPT -->|"Greenhouse · Lever · Ashby · Workday"| OPEN
    ADAPT -->|"none"| MANUAL
    ADAPT -.->|"optional, unknown site"| BAGENT
    OPEN --> BLOCK
    BLOCK -->|"none"| READ
    BLOCK -->|"CAPTCHA"| WAIT
    BLOCK -->|"emailed or texted code, or emailed link"| KNOWN
    KNOWN -->|"no"| WAIT
    KNOWN -->|"yes"| FETCH
    INBOX -.->|"read"| FETCH
    TEXTS -.->|"read"| FETCH
    FETCH --> ONE
    ONE -->|"yes"| ENTER --> CLEAR
    ONE -->|"no: nothing in time, or two senders"| WAIT
    CLEAR -->|"yes"| READ
    CLEAR -->|"no"| WAIT
    WAIT -->|"yes"| READ
    WAIT -->|"no"| QUEUE
    READ --> CACHE
    CACHE -->|"yes"| VALUES
    CACHE -->|"no"| MAP --> VALUES
    VALUES -->|"open-ended question"| DRAFT --> TYPE
    VALUES --> TYPE
    TYPE --> MORE
    MORE -->|"yes: next page"| BLOCK
    PRIV -.- VALUES
    BAGENT -->|"stops before submit: you confirm in the terminal, or it's queued"| QUEUE

    %% 5 · Decide
    MORE -->|"no: last page, or a required question is open"| GATECHK --> OK
    OK -->|"yes"| SUBMIT --> CONF
    CONF -->|"yes"| DONE
    CONF -->|"no"| QUEUE
    OK -->|"no: reasons listed"| QUEUE

    %% 6 · Review and learn
    QUEUE --> ANSWER --> SAVE --> RETRY
    RETRY -.->|"next run"| SEEN

    classDef code fill:#eef1f5,stroke:#5b6b7f,color:#1d2733
    classDef local fill:#e2f3e6,stroke:#2f7d4a,color:#123d22
    classDef cloud fill:#f7e6d9,stroke:#b5622b,color:#4a2408
    classDef human fill:#fff2c2,stroke:#a68400,color:#4a3b00
    classDef ext fill:#e0ebfa,stroke:#3367b5,color:#0f2a52
    classDef note fill:#ffffff,stroke:#999999,stroke-dasharray: 4 3,color:#333333
```

## Discovery

Postings come from four kinds of source. The backbone is the public job feeds that Greenhouse, Lever, and Ashby publish for every employer's board: unauthenticated JSON, with full descriptions, available the day a role opens. The agent polls a watchlist of these boards, and the watchlist grows on its own, because any board that another source links to gets added. GitHub job lists in the SimplifyJobs style are read from the structured listings file their README tables are generated from, which also carries a sponsorship flag. LinkedIn, Indeed, Glassdoor, and niche boards are covered through the job-alert emails they send, read from the candidate's inbox over IMAP, and Hacker News's monthly hiring thread is read through its public API. A local model extracts individual postings from alert emails and thread comments. For each emailed posting, the agent looks for the same role on the employer's own ATS, first among watched boards and then by guessing the board's slug, and applies there when it finds it. Postings that exist only on the platform stay as platform copies and go to the manual queue later.

The agent never scrapes or drives LinkedIn or Indeed. Both prohibit automated access, and LinkedIn restricts accounts it catches, which would cost the candidate an account they need for networking.

## Ranking

Postings are deduplicated on normalized company and title, keeping whichever copy has the full description, and anything already applied to or queued is dropped. Cheap hard filters come next: title keywords to include and exclude, locations, posting age, excluded companies, and, for candidates who need sponsorship, postings flagged as offering none. The local model then scores each survivor from 0 to 100 against the master resume and the candidate's preferences, listing the requirements met and missing, any dealbreaker, and the country where the job is performed. The country matters later, because work-authorization answers are stored per country. Postings below 60, or with a dealbreaker, are skipped, and the rest are processed best first.

## Resume tailoring

The master resume is a YAML file in which every bullet has an ID. The tailoring model picks, orders, and rewords bullets for the posting, and every output bullet must cite the IDs of the bullets it came from. Code then checks the result: bullets citing unknown IDs are dropped, any number that doesn't appear in a bullet's sources reverts that bullet to the candidate's own wording, skills must come from the candidate's list, and employers, titles, and dates are always taken from the file rather than from the model's output. A second model, the local one, checks each rewrite against its sources for claims they don't support, and unsupported rewrites revert as well. Requirements the candidate doesn't meet are reported as gaps and never added. The rules also forbid dropping limiting qualifiers such as "basic" or "prototype" and recasting experience as the adjacent specialty a posting asks for. A 2026 study of resume pipelines found these to be among the embellishments that human reviewers miss about half the time. The same study found that pipelines without guardrails fabricated in most outputs regardless of model, which is why these checks run in code whatever model does the writing. The resume is rendered to PDF in headless Chromium as one column of real text, and its text is extracted back out to confirm an ATS can read every bullet.

There is also a LaTeX mode for a candidate who already has a resume template and a tailoring prompt they trust. The prompt is sent word for word as the system prompt with the base `.tex` and the posting, and contact details are replaced by placeholders before anything is sent. Citations can't be required of free-form LaTeX, so the checks run on the result: it is compiled with pdflatex, and it must fit on one page with no overfull lines. Every number in the compiled text must appear in the base resume. Role headings must match the base resume's employer, dates, and location, and a title can only be shortened. Projects, stack items, and skill-list entries must exist in the base resume, with its commented lines counted as true. The local model checks each rewritten bullet against the bullets of the same entry. Problems go back to the tailoring model with specifics for a bounded number of rounds. Anything unresolved is a hard gate reason, so unsupported claims reach the candidate before anything is submitted.

## Filling applications

Each ATS gets an adapter. Greenhouse, Lever, and Ashby come first because their forms are mostly a single page of standard markup; the Greenhouse adapter also opens forms that company career sites embed in an iframe. Workday is next and is the hardest, with a separate account for every employer, a multi-step wizard, and buttons covered by click-intercepting overlays; the adapter finds controls by Workday's data-automation-id attributes first and by visible names second, because tenants differ. Whenever a page doesn't advance, every adapter stops and records the page's own error text as the reason, so the review queue says what the form wanted. Applications run in a dedicated, persistent browser profile in a visible window, so logins survive between runs and the candidate can watch or step in.

On each page, code reads every field's label, type, options, and whether it's required. Fields whose mapping the candidate has approved before come from a label cache with no model call. For the rest, the local model maps each field to a source (a profile field, a saved answer, the resume upload, an open-ended question, skip, or ask the candidate), and it sees only labels, options, and the names of profile fields, never their values. Code fills in the values: contact details, work authorization for the job's country, voluntary self-identification answers, saved answers, and the tailored PDF. Dropdown and radio answers are matched to the form's options locally with whole-word phrase matching that ignores text in parentheses, so "Female" never matches "male" and "White (Not Hispanic or Latino)" still matches "white". When no single option clearly fits, the question goes to the candidate. Custom widgets count as fields too: dropdown buttons and React comboboxes are opened to read their options, ARIA radio groups and Yes/No button pairs are read as choices, and a value the page refuses to accept turns that field into a question for the candidate rather than a silent gap. The tailoring model drafts answers to open-ended questions from resume facts only, and replies that it needs input when a good answer would require personal facts it doesn't have.

## Accounts and verification

Accounts that the agent creates get a unique generated password, stored in the operating system's keychain. Verification steps are handled as follows.

| Step | How it's cleared |
| --- | --- |
| CAPTCHA | Always by the candidate. The agent leaves the window open, pings them, and waits up to 10 minutes before queuing the job. |
| Emailed code or link | The agent reads the inbox over IMAP, or a Gmail tab in its own browser profile, for up to 2 minutes, then types the code or opens the link. |
| Texted code | The agent reads the macOS Messages database, which iPhone Text Message Forwarding fills, for up to 2 minutes, then types the code. When the page says it texted the candidate, texts are checked first. |

A code typed into the wrong site can hand that site the account the code protects, so these rules are strict. Codes are only ever entered on known ATS domains, never on an unknown site and never by the browser agent, which has no access to this code at all. Only messages that arrived after the request (with a three-minute lookback) and that name this site count: for email, a sender on the site's own domain, or the ATS or company name in the text; for texts, the name in the text. When one sender resends, the newest message wins, and when two different senders' codes match, the candidate decides. A code is a run of 4 to 8 digits, or 5 to 8 capital letters and digits containing both, within 80 characters of a word like "code" or "verification"; "482 913" counts as one code, and years are ignored. Links are opened only when they point at the site's own domain, so links routed through email-tracking redirects go to the candidate. The agent makes one automatic attempt per step, and if the step doesn't clear, it falls back to the candidate. Messages are parsed with regular expressions in local code: their contents and the codes are never sent to a model, logged, or stored.

## The confidence gate

An application auto-submits only when all of these hold: the fit score is 80 or higher and was based on the full posting; every required answer came from the candidate's profile or saved answers; nothing on the form is in the always-ask list (government IDs, date of birth, background checks, references, assessments); no drafted answer is awaiting review, unless the candidate has opted in to sending those unreviewed; the adapter is trusted; the rendered resume passed the text-extraction check; fewer than 15 applications have auto-submitted today; and fewer than 2 have gone to this company in the last 30 days. After submitting, the agent marks the application submitted only once it sees a confirmation. Trust is earned per adapter: every adapter starts untrusted, and becomes eligible after five reviews the candidate approves without changing anything the agent filled (or sooner, by listing it in trusted_adapters). The browser-agent path never auto-submits.

The reasons that send an application to review come in two kinds. Hard reasons are an unanswered required question, an always-ask field the candidate hasn't answered personally, a resume an ATS couldn't read, and the browser-agent path. Soft reasons are a borderline fit score, a posting scored without its full text, an untrusted adapter, an unreviewed draft, and the daily and per-company caps. When the candidate approves an application in the review screen, the soft reasons no longer apply on the next run, because the candidate has looked; the hard reasons always do.

## Review and learning

Anything that doesn't clear the gate goes to a review queue with a screenshot of the filled form, the tailored PDF, the reasons it's there, and the questions waiting on the candidate. Postings with no adapter, including Easy Apply and Indeed Apply jobs, go to a manual queue with the PDF and drafted answers ready. The candidate has four choices for each item. Saving answers records them as that job's own answers, optionally saves them to the answer bank for similar questions, and puts the field mappings the candidate let stand into the label cache, so those questions are answered next time without a model call; the job is retried on the next run. Approving does the same and marks the job approved, so the next run submits it. The other two are marking it applied by hand, and skipping it. Either way the next run reuses the exact tailored resume and drafted answers the candidate saw, rather than generating new ones. A review where the candidate changed nothing the agent had filled counts toward that adapter's trust, so the agent needs the candidate less over time. The screen shows each tailored bullet beside the master-resume lines it came from, because the same 2026 study found that unaided reviewers missed subtle embellishments about half the time, and named that kind of side-by-side view as the tooling they needed.

## Models, cost, and hardware

| Step | Default model | Why |
| --- | --- | --- |
| Extracting postings from emails and threads | Local Qwen4-35B-A3B | High volume, simple task |
| Fit scoring | Local | The highest-volume step |
| Field mapping | Local | Many calls; it sees names only, and the review queue and label cache catch mistakes |
| Checking rewrites against sources | Local | Cheap, and independent of the model that wrote them |
| Tailoring and drafted answers | OpenAI GPT-6.2 Sol, medium effort | The text employers actually read; $2 per million input tokens, $10 per million output |
| Sites without an adapter (optional) | Claude browser use tool | Long-tail forms; never submits |
| Verification codes | None | Regular expressions only |

Any step can be switched between a local model (through Ollama, Magnitude, or any OpenAI-compatible server such as llama.cpp's llama-server or LM Studio) and a cloud model in one line of configuration: `openai/<model>` for OpenAI's Responses API, `codex/<model>` for the Codex CLI, or a Claude model id. Local steps cost nothing per token. With GPT-6.2 Sol used only for tailoring and drafted answers, at $2 per million input tokens and $10 per million output tokens, the author's rough estimate in LaTeX mode is 10 to 25 cents per application at medium effort, plus web-search fees; OpenAI bills a cache write each time it caches a prompt, which trims the savings from resending the base resume. Requests go out with storage off and strict JSON Schema output for structured steps. The local model needs about 20.5 GB of memory through llama.cpp, which leaves its large Engram lookup table on the SSD, or about 48 GB through Ollama's build. A context window of at least 16K tokens is required, because a resume plus a posting doesn't fit in smaller defaults, and turning the model's thinking off makes these steps much faster.

Any step can instead run through a subscription CLI under the candidate's own sign-in, with no API key: the Codex CLI (`codex exec`) with a ChatGPT plan, or Claude Code (`claude -p`) with a Claude plan. Each call runs in an empty temporary folder with no saved session. Codex runs with a read-only sandbox and a JSON Schema for structured steps; because it keeps its own agent instructions, the step's system prompt opens the task rather than replacing them. Claude Code's system prompt flag replaces its default prompt outright. The trade-offs: usage counts against plan limits; the consumer plans' training settings apply to these sessions; and the browser agent stays on the Claude API. When a plan's usage limit is reached or the API credit runs out, the run stops and notifies the candidate, and the remaining work waits for the next run.

Application history covers every route a job can take. Jobs are recognized by a loose company-and-title key, and also by posting address with tracking parameters removed. Applications the candidate made without the agent are recorded from inbox confirmations (receipts, rejections, next steps), by URL, or by CSV import. A confirmation that names no role counts toward the per-company cap without blocking a specific posting, and recording an application also removes the job from the review queue, so nothing is submitted twice.

Answers from the review screen are remembered by default, in the place the agent consults first. Blank profile facts are written into profile.yaml in place, with comments preserved; null answer-bank entries are filled; new questions become new entries; and questions that name the employer can be kept per employer under `by_company`. Drafted essays, uploads, and always-ask fields are never stored.

A voice window (`jobagent voice`) lets the candidate talk to the agent. It is a local web page opened as an app window, and the browser records the microphone. The local server transcribes speech with Whisper on the laptop and speaks replies with the system's voices. A model turns each request into one action from a fixed list, using a state summary of job and company names and counts. Local code performs the action and reports results from the agent's own records. Answers to application questions, confirmations, and a handful of quick commands never reach a model. Runs and single applications wait for a spoken yes, and approval stays in the review screen. The server binds to 127.0.0.1, checks the Host header against DNS rebinding, and requires a per-launch token on every API call. A shared run lock and a pause flag coordinate voice-started, scheduled, and terminal runs.

Two steps only choose rather than write: form mapping and claim checking. Either can run on a decision model (Kev, over the /v1/systemone API), which returns calibrated probabilities in one forward pass. A field's winning probability becomes its mapping confidence, and a rewrite passes only at 80% or higher. `jobagent evaluate` compares models before a switch, using the candidate's approved mappings as the answer key and synthetic perturbations of their own bullets for claim checks; false passes are the key measure. Magnitude can serve the local generative steps through its OpenAI-compatible API, and doctor verifies that each local backend honors JSON schemas.

Each tailored resume gets an ATS keyword score in the style of Resume Matcher's: posting terms extracted once and cached, whole-term literal matching, required terms weighted double. The score is reported alongside a ceiling, the best the base resume could honestly reach. When a target is set, the LaTeX fix loop requests only missing terms that the base resume attests; terms the candidate doesn't have are reported as gaps.

## Data boundaries and permissions

| Data | Where it goes |
| --- | --- |
| Contact details, address, work authorization, self-ID answers, consent decisions | Stays in local files; typed into forms by code |
| Account passwords | Operating system keychain |
| Email and text-message contents, verification codes | Read in memory by local code; never stored or sent anywhere except the code, into the form that asked for it |
| Field labels, options, names of profile fields | Local model |
| Master resume (no contact details) and posting text | Local model for scoring and checks; the tailoring provider (OpenAI by default) for tailoring and drafted answers |
| Page contents on unknown sites | Claude, only on the optional browser-agent path |

The candidate grants a few permissions. An IMAP app password is needed for alert emails and emailed codes. A Gmail session in the agent's browser profile is optional; Google sometimes refuses sign-in in a browser under automation, and IMAP is the fallback. Full Disk Access on macOS, also optional, is needed to read the Messages database. It grants the app that runs the agent far more than Messages, so it's worth enabling only if the candidate is comfortable with that. The reader opens only that database, read-only, and only looks at messages that arrived after the request. Texts on Windows, through Phone Link, aren't supported, because its storage is undocumented.

## Security model

Postings, emails, and web pages are untrusted input, and some postings now include instructions aimed at AI tools. Every prompt marks posting and page text as data. Models return structured outputs that code validates, and no model output can act directly: the resume's source citations mean an injected instruction can't add anything to it, and field mappings can only point at profile fields that exist.

The verification rules exist because of one-time-code relay, where a hostile page triggers a code from another service and asks for it. Codes therefore flow only to known ATS domains, only from messages that name the site, and never to the browser agent.

Account safety comes from staying inside normal use. The agent never automates LinkedIn or Indeed, caps daily and per-company volume, and leaves CAPTCHAs to the candidate.

The browser agent is the riskiest component, so it's isolated. It only runs when the candidate starts an attended run, and it runs in a fresh browser context with no logins, separate from the persistent profile that holds ATS sessions and possibly Gmail. It never sees the candidate's values: it types placeholders such as {{contact.email}} that the executor swaps for real values, the executor redacts the candidate's name, contact details, links, and self-identification choices from everything it reads back, field contents are reported only as filled or empty, and screenshots are off. An executor guard checks every action it takes: navigation must stay within an allowlist of the application's sites, uploads are limited to the tailored resume, script execution is off, and clicks on submit, apply, register, or agree controls are refused so the candidate can approve them.

Secrets live in the keychain, never in configuration files, prompts, or logs.

## Failure handling

| Failure | What happens |
| --- | --- |
| A local model returns malformed output | The field goes to the candidate, the rewrite reverts, or the posting waits for the next run |
| No code arrives within 2 minutes, or two senders' codes match | The candidate is pinged; after 10 minutes the job is queued |
| A verification source fails (IMAP down, Gmail signed out, no disk access) | That source is skipped for this attempt; the others continue |
| A required question has no answer | The page stops there and the job goes to the review queue |
| No confirmation after submitting | The job goes to the review queue rather than being logged as submitted |
| No adapter for the site | The manual queue, with the PDF and drafted answers ready |
| The rendered resume's text can't be extracted | The job goes to the review queue |
| The local model server isn't running | The run stops with a message saying which server it couldn't reach |

## Deliberately not automated

The agent doesn't touch LinkedIn's or Indeed's sites, solve CAPTCHAs, or enter verification codes on unknown sites. It doesn't answer anything in the always-ask list, and it doesn't check a certification or consent box without the candidate's standing decision recorded in their profile. These are choices about risk, not missing features.

## Build order and status

The build order is: discovery and scoring, sending a daily digest with no applying; then tailoring and the PDF; then Greenhouse, Lever, and Ashby adapters with every application reviewed, which builds up the answer bank and label cache; then auto-submit; then Workday; then the browser agent.

Everything in this document is implemented in Python (Playwright, Pydantic, SQLite, Streamlit). The test suite covers option matching, value lookup, the fabrication checks, the gate including the approval path, discovery parsing, the verification flow, the model backends, configuration, history, the review actions, and the browser agent's guardrails. End-to-end tests drive real Chromium through imitation sites: a Greenhouse application that goes to review, is approved, and submits on the next run; a Workday account creation, wizard, and submission; and a Workday sign-up that stops because the candidate hasn't recorded consent. Nothing has yet run against live job sites, live models, a real Gmail session, or a real Messages database, which is why every adapter starts untrusted.
