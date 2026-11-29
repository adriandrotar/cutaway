"""`cutaway draft`: a first film.toml for a page, written by a language model that has looked at the page, and
proven to run before you see it.

The model gets a screenshot of the page and a map of it: its text, and every element a film can act on, with a
selector that finds exactly that element and how far down the page it sits. Its film is then checked the way
`cutaway make` would use it: parsed, and rehearsed in full (silently, at draft size). Whatever goes wrong, a
mistake in the file or an action that fails on the page, goes back to the model to fix, a couple of times. What
you get is a film that runs, and a silent rehearsal video of it, to edit from."""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from playwright.sync_api import Error, sync_playwright

from cutaway.browser import BrowserError, asset, film_url, launch, screen_for
from cutaway.director import ActionError
from cutaway.film import Film, FilmError, parse
from cutaway.make import Options, make
from cutaway.media import MediaError

REPAIRS = 2  # times a film that doesn't run goes back to the model
SHOT_SCREENS = 4  # screenshots cover at most this many screens of the page from the top
ANTHROPIC_MODEL = "claude-opus-5-5"


class DraftError(RuntimeError):
    """The draft couldn't be written: no model to write it, or no film that runs."""


@dataclass(frozen=True)
class Look:
    """What the model is shown: the page's map (see assets/snapshot.js) and screenshots from the top."""
    page: dict[str, object]
    shots: tuple[bytes, ...]


# The model's side: a system prompt, the screenshots, and the conversation so far (user first, alternating);
# returns its reply.
Writer = Callable[[str, tuple[bytes, ...], list[str]], str]


SYSTEM = """You write films for Cutaway, a tool that turns a web page into a narrated video. A film is a TOML file: \
what a narrator says, scene by scene, and what happens on the page while they say it. Cutaway records it in a \
real browser, frame by frame, and times each scene by its spoken line.

Write a film that shows what this page is for and how to use it, as a short product video someone would want \
to watch: a clear story, from what it is to what it does, ending on what makes it worth using. Speak to the \
viewer plainly and warmly, like a person showing a friend, never like an advert. Describe only what the page \
really shows; never invent features, numbers or claims.

The format:

title = "Name"                 # optional title card; use the product's name
subtitle = "A few words"       # optional, under the title
url = "..."                    # exactly the url you are given
[voice]
voice = "british-man"          # or british-woman, american-man, american-woman
[[scene]]
id = "intro"                   # lowercase letters, digits, dashes; unique
say = "What the narrator says while this scene plays."
do = [{ highlight = "#hero" }, { click = "#start" }]
[end]                          # optional end card
text = "example.com"
say = "A short closing line."

Actions (in `do`, run one after another while the line is spoken):
{ click = "SEL" }                     move the cursor there and click (a real click), ~1 s
{ hover = "SEL" }                     move the cursor there, ~0.8 s
{ type = "text", into = "SEL" }       click a field and type, ~1 s + 14 characters a second
{ press = "Enter" }                   a key: "Enter", "Tab", "ArrowDown", "Escape"…
{ scroll = "SEL" }                    scroll it into view (centred), ~1.2 s; align = "top" puts it at the top; \
also "top" or "bottom"
{ zoom = "SEL" }                      the camera moves in to frame it; { zoom = "out" } goes back
{ highlight = "SEL" }                 dim everything else until the scene ends; { highlight = "off" }
{ wait = 1.5 }                        seconds
Any action may take at = 2.0 (seconds after the line starts) to land it on a word.

Rules that make a film work:
- Use only selectors from the element list, copied exactly. Never make one up.
- An element must be on screen when it is clicked, hovered, typed into, zoomed or highlighted. Each element's \
`screen` says how far down the page it sits (0 = the top screen, 1.5 = halfway down the second). Scroll to \
anything below screen 0.8 first, and remember where earlier scenes left the page.
- 4 to 7 scenes. Each `say` is one or two short sentences, 10 to 25 words: about 2.5 words a second, so the \
actions in a scene should fit in that time. Zoom on small things worth seeing up close, and zoom out again \
within the same scene.
- Write lines to be spoken: no symbols, URLs, markdown or emoji; spell out abbreviations a voice would stumble on.
- Never do anything with real effects: no buying, deleting, sending, signing in or out, submitting forms that \
reach a real service, or links that leave the site. Typing example text into a search or a form field is fine \
if nothing gets submitted somewhere real.
- Reply with the complete film.toml in one ```toml block, and nothing else."""


