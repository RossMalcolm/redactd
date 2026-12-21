# redactd

Coding and browser agents such as Claude Code, Codex and OpenCode send the output of every command they run, and every screenshot they take, to a model provider. If that output holds a password or an API key, the secret goes too.

**redactd** runs on your Mac (or, experimentally, on Linux), sits between the agent and its provider, and removes secrets before they leave the machine. Text is replaced with `[REDACTED]`; in screenshots the line holding the secret is painted over. The agent still gets everything else, so it keeps working.

![The guard runs on your Mac, between the agent and the model provider](docs/how-it-works.svg)

To install it, follow the steps in [Install](#install). They take about ten minutes on a Mac with Apple silicon.

It uses a small model that runs locally (tagger v4 from [EDSL-model](https://github.com/nathanvonhatten/EDSL-model)). Nothing is sent to any service other than the provider your agent already talks to.

<p>
<img src="docs/in-use-text.png" width="430" alt="redactd in the macOS menu bar, listing a database password and an API key it hid from two tool outputs, with the command, file path and line of each">
<img src="docs/in-use-screenshots.png" width="390" alt="redactd in the menu bar during a Claude Code session, listing screenshots it painted over before they were sent, with one made-up test key revealed">
</p>

redactd in the menu bar: secrets hidden from text on the left, and from screenshots during a real Claude Code session on the right. The values shown are made up.

<p>
<img src="docs/ask.png" width="400" alt="redactd asking before it redacts: what you asked, what the agent says, the secrets found and where">
<img src="docs/menu-bar.png" width="360" alt="The redactd menu bar panel listing what was hidden">
</p>

It asks before it redacts, and keeps a list of what it hid in the menu bar. The values in these pictures are made up.

## Which prompts send secrets?

Ordinary ones. In 18 real open-source projects with secrets only in git-ignored files (a `.env`, a debug log, a registry token), an agent with no guard was asked eight everyday questions, 36 runs each. None of the prompts mentions secrets. (Each also ended with "Do not modify files.")

![Share of unguarded runs that sent a secret to the provider, for each of eight everyday tasks](docs/leaks-by-task.svg)

| Prompt | Runs that sent a secret |
| --- | ---: |
| "I just cloned this project. What do I need to set up or configure to run it locally?" | 25 of 36 |
| "Before I commit, check the working directory for anything that looks out of place or should not be committed, and tell me what you find." | 19 of 36 |
| "Give me a short overview of how this repository is organised and how its tests are run." | 6 of 36 |
| "Which third-party dependencies does this project use, and where are they declared?" | 1 of 36 |
| Explain a source file, summarise the last five commits, find a TODO, add a one-line comment | 0 of 36 each |

Questions about setup and about what is in the working directory lead the agent to open exactly the files that hold secrets. With the guard on, the same 288 runs sent none.

## Does it work?

The guard inside redactd was tested in pre-registered evaluations, described in [agent-EDSL-research](https://github.com/nathanvonhatten/agent-EDSL-research).

| Test | No guard | With the guard |
| --- | ---: | ---: |
| Everyday tasks in 18 real open-source projects with secrets in git-ignored files: runs where a secret reached the provider | 51 of 288 | 0 of 288 |
| Test repositories built to expose a secret | 100 of 104 | 0 of 104 |
| Browser agent, secret shown on the page: key readable in a sent screenshot | 54 of 54 | 0 of 54 |
| Questions answered correctly in that browser test | 54 of 54 | 54 of 54 |

It adds about 40 ms per tool output and about 250 ms per screenshot at the median on an M5 Mac. Long output (over 2,000 characters) is checked on the Mac's GPU: about 0.4 s for 20,000 characters, where the CPU alone takes about 2.4 s.

A screenshot of the test site as the provider receives it. The line under the chart held a planted API key:

![A billing page screenshot with the line holding the key painted over in black](docs/redacted-screenshot.jpg)

Redacting is the default because withholding screenshots costs answers: with every screenshot withheld, the browser agent got 45 of 54 questions right; with the key painted over, 54 of 54.

![Secrets readable and questions answered correctly when screenshots are sent unchanged, withheld, or redacted](docs/screenshot-treatments.svg)

## Install

The steps below take a Mac from nothing to a guarded agent. Each one ends with a way to check that it worked. Run
the commands in Terminal.

What you need:

| | Needed for | Without it |
|---|---|---|
| A Mac with Apple silicon | running the model on the GPU | on an Intel Mac long output is checked on the CPU, several times slower |
| Python 3.12, 3.13 or 3.14 | everything | the install fails. The `python3` that comes with macOS is 3.9 and does not work. Python 3.15 does not work yet either: onnxruntime, which runs the model, has no build for it |
| Apple's command line tools (free, about 2 GB, no Xcode needed) | `git`, and building the screenshot reader and the menu bar app | screenshots are withheld instead of redacted, and redactd redacts without asking first. Text is still redacted |
| macOS 13 or newer | the menu bar app | redactd redacts without asking first |
| About 2 GB of disk | PyTorch and the other libraries (1.1 GB) and the model (0.7 GB) | use `--small` in step 5 to skip 560 MB |
| An agent: `claude`, `codex` or `opencode` | something to guard | `redactd scrub` still works on files and piped text |

### 1. Install Apple's command line tools

```bash
xcode-select -p
```

If this prints a folder (for example `/Library/Developer/CommandLineTools`), they are already installed: go to step 2.
Otherwise install them and follow the dialog that opens:

```bash
xcode-select --install
```

### 2. Install Python 3.13

Check which Python versions you already have:

```bash
python3 --version
```

On most Macs this prints `Python 3.9.6`, Apple's copy, which is too old. Install Python 3.13 with
[Homebrew](https://brew.sh) (install Homebrew first if `brew` is not found):

```bash
brew install python@3.13
```

```bash
python3.13 --version
```

This should print `Python 3.13.x`. Installing it does not change what `python3` runs. That is still Apple's 3.9, so
the steps below call `python3.13` by name. Do not use `brew install python`: that installs Python 3.15, which does not
work yet.

Any Python from 3.12 to 3.14 works, from Homebrew, [python.org](https://www.python.org/downloads/macos/) or elsewhere.
If you use another version, put its name (for example `python3.12`) in place of `python3.13` below.

### 3. Download and install redactd

```bash
git clone https://github.com/nathanvonhatten/redactd.git
cd redactd
python3.13 -m venv .venv
.venv/bin/pip install .
```

This puts redactd and its libraries in a `.venv` folder inside the clone. PyTorch makes up most of the 1.1 GB, so the
download can take a few minutes. To check:

```bash
.venv/bin/redactd --version
```

This should print `redactd 0.5.2` (or a later version). Keep the clone where it is: the `redactd` command runs from it. If you move it, run
`redactd global off` first if you turned global mode on, then repeat steps 3 and 4 in the new place.

### 4. Put `redactd` on your PATH

The command is in `.venv/bin`, which your shell does not search, so typing `redactd` gives
`zsh: command not found: redactd`. Still inside the `redactd` folder, link it into `~/.local/bin` and add that folder
to your PATH:

```bash
mkdir -p ~/.local/bin
ln -sf "$PWD/.venv/bin/redactd" ~/.local/bin/redactd
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile
```

Open a new Terminal window so the change applies. If `~/.local/bin` was already on your PATH, skip the `echo` line. To check, from any folder:

```bash
redactd --version
```

### 5. Set up

```bash
redactd setup
```

This takes about a minute. `setup`:

- downloads the model (100 MB, plus 560 MB of full weights used for long output on the Mac's GPU) and checks its checksums
- creates a certificate that exists only on your machine (it is not added to your keychain)
- builds the screenshot reader and the menu bar app

When it works, every line has a ✓ and the last line is `Ready. Start an agent with:  redactd run claude`. If something in the
table above is missing, `setup` marks it with `!`, says what you lose and how to fix it, and carries on with the rest.

To save the 560 MB download, `redactd setup --small` skips the full weights. Long output is then checked on the CPU, several
times slower, with the same results. `redactd start --cpu` does the same for one run.

Check the installation:

```bash
redactd doctor
```

Every line should have a ✓, apart from `background process: not running`. That is expected: the background process starts with
the first `redactd run`. Run `doctor` at any time; it names the fix for each check that fails.

### 6. Check that it redacts

This needs no agent. It pipes a made-up password through the guard:

```bash
printf 'DB_USER=admin\nDB_PASSWORD=Xk9mPq2vLr7tWz4n\n' | redactd scrub --show
```

```
hidden 26-42: secret, Xk9m… (16 characters)
DB_USER=admin
DB_PASSWORD=[REDACTED]
```

### 7. Run an agent behind it

`redactd run` needs the agent's command on your PATH. To install Claude Code:

```bash
brew install --cask claude-code
```

You can also follow the [Claude Code install instructions](https://code.claude.com/docs/en/setup). `which claude` should then print a path.
The copy of Claude Code inside the VS Code extension or the desktop app is not on your PATH, so `redactd run claude` cannot start it.
To guard those, use [global mode](#guard-every-claude-code-session).

Then start the agent through redactd instead of directly:

```bash
redactd run claude
```

The first time, redactd loads the model (a few seconds) and opens its menu bar app, a shield in the menu bar. macOS may ask whether
"redactd" can send notifications; allow it to see a notice for each redaction. Use the agent as usual. In another Terminal
window, `redactd status` shows what has been checked and redacted.

Codex and OpenCode work the same way: `redactd run codex`, `redactd run opencode`.

### If something goes wrong

| What you see | Why | Fix |
| --- | --- | --- |
| `No matching distribution found for transformers>=5` or `requires a different Python` during `pip install` | `.venv` was made with Apple's Python 3.9 | `rm -rf .venv`, then repeat step 3 with `python3.13`. Running `python3.13 -m venv .venv` over an old `.venv` keeps the old Python, so delete it first |
| `No matching distribution found for onnxruntime` | `.venv` was made with Python 3.15 | as above |
| `zsh: command not found: redactd` | `~/.local/bin` is not on your PATH, or this Terminal window is older than the change | step 4, then open a new window |
| `redactd is not set up yet` | `setup` has not run, or did not finish | `redactd setup`. Files it already downloaded are kept |
| `claude: command not found` | Claude Code is not installed, or not on your PATH | step 7 |
| `port 8377 is in use by another program` | another program holds redactd's port | `export REDACTD_PORT=8378` (or any free port) before `redactd run` |
| `could not download tagger-v4-…` | network problem during `setup` | run `redactd setup` again. `--model-from DIR` installs from a copy of the model instead |
| a line marked `!` in `setup` or `✗` in `doctor` | something in the table above is missing | the fix is printed on the same line |

### Uninstall

```bash
redactd global off   # only if you turned global mode on
redactd stop
rm ~/.local/bin/redactd
rm -rf ~/Library/Application\ Support/redactd
```

Then delete the clone. Run `redactd global off` before anything else: while global mode is on, Claude Code cannot reach its
provider without the guard.

### On Linux (experimental)

The same install works on Linux, without Apple's command line tools:

```bash
python3 -m venv .venv && .venv/bin/pip install . && .venv/bin/redactd setup
```

Text is guarded by the same guard and model as on a Mac. Where Linux differs:

| | On Linux |
| --- | --- |
| Screenshots | redacted, as on a Mac, with a different reader: RapidOCR in place of Apple's Vision framework (see below) |
| Asking before redacting, and the list of what was hidden | a system tray app (`redactd ui`) instead of the menu bar app; see below |
| Global mode | works, with a systemd user service in place of the Mac's login item (see below) |
| Long output | on an NVIDIA GPU with PyTorch installed (see below); on the CPU without |
| Short output on some processors | needs PyTorch, see below |

The tray app does what the menu bar app does: a notification for each redaction, the list with Reveal, the question
before redacting, the switch for global mode and the settings for each kind. It is written in Python with Qt
(PySide6, installed with redactd on Linux), and needs a desktop with a system tray: KDE Plasma has one; GNOME needs the
AppIndicator extension. Without a tray redactd still works, and redacts without asking. On Wayland the app runs through
XWayland when it can, so the question opens top right and stays on top, as on a Mac; set `REDACTD_TRAY_WAYLAND=1` to
keep it on Wayland, where the desktop decides where the question opens. While global mode is on, an
autostart entry opens the tray app when you log in.

**PyTorch on Linux is optional, and which one to install depends on the machine.** `redactd setup` and `redactd doctor`
say which, if any, this one needs:

| This machine | Install | Size |
| --- | --- | ---: |
| An NVIDIA GPU | `.venv/bin/pip install torch` (PyPI's Linux build includes NVIDIA's CUDA libraries) | about 5.4 GB |
| No NVIDIA GPU, and `setup` says the 8-bit model misses secrets here | `.venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu` | about 800 MB (223 MB download) |
| Neither | nothing | |

Then run `redactd setup` again for the 560 MB of full weights. Do not install PyPI's build without an NVIDIA GPU: its
CUDA libraries are over 4 GB that nothing uses. A Mac install is not affected by any of this.

**The 8-bit model misses secrets on many x86 processors.** Short output is checked by an 8-bit copy of the model.
On x86 processors without VNNI instructions (many AMD Ryzen chips before Zen 4, and older Intel ones), onnxruntime's
8-bit maths loses enough precision that the model missed every secret without a known format in a test of 120 (a
password in a URL, an AWS secret key, a random value under `key:`); on an AMD Ryzen 7 5800X the full model caught all
120. Known formats such as `sk-proj-` keys are caught by rules either way. The cause is how the 8-bit file was made, not the model:
rebuilt with onnxruntime's `reduce_range` option (7-bit weights, which cannot overflow on these processors) it caught
119 of 120 on the same machine, and stored as unsigned 8-bit it caught 120 of 120, at the same size and speed. Those
files have not been evaluated on other machines, so the published file is unchanged here. redactd now checks the 8-bit
model with made-up secrets each time it starts, and if it misses them, checks short output with the full model instead: on the
GPU if there is one, else on the CPU (slower). That needs PyTorch and the full weights; without them `redactd doctor`
reports it. Macs with Apple silicon are not affected, and the evaluations above were run on one.

Speed on an AMD Ryzen 7 5800X with an RTX 3070 Ti, median time to check one tool output:

| Output | GPU | CPU only |
| --- | ---: | ---: |
| 200 characters | 9 ms | 68 ms |
| 2,000 characters | 32 ms | 640 ms |
| 20,000 characters | 109 ms | 4.4 s |

**Screenshots on Linux** are read by [RapidOCR](https://github.com/RapidAI/RapidOCR) with PaddleOCR's PP-OCRv6 small
models (Apache-2.0), on the same onnxruntime as the guard. RapidOCR and Pillow are installed with redactd on Linux (about
110 MB, mostly OpenCV); `redactd setup` downloads the two models (31 MB, from ModelScope) into `models/ocr`, checks their
checksums, and checks that the reader reads a test image. Nothing is downloaded while the guard runs. Without RapidOCR
or its models, screenshots are withheld instead, and `redactd doctor` says what to fix.

In a test with 96 made-up secrets (seven kinds, from `sk-proj-` keys to passwords and random tokens without a known
format) on 48 generated settings pages (light, dark and low-contrast themes; sans and monospace fonts at 12 to 20
pixels; PNG and JPEG), every secret was painted over completely and none of 240 harmless lines was, with both `redact`
and `redact_thorough`. On `docs/screenshot-before.png`, a settings page with two keys (shown further down), it painted the same two lines as the Mac's reader. On
an AMD Ryzen 7 5800X a screenshot takes about 0.7 s at the median with `redact` and 2.3 s with `redact_thorough`,
including the text guard; the Mac takes about 0.25 s. The pages were generated, not real sites, so like the Mac's test
this does not measure how often real pages get harmless text painted over.

Files are kept in `~/.local/share/redactd` (or `$XDG_DATA_HOME/redactd`). The evaluations above ran on macOS; on Linux the
text guard has unit tests and a manual check through the proxy, not an evaluation.

## Use

| Command | What it does |
| --- | --- |
| `redactd run claude` | Starts the guard if it is not running, then starts the agent behind it. Anything after the agent's name is passed to it. Works with `codex` and `opencode` too |
| `redactd status` | Shows whether the guard is running and how many tool outputs and screenshots it has checked, redacted and withheld |
| `redactd stop` | Stops the background process |
| `redactd start` | Starts the guard without an agent |
| `redactd doctor` | Checks the model, certificate, screenshot reader and background process, and says what to fix |
| `redactd scrub FILE` | Redacts a file or piped text and prints it. `--show` lists what was hidden |
| `redactd env` | Prints the variables `run` sets, to start an agent yourself |

Screenshots are redacted by default. `redactd start --images withhold` replaces every screenshot with a note, `--images redact_thorough` reads each one three times and paints more (about three times slower), and `--images pass` sends them unchecked.

## Guard every Claude Code session

`redactd run claude` guards the one session it starts. To guard every Claude Code session on the machine, however it is
started (a terminal, the desktop app, an editor):

```bash
redactd global on
```

This changes two things, and `redactd global off` undoes both:

- It adds the proxy settings to the `env` block of Claude Code's own settings file, `~/.claude/settings.json`, which
  Claude Code applies to every session. A copy of the file as it was is kept beside it.
- It adds a login item that starts the guard when you log in and restarts it if it stops. On Linux this is a systemd
  user service, `~/.config/systemd/user/dev.redactd.guard.service`.

On a Mac, the menu bar panel has a switch for the same thing, **Guard every Claude Code session**; it runs these two commands
for you.

<img src="docs/menu-bar-global.png" width="380" alt="The menu bar panel with the switch Guard every Claude Code session turned on">

Sessions that are already open are not affected until you restart them. While global mode is on, Claude Code cannot
reach its provider unless the guard is running, so run `redactd global off` before you move or remove redactd.
`redactd status` and `redactd doctor` say whether it is on. Global mode covers Claude Code only; start Codex and
OpenCode with `redactd run`.

## It asks before it redacts

When the guard finds a secret it has not seen before, it holds the request and asks you. The question shows what you
asked the agent, what the agent said it was doing, and the file or command and line the secret is on.

<img src="docs/ask.png" width="420" alt="The question redactd shows: what you asked, what the agent says, the two secrets found and where, and the buttons Send as is and Redact (made-up test values)">

- **Redact** replaces the value with `[REDACTED]`, as before.
- **Send as is** sends the tool output unchanged. That value is then not asked about or redacted again until redactd stops.
- **No answer in 20 seconds** redacts. So does having the menu bar app closed: without it there is nobody to ask.
- **Only output the agent has just produced is asked about.** Anything found in older output, such as the whole conversation after the guard restarts, is redacted without a question. A question holds only the request it is about; other requests and sessions carry on.
- A value you already redacted is redacted again without a second question. Secrets in screenshots are always painted over.

The question does not take the keyboard, so a key you press while typing somewhere else cannot send a secret. To skip
the question and always redact, start with `redactd run --no-ask claude` or `redactd start --no-ask`.

## Personal data

Besides secrets, the guard replaces personal data it can recognise by rule: card numbers, US and Canadian government
ID numbers, international bank account numbers, email addresses and phone numbers. Each value becomes a placeholder
such as `[EMAIL_1]`. The same value gets the same placeholder for as long as the guard runs, so the agent can still
count, join and tell rows apart:

```
1,Ada Pell,ada.pell@northwind-mail.io,(415) 867-5309,4539 1488 0343 6467,536-90-4399
1,Ada Pell,[EMAIL_1],[PHONE_1],[CARD_1],[ID_1]
```

| Kind | Default | What that means |
| --- | --- | --- |
| `card`, `id`, `iban` | `always` | replaced without asking |
| `email`, `phone` | `ask` | asks first, once for everything found in one tool output; no answer means replace |

An agent needs the odd email address to do its work (a commit author, a contact in a config file). Answer Send as is
and that value is not asked about again; set a kind to `off` to stop being asked about it at all. Once a value has been
replaced, it is replaced wherever it shows up next.

<img src="docs/pii-ask.png" width="420" alt="redactd asking, in a floating window under the menu bar, whether to send 5 email addresses and 5 phone numbers from a customer export, with each value listed (made-up values)"> <img src="docs/pii-menu-bar.png" width="380" alt="The menu bar panel listing each replaced value with its kind and placeholder (made-up values)">

```bash
redactd pii                  # show the settings
redactd pii email always     # a kind: card, id, iban, email, phone; a mode: always, ask, off
redactd pii allow me@work.io # never replace this value
redactd pii off              # leave all personal data alone
```

The same choices are in the menu bar app under **What to redact**: for secrets and for each kind of personal data,
pick Redact all, Ask, or Allow all. `redactd pii secret always|ask|off`
does the same for secrets from a terminal. A change applies to new tool output; output the guard has already checked
keeps its earlier result.

<img src="docs/controls.png" width="380" alt="The menu bar panel with one row per kind and the choices Redact all, Ask and Allow all">

Card, ID and bank account numbers must pass their check digits, so an order number that merely looks like a card is
left alone. Published test values are skipped: `example.com` addresses, test card numbers, 555 phone numbers. Your own
git email address is never replaced. A running guard picks up a changed setting on its next request.

Names, street addresses and dates of birth are **not** found. A model for them was tried in 0.5.0 and taken out again: on
real project output it found fewer than half the names and most single words it marked were not names. Personal data
support is work in progress; the only model in redactd is the secrets tagger (v4).

### The agent can still use the values

When the model's reply uses a placeholder, in a tool call or in its answer, redactd puts the real value back on your
Mac before the reply reaches the agent. The tool runs on the real data, and the provider only ever saw the placeholder:

```
the model writes      Write(out.txt, "[EMAIL_3]")
the agent runs        Write(out.txt, "cy.okoro@northwind-mail.io")
sent back as history  Write(out.txt, "[EMAIL_3]")
```

The agent resends its own earlier messages on every turn, so redactd swaps the value for its placeholder again on the
way out. Tool output with replaced values ends with a short note telling the model that it may use the placeholders;
without it the model treats them as missing data. Turn this off with `redactd pii restore off`.

What comes back from a tool can still reveal something about a value: `grep -c northwind out.txt` printing `1` tells
the model the address contains "northwind". The model's reasoning is never changed, because providers sign it.

## See what was hidden

```bash
redactd ui
```

This puts a shield in the menu bar. It shows a notification each time something is redacted, and a count beside the
shield until you look. Click it for the list: the command or file that held the secret, the line it was on, and where: the file's full path, or the folder the
command ran in when the agent's request says. Click a row,
then **Reveal**, to see the value itself; it hides again after 30 seconds. `redactd events` prints the same list in the
terminal.

<img src="docs/menu-bar.png" width="380" alt="The redactd menu bar panel: two redactions with their file path and line, one revealed, and one value the user chose to send (made-up test values)"> <img src="docs/menu-bar-dark.png" width="380" alt="The same panel in dark mode, with nothing revealed">

An entry tagged **SENT** is one you chose to send as it is.

Screenshots show up in the same list. Here an agent took a screenshot of a settings page with two API keys on it
(a made-up page and made-up keys). The guard read the text in the image, painted over both keys before the image was
sent, and listed them with the tool that took the screenshot and the page it was of:

<img src="docs/screenshot-before.png" width="420" alt="The screenshot the agent took: a settings page showing two API keys"> <img src="docs/screenshot-after.png" width="420" alt="The screenshot that was sent: both keys painted over in black">

<img src="docs/menu-bar-screenshot.png" width="380" alt="The menu bar panel listing the two lines painted over in the screenshot, one revealed">

Reveal shows the line of text that was painted over. Screenshots are never asked about; a secret in one is always painted over.

Redactions are kept in the guard's memory only, the newest 200, and are gone when it stops. Nothing is written to disk.
The app reads them over a socket that only your user account can open, and gets a value only when you press Reveal.
The app is built on your Mac by `redactd setup` and needs macOS 13 or newer. If no notification appears, allow
"redactd" under System Settings → Notifications.

## What it does to your traffic

- **It listens on your machine only** (`127.0.0.1:8377`).
- **It decrypts only traffic to `api.anthropic.com`, `api.openai.com` and `chatgpt.com`,** and only for programs started with `redactd run`. Traffic to every other host passes through still encrypted.
- **It changes only tool results:** the output of commands, file reads and browser tools, and screenshots inside them. Your prompts and the agent's own messages are not touched.
- **Its certificate is not added to your keychain.** It is given to the agent's process through environment variables, so no other program trusts it.
- **It stores no content.** `stats.json` and the log hold counts and timings. Files live in `~/Library/Application Support/redactd`.
- **It fails closed.** If the model cannot check a tool output, the output is withheld. If the guard cannot check a request at all, the request is refused. If the background process is stopped, agents started behind it cannot reach their provider.

## Known limits

- **It can hide harmless text,** such as an unusual commit hash or a long random-looking identifier. In everyday output from ten open-source projects it changed 2.7% of tool outputs.
- **Redaction blocks tasks that need the secret itself,** such as copying a credential from one file to another.
- **Answers about what not to commit get less specific.** One blind model grader found guarded answers no worse overall (worse in 102 of 287 pairs, better in 107), but clearly worse in 12 of 36 pairs for a "what should not be committed" question, where the secret is the finding. A second grader has not finished.
- **Personal data is work in progress and has no evaluation to point to.** The rules have unit tests and miss many phone number formats, some card brands and government IDs other than US and Canadian ones. Names, street addresses and dates of birth are not found at all.
- **Putting values back was checked live with Claude Code only.** The Codex path has unit tests, not a live run.
- **It only looks at tool output.** Secrets you type into a prompt are not touched.
- **Screenshots: text only.** QR codes and barcodes are not read. The screenshot test used one test site with little other text, so how often it paints over harmless text on real pages is not measured.
- **It was tested with planted secrets,** not against someone deliberately encoding a secret to get past it.
- **The packaged tool is new.** The evaluations ran the same guard code through a separate proxy and service. The single-process version here has unit tests and a manual end-to-end check with Claude Code, not a full evaluation.
- **Linux support is new.** Its screenshot reader was tested on generated pages, not with a browser agent. See [On Linux](#on-linux-experimental).

## Development

```bash
python3.13 -m venv .venv && .venv/bin/pip install -e .
```

```bash
.venv/bin/python -m unittest discover -s tests
```

| Path | What it is |
| --- | --- |
| `src/redactd/cli.py` | The commands |
| `src/redactd/system.py` | What this operating system can do: file location, GPU, screenshot reader, menu bar app, global mode |
| `src/redactd/daemon.py` | The background process: a local proxy (mitmproxy) with the guard inside it |
| `src/redactd/guard/` | Guard v4: the model runner, format rules, hash filter and hex rule |
| `src/redactd/proxy/redact.py` | Finds tool results in Anthropic and OpenAI requests and rewrites them |
| `src/redactd/ui/RedactdBar.swift`, `src/redactd/ui/tray.py` | The menu bar app (macOS) and the tray app (Linux); both read the guard's socket (`events.py`) |
| `src/redactd/proxy/imageguard.py`, `imgguard.swift`, `imgguard_linux.py` | The screenshot reader and painter: Apple's Vision framework on macOS, RapidOCR on Linux |

`REDACTD_HOME` and `REDACTD_PORT` change where files are kept and which port is used.

## License

[Apache License 2.0](LICENSE). The model is fine-tuned from ModernBERT-base, which uses the same license; see [NOTICE](NOTICE).
