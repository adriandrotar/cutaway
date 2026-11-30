"""A film: one film.toml file, read and checked into plain data. Every mistake is reported with where it is and what
would be valid, because a typo found after a ten-minute render is the most expensive kind."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

FILE_NAME = "film.toml"
SIZE = re.compile(r"^(\d{3,4})x(\d{3,4})$")
COLOUR = re.compile(r"^#[0-9a-fA-F]{6}$")
SCENE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
QUALITIES = {"1080p": 1080, "4k": 2160}  # the video's short side, in pixels
ENGINES = ("auto", "chatterbox", "kokoro", "openai", "elevenlabs", "command", "files", "silent")

# What each action may carry besides its own verb. `for` overrides the default duration; `at` starts it at a set
# moment (seconds after its scene's line starts being spoken) instead of straight after the previous action.
COMMON = {"for", "at"}
VERBS: dict[str, set[str]] = {
    "wait": set(),
    "scroll": {"align"},
    "click": set(),
    "hover": set(),
    "type": {"into", "speed"},
    "press": set(),
    "zoom": {"scale"},
    "highlight": set(),
    "goto": set(),
    "js": set(),
}


class FilmError(ValueError):
    """film.toml is missing, malformed, or asks for something that can't be done."""


@dataclass(frozen=True)
class Action:
    verb: str
    target: str | float  # a selector, text, key, URL, script, seconds or pixels, depending on the verb
    options: dict[str, str | float] = field(default_factory=dict)

    def describe(self) -> str:
        return f"{self.verb} {self.target!r}"


@dataclass(frozen=True)
class Scene:
    id: str
    say: str
    caption: str | None  # None: no caption for this scene
    actions: tuple[Action, ...]


@dataclass(frozen=True)
class Voice:
    engine: str
    voice: str  # a preset name, a voice id, a path to a reference clip, or "" for the engine's default
    speed: float
    settings: dict[str, str | float | list[str]]


@dataclass(frozen=True)
class Style:
    background: str
    text: str
    accent: str
    font: str
    logo: Path | None  # shown above the title on the title and end cards


@dataclass(frozen=True)
class App:
    command: str
    timeout: float


@dataclass(frozen=True)
class Film:
    folder: Path
    name: str
    title: str
    subtitle: str
    url: str
    width: int
    height: int
    device: str  # a Playwright device name ("iPhone 15") or "" for a desktop window
    scale: float  # device pixels per CSS pixel
    fps: int
    music: str  # "ambient", "none" or a path to an audio file
    captions: bool
    gap: float  # silence after each line before the next scene
    title_hold: float
    settle: float  # seconds the page runs (unfilmed) after loading, before the first frame
    voice: Voice
    style: Style
    app: App | None
    before: tuple[Action, ...]  # done unfilmed once the page has loaded: a cookie banner refused, a pop-up closed
    scenes: tuple[Scene, ...]
    end_text: str
    end_say: str

    @property
    def work(self) -> Path:
        return self.folder / ".cutaway" / self.name

    def is_local_page(self) -> bool:
        return not re.match(r"^https?://", self.url)


def find(path: Path) -> Path:
    """The film.toml for a path that names the file itself or the folder holding it."""
    candidate = path / FILE_NAME if path.is_dir() else path
    if not candidate.is_file():
        raise FilmError(f"no {FILE_NAME} at {path}. Create one with: cutaway new <name>")
    return candidate


def load(path: Path) -> Film:
    toml_path = find(path)
    try:
        raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise FilmError(f"{toml_path}: {error}") from None
    return parse(raw, toml_path.parent.resolve())


