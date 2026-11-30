"""`cutaway draft`: a first film.toml for a page, written by a language model that has looked at the page, and
proven to run before you see it.

The model gets a screenshot of the page and a map of it: its text, and every element a film can act on, with a
selector that finds exactly that element and how far down the page it sits. It answers in a fixed JSON shape whose
selectors can only be ones from the map (the API enforces the shape where it can; Cutaway checks it either way),
and Cutaway writes the film.toml from that, so the file is always well-formed. The film is then rehearsed in full,
silently at draft size, exactly as `cutaway make` would run it. Anything that fails goes back to the model with
the reason, a couple of times. What you get is a film that runs, and a silent video of it, to edit from."""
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
from typing import Any

from playwright.sync_api import Error, sync_playwright

from cutaway import voices
from cutaway.browser import BrowserError, asset, film_url, launch, screen_for
from cutaway.director import ActionError
from cutaway.film import Film, FilmError, Voice, parse
from cutaway.make import DRAFT_FPS, Options, make, narration, timing
from cutaway.media import MediaError, stills
from cutaway.voices import DEFAULT_PRESET, PRESETS

REPAIRS = 2  # times a film that doesn't run goes back to the model
SHOT_SCREENS = 4  # screenshots cover at most this many screens of the page from the top
ANTHROPIC_MODEL = "claude-opus-5-5"
ANIMATION_WAIT = 6  # seconds `look` waits for a page's entrance animations to finish
CHECK = """selector => {
  let all;
  try { all = [...document.querySelectorAll(selector)]; } catch { return "not a valid CSS selector"; }
  const seen = all.filter(el => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; });
  if (!seen.length) return all.length ? "matches only hidden elements" : "matches nothing";
  const el = seen[0], r = el.getBoundingClientRect();
  const text = (el.innerText || el.value || "").replace(/\\s+/g, " ").trim().slice(0, 60);
  const at = Math.round(((r.top + scrollY) / innerHeight) * 10) / 10;
  const what = `${el.tagName.toLowerCase()}${text ? ` "${text}"` : ""} @ ${at}`;
  return seen.length === 1 ? `ok: ${what}` : `matches ${seen.length} visible elements (the first is used): ${what}`;
}"""
SETTLED = """() => document.getAnimations().every(a => a.playState !== "running" ||
  !Number.isFinite(a.effect?.getComputedTiming().endTime))"""  # endless loops (spinners, ambience) don't count
DOES = ("click", "hover", "type", "press", "scroll", "zoom", "highlight", "wait")
NEEDS_ELEMENT = {"click", "hover", "type", "scroll", "zoom", "highlight"}
WORDS = {"zoom": ("out",), "highlight": ("off",), "scroll": ("top", "bottom")}  # targets that aren't elements
NONE = "none"


class DraftError(RuntimeError):
    """The draft couldn't be written: no model to write it, or no film that runs."""


class Unusable(ValueError):
    """The model's answer can't become a film; the message is sent back to it."""


@dataclass(frozen=True)
class Look:
    """What the model is shown: the page's map (see assets/snapshot.js) and screenshots from the top."""
    page: dict[str, Any]
    shots: tuple[bytes, ...]
    checked: dict[str, str]  # selector → what it matches, for `look --check`

    @property
    def selectors(self) -> list[str]:
        return [str(element["selector"]) for element in self.page["elements"]]


# The model's side: a system prompt, the screenshots, the conversation so far (user first, alternating) and the
# JSON schema its answer must follow; returns its answer, as JSON text.
Writer = Callable[[str, tuple[bytes, ...], list[str], dict[str, Any]], str]


SYSTEM = """You write films for Cutaway, a tool that turns a web page into a narrated video: what a narrator \
says, scene by scene, and what happens on the page while they say it. Cutaway records it in a real browser and \
times each scene by its spoken line.

Write a film that shows what this page is for and how to use it, as a short video someone would want to watch: \
a clear story, from what it is to what it does, ending on what makes it worth using. Speak to the viewer \
plainly and warmly, like a person showing a friend, never like an advert. Describe only what the page really \
shows; never invent features, numbers or claims.

Answer in the JSON shape you are given:
- title, subtitle: for the title card (the product's name, and a few words); empty for none.
- voice: the narrator.
- scenes: 4 to 7. Each has an id (a word or two, lowercase, dashes), what the narrator says, and its actions, \
which run one after another while the line is spoken.
- end_text, end_say: the end card's text (often the site's address) and a short closing line; empty for none.

Each action has `do`, and uses the other fields it needs (set the rest to "none", "" or 0):
- click / hover: selector. About 1 second.
- type: text to type, and selector: the field to type into. About 1 second, plus 14 characters a second.
- press: text is the key, such as "Enter", "Tab" or "Escape".
- scroll: selector to bring into view, or "top" / "bottom"; align_top puts it at the top of the screen. 1.2 s.
- zoom: selector to move the camera in on, or "out" to go back. Zoom out again in the same scene.
- highlight: selector to light up while the rest dims, until the scene ends; "off" ends it sooner.
- wait: seconds.
- at: seconds after the line starts at which to begin this action, to land it on a word; 0 to just follow on.

Rules that make a film work:
- An element must be on screen when it is clicked, hovered, typed into, zoomed or highlighted. Each element's \
`screen` in the page's map says how far down it sits (0 = the top screen, 1.5 = halfway down the second). \
Scroll to anything below screen 0.8 first, and remember where earlier scenes left the page.
- Each line is one or two short sentences, 10 to 25 words: about 2.5 words a second, and the actions should fit \
in that time.
- Write lines to be spoken: no symbols, URLs, quotation marks, markdown or emoji.
- Never do anything with real effects: no buying, deleting, sending, signing in or out, submitting forms to a \
real service, or links that leave the site. Typing example text into a field is fine if nothing is submitted."""


