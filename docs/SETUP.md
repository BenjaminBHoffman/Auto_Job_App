# Setting up the assistant

This guide takes you from a fresh Mac to a working assistant you can talk to from the Mac, your iPhone, your PC,
and Siri. It assumes no experience with Terminal: type each command exactly as shown, press Return, and wait for it
to finish before the next one. Steps 1 to 13 give you a working assistant; steps 14 to 22 add research, job
applications, and your other devices; step 23 lists optional extras.

It was written for an Apple Silicon Mac with 64 GB of memory and plenty of free disk space (the local model needs
about 20 GB of memory and 30 GB of disk).

## Step 1. Check your Mac

Open **Terminal** (press Command-Space, type Terminal, press Return) and run:

```
uname -m
```

It should print `arm64` (Apple Silicon). If it prints `x86_64`, the speech engines won't run; everything else will.

## Step 2. Install Homebrew

Homebrew installs the other tools. Run the installer from https://brew.sh:

```
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

When it finishes, it prints two commands under "Next steps"; run them, so Terminal can find Homebrew. Check it with
`brew --version`.

## Step 3. Install the tools

```
brew install python@3.12 ffmpeg llama.cpp
brew install --cask mactex-no-gui docker tailscale
```

These are Python, ffmpeg (for speech recognition), llama.cpp (the local model's server), LaTeX (for resumes),
Docker (for the search engine), and Tailscale (for your other devices). The LaTeX download is large; let it finish.

## Step 4. Unpack the assistant

Unzip `assistant.zip` into your home folder, so you have a folder called `assistant`. Then create its Python
environment and install it:

```
cd ~/assistant
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev,speech]'
```

Every time you open a new Terminal window to use the assistant, run `cd ~/assistant` and
`source .venv/bin/activate` first.

## Step 5. Install the applier's browser

```
playwright install chromium
```

## Step 6. Check the tests

```
pytest
```

Every test should pass. If one fails, nothing is broken on your accounts: copy the failure and ask for help before
going on.

## Step 7. Create the home folder

```
assistant init
```

This creates `~/assistant-home`, with `config/assistant.yaml` (the settings, all commented) and `.env` (your
secrets, readable only by you).

## Step 8. Add your OpenAI key

Open the secrets file in TextEdit:

```
open -e ~/assistant-home/.env
```

After `OPENAI_API_KEY=`, paste your key from https://platform.openai.com/api-keys, save, and close. The key is sent
only to OpenAI, and is never logged.

## Step 9. Download the local model

Run the local model once by hand, so it downloads (about 20 GB; this takes a while):

```
llama-server -hf unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS --host 127.0.0.1 --port 8080
```

When it prints that the server is listening, press Control-C to stop it. From step 10 on, it runs by itself.

## Step 10. Start the background services

```
assistant init --launch-agents
```

This writes four LaunchAgents to `~/Library/LaunchAgents`, each checked to be a valid plist, and prints a
`launchctl bootstrap` command for each. Run each command it prints. The agents are:

- `com.assistant.llama`: the local model on port 8080. It frees its memory after 10 minutes without requests and
  reloads on the next one (the first answer after a quiet spell takes a few seconds longer);
- `com.assistant.voice`: the voice window's server on port 8765, the event watcher, and the weekly reflection;
- `com.assistant.jobs`: a job run at 10:00, 14:00, and 18:00;
- `com.assistant.brief`: the morning brief at 08:30;
- `com.assistant.hindsight`: the learning server, written only when learning is on (step 23);
- `com.assistant.duplex`: the live conversation engine, written only when `voice.duplex` is on (see the end).

They start again at every login. To restart one, for example the voice server:
`launchctl kickstart -k gui/$(id -u)/com.assistant.voice`. To stop the local model completely (say, on a long
flight), unload its agent with `launchctl bootout gui/$(id -u)/com.assistant.llama`, and bring it back with the
`launchctl bootstrap` command printed above. While it's stopped, the brain falls back to OpenAI and the job
applier's runs wait.

## Step 11. Run the doctor

```
assistant doctor
```

It checks everything once and says how to fix each problem. The first run asks the local model and OpenAI one tiny
question each, which costs a fraction of a cent. Fix anything marked ✗, then run it again.

## Step 12. Talk to it in Terminal

```
assistant voice --text
```

Try "help", "remember that I prefer remote roles", and "what do you remember". Press Return on an empty line to stop.

## Step 13. Open the voice window

Open http://127.0.0.1:8765/ in Safari or Chrome on the Mac and allow the microphone. Click the microphone (or press
Space) and speak; the assistant answers aloud. Talking over a reply stops it.

## Step 14. Set up the search engine

Open the Docker app once (from Applications) and let it finish starting. Then:

```
assistant research setup
```

It writes SearXNG's settings and prints a `docker run` command; run that command. Then try:

```
assistant research ask "what is new in fusion power"
```

## Step 15. Set up the job applier

```
assistant jobs init
```

This copies six files into `~/assistant-home/config/jobs/`. Open each one and fill it in:

- `profile.yaml`: your details, used only by code to fill forms (models only ever see the field names);
- `master_resume.tex`: your resume in LaTeX (keep your name, email, and phone in it as you'd write them);
- `tailor_prompt.txt`: the instructions the tailoring model gets, word for word;
- `answer_bank.yaml`: answers to questions many applications ask;
- `settings.yaml`: the titles and locations you want, and the submit gate's limits;
- `master_resume.yaml`: only for the structured resume mode.

To let the applier create Workday accounts for you, add this to `profile.yaml`:

```
consents:
  privacy_notice: true