def look(film: Film) -> Look:
    """Opens the page headless and returns what the model is shown."""
    with film_url(film) as url, sync_playwright() as playwright:
        screen = screen_for(film, playwright)
        browser = launch(playwright, headless=True, args=["--hide-scrollbars", "--force-color-profile=srgb"])
        try:
            context = browser.new_context(**{**screen.context, "device_scale_factor": 1})  # type: ignore[arg-type]
            page = context.new_page()
            try:
                page.goto(url, wait_until="load", timeout=60000)
            except Error as error:
                raise BrowserError(f"couldn't open {url}: {str(error).splitlines()[0]}") from None
            page.wait_for_timeout(film.settle * 1000)
            found = page.evaluate(asset("snapshot.js"))
            height = min(float(found["screens"]), SHOT_SCREENS) * screen.height
            shot = page.screenshot(type="jpeg", quality=70, full_page=True,
                                   clip={"x": 0, "y": 0, "width": screen.width, "height": height})
        finally:
            browser.close()
    return Look(dict(found), (shot,))


def brief(film: Film, seen: Look, about: str) -> str:
    """The first message: the job, and the page's map."""
    page = {key: value for key, value in seen.page.items() if key != "url"}
    want = f"What to show: {about}\n\n" if about else ""
    return (f"{want}The url to put in film.toml: {json.dumps(film.url)}\n"
            f"The page is filmed in a {film.width}x{film.height} window. The screenshot shows it from the top "
            f"(up to {SHOT_SCREENS} screens).\n\nThe page:\n{json.dumps(page, ensure_ascii=False, indent=1)}")


def toml_of(reply: str) -> str:
    """The film.toml in the model's reply."""
    fenced = re.findall(r"```(?:toml)?\s*\n(.*?)```", reply, re.S)
    return (max(fenced, key=len) if fenced else reply).strip() + "\n"


def draft(folder: Path, url: str, about: str, writer: Writer, force: bool) -> tuple[Path, Path | None]:
    """Writes folder/film.toml and rehearses it. Returns the film.toml and the rehearsal video (None if the film
    still fails after the repairs; the last error is raised then, with the film left in place to fix by hand)."""
    folder = folder.resolve()
    toml_path = folder / "film.toml"
    if toml_path.exists() and not force:
        raise DraftError(f"{toml_path} already exists; use --force to replace it")
    folder.mkdir(parents=True, exist_ok=True)
    base = parse({"url": url, "scene": [{"say": "A placeholder."}]}, folder)
    print(f"Looking at {url}…")
    seen = look(base)
    turns = [brief(base, seen, about)]
    error: Exception | None = None
    for attempt in range(REPAIRS + 1):
        print("Writing the film…" if attempt == 0 else f"Fixing it ({error})…")
        reply = writer(SYSTEM, seen.shots, turns)
        turns.append(reply)
        text = toml_of(reply)
        try:
            raw = tomllib.loads(text)
            if raw.get("url") != url:
                raise FilmError(f'url must be exactly "{url}"')
            film = parse(raw, folder)
            toml_path.write_text(text, encoding="utf-8")
            print("Rehearsing it (silently, at draft size)…")
            return toml_path, rehearse(film)
        except (tomllib.TOMLDecodeError, FilmError, ActionError, BrowserError, MediaError) as failure:
            error = failure
            turns.append(f"That film doesn't work yet: {failure}\nReply with the whole corrected film.toml.")
    if not toml_path.exists():
        toml_path.write_text(toml_of(turns[-2]), encoding="utf-8")
    raise DraftError(f"the draft still fails after {REPAIRS} fixes: {error}. It's in {toml_path} to fix by hand.")


def rehearse(film: Film) -> Path:
    """Records the film silently at draft size: proof every action works, and a video to judge it by."""
    silent = replace(film, voice=replace(film.voice, engine="silent"))
    return make(silent, Options(draft=True, gif=False, poster=False, check=False, out=film.work / "rehearsal"))