def schema(selectors: list[str]) -> dict[str, Any]:
    """The answer's shape. Its selectors can only be the page's own, or the few words some actions take."""
    targets = [*dict.fromkeys(selectors), "out", "off", "top", "bottom", NONE]
    action = {"type": "object", "additionalProperties": False,
              "required": ["do", "selector", "text", "seconds", "at", "align_top"],
              "properties": {"do": {"type": "string", "enum": list(DOES)},
                             "selector": {"type": "string", "enum": targets},
                             "text": {"type": "string"}, "seconds": {"type": "number"}, "at": {"type": "number"},
                             "align_top": {"type": "boolean"}}}
    scene = {"type": "object", "additionalProperties": False, "required": ["id", "say", "actions"],
             "properties": {"id": {"type": "string"}, "say": {"type": "string"},
                            "actions": {"type": "array", "items": action}}}
    return {"type": "object", "additionalProperties": False,
            "required": ["title", "subtitle", "voice", "scenes", "end_text", "end_say"],
            "properties": {"title": {"type": "string"}, "subtitle": {"type": "string"},
                           "voice": {"type": "string", "enum": list(PRESETS)},
                           "scenes": {"type": "array", "items": scene},
                           "end_text": {"type": "string"}, "end_say": {"type": "string"}}}


def look(film: Film, checks: list[str]) -> Look:
    """Opens the page headless and returns what the model is shown, and what each of `checks` matches."""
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
            try:  # entrance animations first, so what fades in is seen (and listed) as it ends up
                page.wait_for_function(SETTLED, timeout=ANIMATION_WAIT * 1000)
            except Error:
                print(f"  note: the page was still animating after {ANIMATION_WAIT} s; looked at it anyway",
                      file=sys.stderr)
            found = page.evaluate(asset("snapshot.js"))
            checked = {selector: str(page.evaluate(CHECK, selector)) for selector in checks}
            height = min(float(found["screens"]), SHOT_SCREENS) * screen.height
            shot = page.screenshot(type="jpeg", quality=70, full_page=True,
                                   clip={"x": 0, "y": 0, "width": screen.width, "height": height})
        finally:
            browser.close()
    return Look(dict(found), (shot,), checked)


def brief(film: Film, seen: Look, about: str) -> str:
    """The first message: the job, and the page's map."""
    page = {key: value for key, value in seen.page.items() if key != "url"}
    want = f"What to show: {about}\n\n" if about else ""
    return (f"{want}The page is filmed in a {film.width}x{film.height} window. The screenshot shows it from the top "
            f"(up to {SHOT_SCREENS} screens).\n\nThe page's map:\n"
            f"{json.dumps(page, ensure_ascii=False, separators=(',', ':'))}")


def film_toml(answer: dict[str, Any], url: str, selectors: list[str]) -> str:
    """The film.toml for the model's answer. Raises Unusable, saying what's wrong, for anything that isn't a film."""
    lines = [f"# Drafted by `cutaway draft` from {url}. Change anything: the words above all.", ""]
    for key in ("title", "subtitle"):
        if str(answer.get(key, "")).strip():
            lines.append(f"{key} = {text(answer[key])}")
    lines += [f"url = {text(url)}", "", "[voice]",
              f"voice = {text(answer.get('voice') if answer.get('voice') in PRESETS else DEFAULT_PRESET)}"]
    scenes = answer.get("scenes") or []
    if not scenes:
        raise Unusable("there are no scenes")
    used: set[str] = set()
    for number, scene in enumerate(scenes, 1):
        say = " ".join(str(scene.get("say", "")).split())
        if not say:
            raise Unusable(f"scene {number} has nothing to say")
        base = re.sub(r"[^a-z0-9]+", "-", str(scene.get("id", "")).lower()).strip("-")[:30] or f"scene-{number:02d}"
        scene_id, extra = base, number
        while scene_id in used or scene_id == "end":  # "x-3" may already be taken: keep counting until it's free
            scene_id, extra = f"{base}-{extra}", extra + 1
        used.add(scene_id)
        actions = [action_toml(action, selectors, f"scene {number} ({scene_id}), action {i}")
                   for i, action in enumerate(scene.get("actions") or [], 1)]
        lines += ["", "[[scene]]", f"id = {text(scene_id)}", f"say = {text(say)}", f"do = [{', '.join(actions)}]"]
    end_text, end_say = str(answer.get("end_text", "")).strip(), str(answer.get("end_say", "")).strip()
    if end_text or end_say:
        lines += ["", "[end]"] + ([f"text = {text(end_text)}"] if end_text else []) + (
            [f"say = {text(end_say)}"] if end_say else [])
    return "\n".join(lines) + "\n"