```

## Step 16. Find your first matches

```
assistant jobs discover
```

It reads the job boards, scores each posting against your resume and preferences, and saves the best matches. Run
`assistant doctor` again: it now checks that your resume compiles and your profile is complete.

## Step 17. Sign in to job sites (optional)

For a site where you already have an account, sign in once in the applier's own browser; the sign-in is kept:

```
assistant jobs login https://jobs.example.com
```

## Step 18. Let it read verification codes (optional)

Some sites email or text a code. To read codes from your email, store an app password (from your email provider's
security settings) in the Keychain; the command asks for it, so it never appears on screen:

```
security add-generic-password -s jobagent:imap -a you@example.com -w
```

Then fill in `email_alerts:` in `config/jobs/settings.yaml`. To read codes from texts too, add `sms` to
`verification: sources:` and give Terminal Full Disk Access in System Settings > Privacy & Security.

## Step 19. Your first run, and the review screen

```
assistant jobs run --limit 3
assistant jobs review
```

The first applications wait for you, since every site starts untrusted. In the review screen, check each answer,
choose "remember this answer" where it helps, and approve. The next run submits what you approved. Once a site has
five clean approvals, its applications can go out on their own, within your daily limits.

## Step 20. Reach it from your other devices

Open the Tailscale app, sign in, and install Tailscale on your iPhone and PC with the same account. In the Tailscale
admin console (https://login.tailscale.com/admin/dns), turn on MagicDNS and HTTPS certificates. Then:

```
assistant remote setup
tailscale serve --bg 8765
```

The window is now at `https://<your-mac>.<your-tailnet>.ts.net/`, for your devices only. Never use Tailscale
Funnel for it: that would put it on the public internet.

## Step 21. Pair your iPhone and PC

```
assistant devices pair
```

It shows a code such as `ABCD-EFGH`, good once, for 10 minutes. On the iPhone or PC, open the address from step 20,
type the code, and add the page to your Home Screen. Remove a device at any time with
`assistant devices remove "Old Phone"`.

## Step 22. Ask by Siri

```
assistant devices add "Siri Shortcut"
```

It shows a key, once; copy it. On the iPhone, open **Shortcuts**, tap +, and add these actions in order:

1. **Dictate Text**.
2. **Get Contents of URL**: the address from step 20 followed by `api/ask`; Method POST; add a header
   `Authorization` with the value `Bearer ` followed by the key; Request Body JSON, with a text field `text` set to
   Dictated Text.
3. **Get Dictionary Value**: get the value for `say` in Contents of URL.
4. **Speak Text**: Dictionary Value.

Name the shortcut "Ask Assistant", then say "Hey Siri, Ask Assistant".

## Step 23. Optional extras

- **Learning from outcomes:** `pip install '.[learning]' hindsight-api`, set `learning: enabled: true` in
  `assistant.yaml`, run `assistant init --launch-agents` again, and bootstrap `com.assistant.hindsight`. Suggestions
  then come once a week; nothing changes until you accept one.
- **Hands-free wake word:** set `voice: wake_word: hey_jarvis` and turn on "Hands-free" in the window.
  openWakeWord's pre-trained models are for personal, non-commercial use.
- **Decision models:** serve Kev with `llama serve -hf ggml-org/Kev-4B-GGUF --port 9931`, then compare it with
  `assistant jobs evaluate --model kev/default` before using it.
- **Claude models:** `pip install '.[claude]'`, add `ANTHROPIC_API_KEY` to `.env`, or install Claude Code and sign in.
  Check `claude --help` against the flags in `docs/DESIGN.md` first.
- **Performance tracking:** `assistant telemetry on`, then `assistant telemetry report` after a few days.

Everyday commands: `assistant brief --print`, `assistant jobs status`, `assistant jobs pause --days 3`,
`assistant log --days 1`. The services' logs are in `~/assistant-home/logs`.

## Live conversation with a persona (optional)

The window's Converse switch turns the assistant into a live conversation partner. PersonaPlex, NVIDIA's full-duplex
speech model, runs on the Mac and listens while it talks, so you can interrupt it and it can interrupt you. When you
ask for something to be done, the assistant takes the floor, does it, answers, and hands the floor back. It needs
about 6 GB of memory. The model's licences (CC BY-NC 4.0 and the NVIDIA Open Model License) allow personal,
non-commercial use only.

1. Install uv, and download PersonaPlex Edge (about 5.6 GB) into your home folder:

   ```
   brew install uv
   pip install -U 'huggingface_hub[hf_xet]'
   hf download Mayank022/personaplex-edge-q4 --local-dir ~/personaplex-edge-q4
   cd ~/personaplex-edge-q4 && uv sync && uv run personaplex-edge inspect --artifact . --verify
   cd ~/assistant
   ```

2. Choose a persona. `assistant init` puts Jarvis and Ultron in `~/assistant-home/config/personas`; `voice: persona:`
   in `assistant.yaml` picks one, and you can copy either file to make your own. To give a persona a voice from a
   recording, save 10 to 30 seconds of clear speech next to its file, set `voice.recording` to the file's name, and
   set `voice.rights` to who is speaking and why you may use the voice, for example "My own voice". Use only your
   own voice or a voice actor's, with their written consent. Then check it:

   ```
   assistant persona check
   ```

3. Set `voice: duplex: true` in `assistant.yaml`, write the LaunchAgents again, and bootstrap the new one,
   `com.assistant.duplex` (its first start builds the persona's voice, which takes a minute):

   ```
   assistant init --launch-agents
   launchctl kickstart -k gui/$(id -u)/com.assistant.voice
   ```

4. Check that everything answers, and see the engine's built-in voices:

   ```
   assistant doctor
   assistant persona voices
   ```

5. Open the window, tick Converse, and talk. Wear headphones: speakers can echo PersonaPlex's voice back into the
   microphone, where it may be mistaken for you.

