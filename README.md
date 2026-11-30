# Cutaway

**Narrated videos of web pages, written as a script.** Describe what to say and what to do on the page in one small
file, or have a language model draft it from the page. Cutaway records it frame by frame, has it narrated in a
natural voice, listens back to check every word was said, and hands you a finished MP4 with captions. When your
page changes, run it again.

Think of it as [vhs](https://github.com/charmbracelet/vhs) for web apps, with a voice.

[![Cutaway's starter film](docs/demo.gif)](docs/demo.mp4)

*This video is exactly what `cutaway new demo` and `cutaway make demo` produce. [Watch it with sound](docs/demo.mp4).*

```toml
title = "Streak"
url = "page.html"                 # or http://localhost:3000, or any website

[[scene]]
say = "Adding a habit takes a second. Type it, press Enter, and it's on the list."
do = [{ type = "Stretch for five minutes", into = "#habit" }, { press = "Enter" }]

[[scene]]
say = "When you've done it, tick it off, and your streak grows by a day."
do = [{ zoom = "#today" }, { click = "#list li:first-child button" }, { zoom = "out" }]
```

## Why

Demo videos go stale. A button moves, a screen is redesigned, a feature is renamed, and re-recording means a clean
desktop, a steady hand, a quiet room and an afternoon in an editor. So most projects keep a video that no longer
matches the product, or have none.

With Cutaway the video is a text file in your repository, next to the code it shows:

- **Re-rendered, not re-recorded.** Change a line or a selector and run `cutaway make`. Only changed lines are
  narrated again.
- **Frame-perfect.** The page's clock stands still and moves one frame at a time, so nothing stutters or drops,
  however slow the machine. It runs headless: on a laptop, a server or in CI, without touching your screen.
- **Narration that sets the pace.** Each scene lasts as long as its line, and its actions happen while it's
  spoken. There is no timeline to drag.
- **Checked by ear.** Voice models sometimes swallow a word ("streak" came out as "street" while this README's
  video was made). Cutaway transcribes every line back, retakes the lines that lost a word, and records only
  once the narration matches the script.
- **Your AI assistant can write it.** Ask Claude Code, Codex or Cursor for a video: Cutaway shows it the page,
  and rehearses its film on the page until every action works, before anything is rendered. Or let
  `cutaway draft` do it all with an API key.
- **Local and free by default.** Natural voices run on your own machine; cloud voices are there if you use them.

## Install

Python 3.11 to 3.14; 3.13 or 3.14 to have every voice. Python 3.15 is too new for now: onnxruntime, which the
local voices and the listening check need, isn't released for it yet. If `python3 --version` says 3.15, use
`python3.14` (or `python3.13`) in the line that makes the virtual environment. Everything at once:

```sh
git clone https://github.com/adriandrotar/cutaway && cd cutaway
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium                  # the browser it films with (or it uses Chrome or Edge)
```

That brings both local voices, the listening check and `cutaway draft`. To update: `git pull` and the same `pip`
line. Chatterbox brings PyTorch (a few GB); on Python 3.11 and 3.12 it's left out, as its NumPy clashes with
Kokoro's there.

Or just the parts you want, without cloning:

```sh
pip install "cutaway[kokoro,check] @ git+https://github.com/adriandrotar/cutaway"
```

| Extra | Adds |
|---|---|
| `chatterbox` | The most natural local voice ([Chatterbox](https://github.com/resemble-ai/chatterbox), MIT). Large (PyTorch); quickest with a GPU or Apple Silicon |
| `kokoro` | A clear, very fast local voice ([Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), Apache 2.0) for any CPU |
| `check` | The listening check ([faster-whisper](https://github.com/SYSTRAN/faster-whisper), MIT) |
| `draft` | `cutaway draft` with Claude ([Anthropic's SDK](https://github.com/anthropics/anthropic-sdk-python)); OpenAI-compatible APIs need nothing extra |

ffmpeg comes bundled; set `CUTAWAY_FFMPEG` to use your own. `cutaway voices` shows what's installed.

## Use

```sh
cutaway new demo                   # a working film to start from: demo/film.toml and the page it films
cutaway guide                      # how to write a film: for you, or your AI assistant
cutaway look http://localhost:3000 # a page's elements and selectors, and a screenshot, to write a film from
cutaway rehearse demo              # run it silently at draft size: proof every action works, and stills
cutaway draft demo --url http://localhost:3000 --about "signing up and making a first project"
cutaway preview demo               # play it live in a browser window, with sound, to get the timing right
cutaway make demo                  # the video: demo/demo.mp4 and demo/demo.srt
cutaway make demo --draft          # half size, 15 fps: quick to check
cutaway make demo --gif --poster   # also a looping GIF for a README, and a still
cutaway narrate demo --redo intro  # a fresh take of one line
cutaway check demo                 # listen to the narration for dropped words, without recording
cutaway voices                     # which voice engines are installed
```

## With your AI assistant

The easiest way to write a film is to ask the coding assistant you already use (Claude Code, Codex, Cursor and
the like) on the subscription you already have:

> Make a narrated demo video of my app at http://localhost:3000 with Cutaway. Run `cutaway guide` first.

`cutaway guide` tells it how: `cutaway look` shows it the page (every usable element with a selector that finds
exactly it, how far down it is, and a screenshot), it writes `film.toml`, and `cutaway rehearse` runs the film
silently and says exactly what fails, until it passes, with a sheet of stills to check it by. Then
`cutaway make`. For Claude Code, copy [skills/cutaway](skills/cutaway) into `~/.claude/skills/` and just ask for
a video.

## Drafting a film with an API key

```sh
cutaway draft promo --url http://localhost:3000 --about "how to plan a trip"
```

Cutaway opens the page and gives a language model a screenshot and a map of it: its text, and each element a film
could use, with a selector checked to find exactly that element and how far down the page it is. The model answers
in a fixed shape whose selectors can only be the page's own, and Cutaway writes `promo/film.toml` from it, so the
file is always well-formed. Cutaway then rehearses the film, silently and at draft size, exactly as `cutaway make`
would run it. An action that fails on the page goes back to the model with the reason, up to twice. You get a film
that runs and `promo/.cutaway/promo/rehearsal/promo-draft.mp4` to judge it by; then reword the lines and render it
for real. The url can be an address or a page in the film's folder.

Drafting is new and works best with a strong model. Small local models (tried: a 7B vision model) write a valid
film but often can't plan it: they click something off screen and can't work out the scroll it needs. Cutaway
then stops rather than hand you a film that fails, and leaves its last try in `film.toml` to fix by hand.

| Writer | How |
|---|---|
| Claude (the default with `cutaway[draft]`) | `ANTHROPIC_API_KEY` in the environment, or an `ant auth login` profile. `--model` to choose (default `claude-opus-5-5`) |
| OpenAI | `--provider openai --model …` with `OPENAI_API_KEY`; the model must accept images |
| A local model (Ollama, LM Studio) | `--provider openai --base-url http://localhost:11434/v1 --model …` with a vision model; nothing leaves your machine. Ollama's default context is too short for a page: start it with `OLLAMA_CONTEXT_LENGTH=16384 ollama serve` |

The model is told never to buy, delete, send, sign in or out, or leave the site, but the rehearsal does click
what it wrote. Point it at a local or test copy of anything with real data behind it.

## film.toml

```toml
name = "demo"                  # the output's file name (default: the folder's name)
title = "Streak"               # title card; leave it out for none
subtitle = "A tiny habit tracker"
url = "page.html"              # a page in this folder, or an address
size = "1280x720"              # the window the page is laid out in; smaller shows it larger. Vertical: "720x1280"
device = "iPhone 15"           # instead of size: a Playwright device (its screen, pixel density and touch)
quality = "1080p"              # the video: 1920x1080 at the default size, or "4k" for 3840x2160, drawn sharp
fps = 30                       # 24, 25, 30, 50 or 60
music = "ambient"              # a quiet synthesised pad, "none", or your own audio file (looped, ducked)
captions = true                # burned-in captions; an .srt is always written as well
gap = 0.6                      # seconds of quiet after each line
settle = 1.0                   # seconds the page runs before filming starts
before = [{ click = "button[data-reject-cookies]" }]  # done off camera first: a cookie banner refused, a pop-up closed

[voice]
engine = "auto"                # chatterbox, kokoro, openai, elevenlabs, command, files or silent; auto = best installed
voice = "british-man"          # british-man, british-woman, american-man, american-woman, or see Voices
speed = 1.0

[style]                        # the cards and captions
background = "#14201d"
text = "#f4f1ea"
accent = "#5fc4ad"
font = "system-ui"             # any font the page can use
logo = "logo.svg"              # optional, above the title

[app]                          # optional: start your app first, and stop it afterwards
command = "npm run dev"        # runs in this folder; Cutaway waits until url answers
timeout = 60

[[scene]]
id = "intro"                   # optional; used by --redo and in error messages
say = "What the narrator says while this scene plays."
caption = "Shorter text for the caption"   # optional; false for none
do = [{ highlight = "#hero" }, { click = "#start" }]

[end]                          # optional end card
text = "example.com"
say = "A closing line."
```

### Actions

A scene's actions run one after another from the start of the scene, while its line is spoken. The scene lasts as
long as its line or its actions, whichever is longer.

| Action | Does | Options |
|---|---|---|
| `{ click = "#start" }` | Moves the cursor there and clicks (a real click) | |
| `{ hover = ".card" }` | Moves the cursor there | |
| `{ type = "hello", into = "#search" }` | Clicks the field and types at a human rhythm (without `into`: types into whatever has focus) | `speed`, characters a second |
| `{ press = "Enter" }` | Presses a key: `"ArrowDown"`, `"ControlOrMeta+A"` (Ctrl, or Cmd on a Mac), … | |
| `{ scroll = "#pricing" }` | Scrolls it into view, in the page or whichever box it scrolls in; also `"top"`, `"bottom"` or a pixel offset | `align = "top"` (default: centred) |
| `{ zoom = "#chart" }` | Moves the camera in to frame it; `{ zoom = "out" }` goes back | `scale`, for an exact zoom |
| `{ highlight = "#plan" }` | Dims everything else until the scene ends | `{ highlight = "off" }` |
| `{ wait = 1.5 }` | Waits | |
| `{ goto = "/settings" }` | Opens another page (relative to the current one, or a full address) | |
| `{ js = "app.reset()" }` | Runs a script in the page | |

Every action also takes `for`, the seconds it should last at least (a long scroll reads better slower: the rehearsal
says when one is a blur), and `at`, to start it that many seconds after the line starts being spoken and land it on a
word (later, if the actions before it are still running).

`before` holds actions done off camera once the page has loaded: click, type, press, hover, scroll, wait and goto.
It's for what a viewer shouldn't see: refusing a cookie banner (and closing the confirmation some sites show after),
closing a newsletter pop-up, or opening the tab the film starts on. An element that's missing or off screen stops the render with the scene, the
time and the action, rather than filming the wrong thing.

### Voices

| Engine | `voice` | Notes |
|---|---|---|
| `chatterbox` | A ready-made voice, or a path to a 5–15 s clip of a voice to copy | Natural. Settings: `exaggeration` (0.35, calm), `cfg_weight` (0.5), `device`. Its audio carries Resemble AI's inaudible watermark |
| `kokoro` | A ready-made voice, or a [Kokoro voice](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md) such as `af_heart` or `bm_lewis` | Fast on any CPU. The model (~350 MB) downloads on first use and is checksum-verified |
| `openai` | `alloy`, `onyx`, `nova`, … | Needs `OPENAI_API_KEY`. Settings: `model`, `instructions` ("Calm and warm") |
| `elevenlabs` | A voice id from your library | Needs `ELEVENLABS_API_KEY`. Setting: `model` |
| `command` | Passed on as `{voice}` | `command = ["my-tts", "--out", "{out}", "{text}"]` and `extension = "wav"`. On a Mac: `["say", "-o", "{out}", "{text}"]` with `extension = "aiff"` |
| `files` | | Your own recordings, `voice/<scene id>.wav` (or mp3, m4a, …), and `voice/end.wav` for the end card's line; `folder` to look elsewhere |
| `silent` | | No narration, timed at a calm reading pace: for drafting |

API keys are read from the environment only, never from film.toml, so they can't end up in a repository. A film
is code, like a Makefile: `[app]`, `js` and `command` run what they say, and `base_url` decides where a key is sent,
so render films you trust. The
ready-made voices are Kokoro voices reading a fixed passage, which Chatterbox copies the style of
(`tools/make_voices.py` remakes them), so no real person's voice is involved.

The check uses Whisper `small.en`; set `check_model` in `[voice]` for another
[model](https://huggingface.co/Systran). With voices whose takes vary (Chatterbox and the cloud voices), a line
missing words is retaken up to twice; with the others, it's reported so you can reword it.

## Recipes

**A real app.** [examples/tessera](examples/tessera/film.toml) films a live canvas app that polls its server,
starting and stopping the app itself.

**Rebuild the video in CI on every release**, so it always shows the current product:

```yaml
- uses: actions/cache@v4          # the voice model, and lines narrated before
  with:
    path: |
      ~/.cache/cutaway
      docs/film/.cutaway
    key: cutaway-${{ hashFiles('docs/film/film.toml') }}
    restore-keys: cutaway-
- run: pip install "cutaway[kokoro] @ git+https://github.com/adriandrotar/cutaway" && python -m playwright install --with-deps chromium
- run: cutaway make docs/film --out dist
- uses: actions/upload-artifact@v4
  with: { name: demo-video, path: dist/ }
```

**A phone video.** `device = "iPhone 15"` (or `"Pixel 7"`) films the mobile layout at the phone's pixel density,
with touch.

**Your own voice.** Record each line as `voice/<scene id>.m4a` and set `engine = "files"`. Keep the check on: it
catches a fluffed word in your reading too.

## How it works

- **A clock that waits.** Before the page's own scripts run, Cutaway replaces its timers,
  `requestAnimationFrame`, `Date` and `performance.now()` with a clock that moves only when told, and steps CSS
  animations, transitions and videos through the Web Animations API. For each frame it moves the clock on exactly
  one frame, lets the page draw, and takes a screenshot. Slow pages don't stutter and fast machines don't race.
  `Math.random` is seeded, so a film renders the same way twice. (The idea of stepping a page's clock comes from
  [timesnap](https://github.com/tungs/timesnap); Cutaway adds the CSS and video side, the camera and the voice.)
- **An overlay nothing can collide with.** The cursor, clicks, spotlight, captions and cards are drawn in a closed
  shadow root over the page, from a state worked out for each frame; the page's CSS can't reach them.
- **A camera.** Zooming draws the page again at the higher magnification instead of enlarging pixels, so text
  stays sharp.
- **A director.** Each scene's timing comes from its narration. Actions are real browser input at the planned
  moments; the cursor travels on a curve and the real mouse follows it, so hover effects show.
- **A listener.** Each line is transcribed with Whisper and compared word by word, allowing for numbers written
  either way and small spelling differences in names.

## Limits

- Frames inside the page (embeds from other sites) and Web Workers keep real time, as do `event.timeStamp` and
  `requestIdleCallback`.
- The page's own sound isn't recorded; the narration and music are.
- Pages behind a login need a way in: a local dev server, a test account your `[app]` sets up, or `type` actions.
- Sites that block automated browsers may refuse to load.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). In short:

```sh
python -m venv .venv && .venv/bin/pip install -e ".[dev]" && .venv/bin/python -m playwright install chromium
.venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/pytest -q
```

## Licence

MIT. Cutaway uses [Playwright](https://playwright.dev) (Apache 2.0) and the ffmpeg build from
[imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg). The voice and check engines are installed separately,
under their own licences (linked above).