def action_toml(action: dict[str, Any], selectors: list[str], where: str) -> str:
    verb = str(action.get("do", ""))
    target = str(action.get("selector", NONE))
    words = " ".join(str(action.get("text", "")).split())
    if verb not in DOES:
        raise Unusable(f"{where}: do must be one of {', '.join(DOES)}, not {verb!r}")
    if verb in NEEDS_ELEMENT and target not in selectors and target not in WORDS.get(verb, ()):
        allowed = " or ".join(f'"{w}"' for w in WORDS.get(verb, ()))
        raise Unusable(f"{where}: {verb} needs a selector from the page's map" +
                       (f" (or {allowed})" if allowed else "") + f", not {target!r}")
    if verb == "type":
        if not words:
            raise Unusable(f"{where}: type needs the text to type")
        parts = [f"type = {text(words)}", f"into = {text(target)}"]
    elif verb == "press":
        if not words:
            raise Unusable(f'{where}: press needs the key in text, such as "Enter"')
        parts = [f"press = {text(words)}"]
    elif verb == "wait":
        seconds = float(action.get("seconds") or 0)
        if seconds <= 0:
            raise Unusable(f"{where}: wait needs seconds")
        parts = [f"wait = {round(seconds, 2)}"]
    else:
        parts = [f"{verb} = {text(target)}"]
        if verb == "scroll" and action.get("align_top") and target in selectors:
            parts.append('align = "top"')
    at = float(action.get("at") or 0)
    if at > 0:
        parts.append(f"at = {round(at, 2)}")
    return "{ " + ", ".join(parts) + " }"


def text(value: object) -> str:
    """A TOML string (JSON's escapes are TOML's)."""
    return json.dumps(str(value), ensure_ascii=False)


def answer_of(reply: str) -> dict[str, Any]:
    fenced = re.findall(r"```(?:json)?\s*\n(.*?)```", reply, re.S)
    try:
        answer = json.loads(fenced[0] if fenced else reply)
    except ValueError as error:
        raise Unusable(f"the answer isn't valid JSON ({error})") from None
    if not isinstance(answer, dict):
        raise Unusable("the answer must be one JSON object")
    return answer


def draft(folder: Path, url: str, about: str, writer: Writer, force: bool) -> tuple[Path, Path]:
    """Writes folder/film.toml and rehearses it; returns the film.toml and the rehearsal video. If the film still
    fails after the repairs, raises DraftError, leaving the last film (if any) in place to fix by hand."""
    folder = folder.resolve()
    toml_path = folder / "film.toml"
    if toml_path.exists() and not force:
        raise DraftError(f"{toml_path} already exists; use --force to replace it")
    folder.mkdir(parents=True, exist_ok=True)
    base = parse({"url": url, "scene": [{"say": "A placeholder."}]}, folder)
    print(f"Looking at {url}…")
    seen = look(base, [])
    shape = schema(seen.selectors)
    turns = [brief(base, seen, about)]
    error: Exception | None = None
    for attempt in range(REPAIRS + 1):
        print("Writing the film…" if attempt == 0 else f"Fixing it ({error})…")
        reply = writer(SYSTEM, seen.shots, turns, shape)
        turns.append(reply)
        try:
            toml = film_toml(answer_of(reply), url, seen.selectors)
            toml_path.write_text(toml, encoding="utf-8")
            film = parse(tomllib.loads(toml), folder)
            print("Rehearsing it (silently, at draft size)…")
            return toml_path, rehearse(film, replace(film.voice, engine="silent"))
        except (Unusable, FilmError, ActionError, BrowserError, MediaError) as failure:
            error = failure
            turns.append(f"That film doesn't work yet: {failure}\nAnswer again with the whole film, fixed.")
    raise DraftError(f"the draft still fails after {REPAIRS} fixes: {error}" +
                     (f". The last try is in {toml_path} to fix by hand." if toml_path.exists() else ""))