# Writers


def pick(provider: str, model: str, base_url: str) -> Writer:
    """The writer for --provider (auto: Anthropic if its SDK is installed, else an OpenAI-compatible API)."""
    if provider == "auto":
        provider = "anthropic" if installed("anthropic") else "openai"
    if provider == "anthropic":
        if not installed("anthropic"):
            raise DraftError("drafting with Claude needs its SDK: pip install 'cutaway[draft]'")
        return anthropic_writer(model or ANTHROPIC_MODEL)
    if provider == "openai":
        base = (base_url or os.environ.get("OPENAI_BASE_URL", "") or "https://api.openai.com/v1").rstrip("/")
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if base == "https://api.openai.com/v1" and not key:
            raise DraftError("set OPENAI_API_KEY, or pip install 'cutaway[draft]' and draft with Claude, or point "
                             "--base-url at a local server (Ollama: http://localhost:11434/v1)")
        if not model:
            raise DraftError("say which model writes the film: --model (one that can see images)")
        if base != "https://api.openai.com/v1":
            print(f"  note: the page's text and screenshot go to {base}", file=sys.stderr)
        return openai_writer(base, key, model)
    raise DraftError(f"unknown provider {provider!r}: anthropic, openai or auto")


def installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def anthropic_writer(model: str) -> Writer:
    import anthropic
    from anthropic.types.beta import BetaContentBlockParam, BetaMessageParam

    client = anthropic.Anthropic()  # its key or login comes from the environment, as the SDK finds it

    def write(system: str, shots: tuple[bytes, ...], turns: list[str]) -> str:
        first: list[BetaContentBlockParam] = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.standard_b64encode(shot).decode()}} for shot in shots]
        first.append({"type": "text", "text": turns[0]})
        messages: list[BetaMessageParam] = [{"role": "user", "content": first}]
        for i, turn in enumerate(turns[1:]):
            if i % 2 == 0:
                messages.append({"role": "assistant", "content": turn})
            else:
                messages.append({"role": "user", "content": turn})
        try:
            reply = client.beta.messages.create(
                model=model, max_tokens=16000, system=system, messages=messages, output_config={"effort": "medium"},
                betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        except anthropic.AuthenticationError:
            raise DraftError("Claude: no valid key. Set ANTHROPIC_API_KEY (or sign in with `ant auth login`)") from None
        except anthropic.NotFoundError:
            raise DraftError(f"Claude: no model called {model!r}") from None
        except anthropic.RateLimitError:
            raise DraftError("Claude: rate limited; try again in a minute") from None
        except anthropic.APIStatusError as error:
            raise DraftError(f"Claude refused the request ({error.status_code}): {error.message}") from None
        except anthropic.APIConnectionError:
            raise DraftError("Claude couldn't be reached; check the connection") from None
        except anthropic.AnthropicError as error:  # e.g. no credentials found at all
            raise DraftError(f"Claude: {error}") from None
        if reply.stop_reason == "refusal":
            raise DraftError("Claude declined to write a film for this page")
        return "".join(block.text for block in reply.content if block.type == "text")

    return write


def openai_writer(base: str, key: str, model: str) -> Writer:
    """Any OpenAI-compatible chat API: OpenAI itself, or a local server such as Ollama or LM Studio."""
    from cutaway.voices import VoiceError, post

    def write(system: str, shots: tuple[bytes, ...], turns: list[str]) -> str:
        images = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(s).decode()}}
                  for s in shots]
        messages: list[dict[str, object]] = [{"role": "system", "content": system}]
        messages += [{"role": "user" if i % 2 == 0 else "assistant",
                      "content": [{"type": "text", "text": turn}, *images] if i == 0 else turn}
                     for i, turn in enumerate(turns)]
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            body = post(f"{base}/chat/completions", headers, {"model": model, "messages": messages}, "the model")
            return str(json.loads(body)["choices"][0]["message"]["content"])
        except VoiceError as error:
            raise DraftError(str(error)) from None
        except (KeyError, IndexError, ValueError):
            raise DraftError(f"{base} answered with something that isn't a chat reply") from None

    return write