def parse(raw: dict[str, object], folder: Path) -> Film:
    top = Table(raw, "film.toml")
    top.allow({"title", "subtitle", "url", "size", "device", "quality", "fps", "music", "captions", "gap",
               "title_hold", "settle", "name", "voice", "style", "app", "before", "scene", "end"})
    url = top.text("url", required=True)
    device = top.text("device", default="")
    size = top.text("size", default="1280x720")
    match = SIZE.match(size)
    if not match:
        raise FilmError(f'film.toml: size must look like "1920x1080", got {size!r}')
    if device and "size" in raw:
        raise FilmError("film.toml: give either size or device, not both (a device brings its own screen size)")
    quality = top.text("quality", default="1080p")
    if quality not in QUALITIES:
        raise FilmError(f'film.toml: quality must be one of {", ".join(QUALITIES)}, got {quality!r}')
    width, height = int(match.group(1)), int(match.group(2))
    # The page is laid out at `size` and drawn at whatever density makes the video 1080p or 4K, so a smaller size
    # shows the page larger. A device keeps its own density (doubled for 4K).
    scale = QUALITIES[quality] / 1080 if device else QUALITIES[quality] / min(width, height)
    fps = int(top.number("fps", default=30))
    if fps not in (24, 25, 30, 50, 60):
        raise FilmError(f"film.toml: fps must be 24, 25, 30, 50 or 60, got {fps}")
    music = top.text("music", default="ambient")
    if music not in ("ambient", "none") and not local_path(folder, music).is_file():
        raise FilmError(f'film.toml: music file {music} not found (or use "ambient" or "none")')
    name = top.text("name", default=slug(folder.name))
    if not SCENE_ID.match(name):
        raise FilmError(f"film.toml: name {name!r} must be lowercase letters, digits and dashes")

    before = parse_before(raw.get("before", []))

    scenes_raw = raw.get("scene", [])
    if not isinstance(scenes_raw, list) or not scenes_raw:
        raise FilmError("film.toml: add at least one [[scene]] with a say = \"...\" line")
    scenes = tuple(parse_scene(item, number) for number, item in enumerate(scenes_raw, 1))
    ids = [scene.id for scene in scenes]
    for scene_id in ids:
        if ids.count(scene_id) > 1:
            raise FilmError(f"film.toml: scene id {scene_id!r} is used twice")

    end = Table(raw.get("end", {}), "[end]")
    end.allow({"text", "say"})
    app = None
    if "app" in raw:
        app_table = Table(raw["app"], "[app]")
        app_table.allow({"command", "timeout"})
        app = App(app_table.text("command", required=True), app_table.number("timeout", default=60))
        if not re.match(r"^https?://", url):
            raise FilmError("[app]: an app is started to be filmed at its address, so url must be http(s)://…")

    return Film(
        folder=folder, name=name, title=top.text("title", default=""), subtitle=top.text("subtitle", default=""),
        url=url, width=width, height=height, device=device, scale=scale,
        fps=fps, music=music, captions=top.flag("captions", default=True), gap=top.number("gap", default=0.6),
        title_hold=top.number("title_hold", default=2.5 if "title" in raw else 0.0),
        settle=top.number("settle", default=1.0), voice=parse_voice(raw.get("voice", {})),
        style=parse_style(raw.get("style", {}), folder), app=app, before=before, scenes=scenes,
        end_text=end.text("text", default=""), end_say=end.text("say", default=""))


def local_path(folder: Path, value: str) -> Path:
    """A path from film.toml: ~ for the home folder, absolute as given, otherwise beside film.toml."""
    return folder / Path(value).expanduser()  # joining an absolute path gives the absolute path


def slug(text: str) -> str:
    """A name fit for a file: lowercase letters, digits and single dashes."""
    cleaned = "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-")
    return "-".join(part for part in cleaned.split("-") if part)[:40] or "film"


def parse_scene(raw: object, number: int) -> Scene:
    where = f"scene {number}"
    table = Table(raw, where)
    table.allow({"id", "say", "caption", "do"})
    scene_id = table.text("id", default=f"scene-{number:02d}")
    if not SCENE_ID.match(scene_id):
        raise FilmError(f"{where}: id {scene_id!r} must be lowercase letters, digits and dashes")
    if scene_id == "end":
        raise FilmError(f'{where}: "end" is kept for the [end] card\'s line; pick another id')
    say = table.text("say", required=True)
    caption_raw = table.raw.get("caption", True)
    if caption_raw is True:
        caption: str | None = say
    elif caption_raw is False:
        caption = None
    elif isinstance(caption_raw, str):
        caption = caption_raw
    else:
        raise FilmError(f"{where}: caption must be text, true or false")
    actions_raw = table.raw.get("do", [])
    if not isinstance(actions_raw, list):
        raise FilmError(f"{where}: do must be a list, e.g. do = [{{ click = \"#start\" }}]")
    actions = tuple(parse_action(item, f"{where} ({scene_id}), action {i}") for i, item in enumerate(actions_raw, 1))
    return Scene(scene_id, say, caption, actions)


OFF_CAMERA = ("click", "hover", "type", "press", "scroll", "wait", "goto")


def parse_before(raw: object) -> tuple[Action, ...]:
    """`before = [...]`: actions done off camera before the first frame, such as refusing a cookie banner."""
    if not isinstance(raw, list):
        raise FilmError('film.toml: before is a list of actions, e.g. before = [{ click = "#reject-cookies" }]')
    actions = tuple(parse_action(item, f"before, action {n}") for n, item in enumerate(raw, 1))
    for n, action in enumerate(actions, 1):
        if action.verb not in OFF_CAMERA:
            raise FilmError(f"before, action {n}: {action.verb} is for the camera; before takes "
                            f"{', '.join(OFF_CAMERA)}")
        if "at" in action.options or "for" in action.options:
            raise FilmError(f"before, action {n}: nothing before the film is timed (at and for are for scenes)")
    return actions