def rehearse(film: Film, voice: Voice) -> Path:
    """Records the film at draft size with `voice` (silent for speed, or the real one for the real timing): proof
    every action works, and a video to judge it by, with a sheet of stills beside it (sheet.jpg: each scene's
    start, middle and end, one scene a row) to judge it by without playing it."""
    voiced = replace(film, voice=voice)
    video = make(voiced, Options(draft=True, gif=False, poster=False, check=False, out=film.work / "rehearsal"))
    _, clips = narration(voiced, set())  # already made: this only finds them
    the_plan = timing(voiced, clips)
    moments = [t for s in the_plan.scenes
               for t in (s.start + min(0.6, s.length / 4), s.start + s.length / 2, s.end - min(0.4, s.length / 4))]
    stills(video, moments, DRAFT_FPS, 3, video.parent / "sheet.jpg")
    print(f"  {video.parent / 'sheet.jpg'}  (each scene's start, middle and end; one scene a row)")
    return video


def rehearsal_voice(film: Film) -> Voice:
    """The voice to rehearse with: the real one if it runs here for free (so the timing is the final video's,
    and the narration is already done for `make`), else silence at a reading pace."""
    voice = voices.resolve(film.voice)
    if voice.engine in ("openai", "elevenlabs"):
        print(f"  (rehearsing without {voice.engine}, so it costs nothing: the real voice's timing will differ)")
        return replace(voice, engine="silent")
    return voice


def report(film: Film, seen: Look, out: Path) -> str:
    """What `cutaway look` prints, for a person or an assistant writing the film: the page's map in brief, with
    the screenshot and the full map saved in `out`."""
    out.mkdir(parents=True, exist_ok=True)
    shot = out / "screenshot.jpg"
    shot.write_bytes(seen.shots[0])
    (out / "page.json").write_text(json.dumps(seen.page, ensure_ascii=False, indent=1), encoding="utf-8")
    page = seen.page
    lines = [f"{page['title'] or '(untitled)'}" + (f": {page['description']}" if page.get("description") else ""),
             f"Filmed in a {film.width}x{film.height} window; the page is {page['screens']} screens tall.",
             f"Screenshot (from the top, up to {SHOT_SCREENS} screens): {shot}",
             f"Full map: {out / 'page.json'}", "",
             "Elements (selector, what it is, how far down in screens; scroll to anything below 0.8 first):"]
    for element in page["elements"]:
        what = element["tag"] + (f" [{element['type']}]" if element.get("type") else "")
        label = f' "{element["text"]}"' if element["text"] else ""
        lines.append(f"  {element['selector']}  {what}{label}  @ {element['screen']}")
    if seen.checked:
        lines += ["", "Checked:"] + [f"  {selector}  {result}" for selector, result in seen.checked.items()]
    lines += ["", "Text on the page:", str(page["text"])[:3000]]
    return "\n".join(lines)


# Writers


def pick(provider: str, model: str, base_url: str) -> Writer:
    """The writer for --provider (auto: Anthropic if its SDK is installed, else an OpenAI-compatible API)."""
    if provider == "auto":
        provider = "anthropic" if installed("anthropic") else "openai"
    if provider == "anthropic":
        if not installed("anthropic"):
            raise DraftError("drafting with Claude needs its SDK: pip install anthropic")
        return anthropic_writer(model or ANTHROPIC_MODEL)
    if provider == "openai":
        base = (base_url or os.environ.get("OPENAI_BASE_URL", "") or "https://api.openai.com/v1").rstrip("/")
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if base == "https://api.openai.com/v1" and not key:
            raise DraftError("set OPENAI_API_KEY, or pip install anthropic and draft with Claude, or point "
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

    def write(system: str, shots: tuple[bytes, ...], turns: list[str], shape: dict[str, Any]) -> str:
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
                model=model, max_tokens=16000, system=system, messages=messages,
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": shape}},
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

    def write(system: str, shots: tuple[bytes, ...], turns: list[str], shape: dict[str, Any]) -> str:
        images = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(s).decode()}}
                  for s in shots]
        messages: list[dict[str, object]] = [{"role": "system", "content": system}]
        messages += [{"role": "user" if i % 2 == 0 else "assistant",
                      "content": [{"type": "text", "text": turn}, *images] if i == 0 else turn}
                     for i, turn in enumerate(turns)]
        body: dict[str, object] = {"model": model, "messages": messages,
                "response_format": {"type": "json_schema", "json_schema": {"name": "film", "strict": True,
                                                                            "schema": shape}}}
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            reply = post(f"{base}/chat/completions", headers, body, "the model")
            return str(json.loads(reply)["choices"][0]["message"]["content"])
        except VoiceError as error:
            raise DraftError(str(error)) from None
        except (KeyError, IndexError, ValueError):
            raise DraftError(f"{base} answered with something that isn't a chat reply") from None

    return write