def parse_action(raw: object, where: str) -> Action:
    if not isinstance(raw, dict):
        raise FilmError(f"{where}: each action is a table, e.g. {{ click = \"#start\" }}")
    verbs = [key for key in raw if key in VERBS]
    if len(verbs) != 1:
        unknown = [key for key in raw if key not in VERBS and key not in COMMON and not any(key in v for v in
                                                                                             VERBS.values())]
        hint = f" (unknown: {', '.join(unknown)})" if unknown else ""
        raise FilmError(f"{where}: give exactly one of {', '.join(VERBS)}{hint}")
    verb = verbs[0]
    extra = set(raw) - {verb} - COMMON - VERBS[verb]
    if extra:
        allowed = sorted(COMMON | VERBS[verb])
        raise FilmError(f"{where}: {verb} doesn't take {', '.join(sorted(extra))} (it takes {', '.join(allowed)})")
    target = raw[verb]
    if verb in ("wait",) and (not isinstance(target, (int, float)) or isinstance(target, bool)):
        raise FilmError(f"{where}: wait takes seconds, e.g. {{ wait = 1.5 }}")
    if verb == "scroll" and (not isinstance(target, (str, int, float)) or isinstance(target, bool)):
        raise FilmError(f'{where}: scroll takes a selector, "top", "bottom" or a pixel offset')
    if verb not in ("wait", "scroll") and not (isinstance(target, str) and target.strip()):
        raise FilmError(f"{where}: {verb} needs text, e.g. {{ {verb} = \"…\" }}")
    options: dict[str, str | float] = {}
    for key in set(raw) - {verb}:
        value = raw[key]
        if key in ("for", "at", "scale", "speed"):
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
                raise FilmError(f"{where}: {key} must be a number of seconds (or a factor) ≥ 0")
            options[key] = float(value)
        elif key == "align":
            if value not in ("top", "center"):
                raise FilmError(f'{where}: align must be "top" or "center"')
            options[key] = str(value)
        else:
            if not isinstance(value, str):
                raise FilmError(f"{where}: {key} must be text")
            options[key] = value
    if verb == "zoom" and "scale" in options and not 1.0 <= float(options["scale"]) <= 4.0:
        raise FilmError(f"{where}: zoom scale must be between 1 and 4")
    if verb == "type" and "speed" in options and not 1.0 <= float(options["speed"]) <= 60.0:
        raise FilmError(f"{where}: type speed is characters a second, between 1 and 60")
    return Action(verb, float(target) if isinstance(target, (int, float)) else str(target), options)


def parse_voice(raw: object) -> Voice:
    table = Table(raw, "[voice]")
    engine = table.text("engine", default="auto")
    if engine not in ENGINES:
        raise FilmError(f"[voice]: engine must be one of {', '.join(ENGINES)}, got {engine!r}")
    settings: dict[str, str | float | list[str]] = {}
    for key, value in table.raw.items():
        if key in ("engine", "voice", "speed"):
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int, float, list)):
            raise FilmError(f"[voice]: {key} must be text, a number or a list of text")
        if isinstance(value, list) and not all(isinstance(item, str) for item in value):
            raise FilmError(f"[voice]: {key} must be a list of text")
        settings[key] = float(value) if isinstance(value, (int, float)) else value
    speed = table.number("speed", default=1.0)
    if not 0.5 <= speed <= 2.0:
        raise FilmError("[voice]: speed must be between 0.5 and 2.0")
    return Voice(engine, table.text("voice", default=""), speed, settings)


LOGO_TYPES = {".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".webp": "image/webp"}


def parse_style(raw: object, folder: Path) -> Style:
    table = Table(raw, "[style]")
    table.allow({"background", "text", "accent", "font", "logo"})
    colours = {key: table.text(key, default=default) for key, default in
               (("background", "#0d1117"), ("text", "#eef1f6"), ("accent", "#5fd3a6"))}
    for key, value in colours.items():
        if not COLOUR.match(value):
            raise FilmError(f'[style]: {key} must be a colour like "#0d1117", got {value!r}')
    logo = None
    if "logo" in table.raw:
        logo = local_path(folder, table.text("logo", required=True))
        if logo.suffix.lower() not in LOGO_TYPES or not logo.is_file():
            raise FilmError(f"[style]: logo {logo} must be an existing {', '.join(LOGO_TYPES)} file")
    return Style(colours["background"], colours["text"], colours["accent"], table.text("font", default="system-ui"),
                 logo)


class Table:
    """A TOML table with typed getters that name the table in every error."""

    def __init__(self, raw: object, where: str) -> None:
        if not isinstance(raw, dict):
            raise FilmError(f"{where} must be a table")
        self.raw: dict[str, object] = raw
        self.where = where

    def allow(self, keys: set[str]) -> None:
        unknown = sorted(set(self.raw) - keys)
        if unknown:
            raise FilmError(f"{self.where}: unknown {', '.join(unknown)} (known: {', '.join(sorted(keys))})")

    def text(self, key: str, default: str = "", required: bool = False) -> str:
        if key not in self.raw:
            if required:
                raise FilmError(f"{self.where}: {key} is missing")
            return default
        value = self.raw[key]
        if not isinstance(value, str) or (required and not value.strip()):
            raise FilmError(f"{self.where}: {key} must be text")
        return value.strip()

    def number(self, key: str, default: float) -> float:
        value = self.raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise FilmError(f"{self.where}: {key} must be a number ≥ 0")
        return float(value)

    def flag(self, key: str, default: bool) -> bool:
        value = self.raw.get(key, default)
        if not isinstance(value, bool):
            raise FilmError(f"{self.where}: {key} must be true or false")
        return value
