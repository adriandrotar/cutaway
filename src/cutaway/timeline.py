"""When everything happens: the title card, each scene (as long as its narration, or its actions if they run
longer), the captions cut into readable pieces, and the end card. Pure arithmetic, no browser."""
from __future__ import annotations

import re
from dataclasses import dataclass

from cutaway.film import Action, Film, Scene

LEAD_IN = 0.4  # narration starts this long into its scene
ACTIONS_AFTER = 0.2  # the first action starts this long into its scene
CARD_FADE = 0.8
END_KEY = "end"
TYPE_SPEED = 14.0  # characters a second
MAX_CUE = 84  # characters a caption shows at once

BASE_SECONDS = {"scroll": 1.2, "click": 1.0, "hover": 0.8, "press": 0.4, "zoom": 1.1, "highlight": 0.5,
                "goto": 0.6, "js": 0.0}
TYPE_LEAD = 0.9  # the cursor moves to the field and clicks it before the first character


@dataclass(frozen=True)
class Timed:
    action: Action
    start: float
    duration: float


@dataclass(frozen=True)
class TimedScene:
    scene: Scene
    start: float
    length: float
    voice_at: float
    voice_length: float
    actions: tuple[Timed, ...]

    @property
    def end(self) -> float:
        return self.start + self.length


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Plan:
    title_hold: float
    scenes: tuple[TimedScene, ...]
    end_start: float  # the end card fades in here (equal to total when there is no end card)
    end_voice_at: float | None
    total: float
    cues: tuple[Cue, ...]


def action_seconds(action: Action) -> float:
    if action.verb == "wait":
        base = float(action.target)
    elif action.verb == "type":
        base = TYPE_LEAD + len(str(action.target)) / float(action.options.get("speed", TYPE_SPEED))
    else:
        base = BASE_SECONDS[action.verb]
    return max(base, float(action.options.get("for", 0.0)))


def time_actions(actions: tuple[Action, ...], scene_start: float) -> tuple[Timed, ...]:
    timed = []
    cursor = scene_start + ACTIONS_AFTER
    for action in actions:
        # `at` counts from when the line starts being spoken, to land an action on a word.
        start = max(cursor, scene_start + LEAD_IN + float(action.options["at"])) if "at" in action.options else cursor
        length = action_seconds(action)
        timed.append(Timed(action, round(start, 3), round(length, 3)))
        cursor = start + length
    return tuple(timed)


def plan(film: Film, lengths: dict[str, float]) -> Plan:
    """`lengths` holds each scene's narration length in seconds by scene id (and the end line's, under "end")."""
    missing = [scene.id for scene in film.scenes if scene.id not in lengths]
    if film.end_say and END_KEY not in lengths:
        missing.append(END_KEY)
    if missing:
        raise ValueError(f"no narration for: {', '.join(missing)}")
    scenes = []
    cues: list[Cue] = []
    t = film.title_hold
    for scene in film.scenes:
        voice = lengths[scene.id]
        actions = time_actions(scene.actions, t)
        acted = max((a.start + a.duration for a in actions), default=t) - t
        length = max(LEAD_IN + voice + film.gap, acted + 0.3)
        scenes.append(TimedScene(scene, round(t, 3), round(length, 3), round(t + LEAD_IN, 3), voice, actions))
        if scene.caption:
            cues += split_cues(scene.caption, t + LEAD_IN, t + LEAD_IN + voice)
        t += length
    end_start = t
    end_voice_at = None
    if film.end_text or film.end_say:
        end_voice_at = round(t + CARD_FADE, 3) if film.end_say else None
        voice = lengths.get(END_KEY, 0.0)
        t += max(CARD_FADE + voice + 1.6, 3.2)
    return Plan(film.title_hold, tuple(scenes), round(end_start, 3), end_voice_at, round(t + 0.2, 3), tuple(cues))


def split_cues(text: str, start: float, end: float) -> list[Cue]:
    """A line's caption in pieces of at most MAX_CUE characters, each shown for its share of the narration."""
    pieces = chunk(text)
    total = sum(len(piece) for piece in pieces)
    cues, t = [], start
    for piece in pieces:
        span = (end - start) * len(piece) / total
        cues.append(Cue(round(t, 3), round(t + span, 3), piece))
        t += span
    return cues


def chunk(text: str) -> list[str]:
    sentences = [s for s in re.split(r"(?<=[.!?…])\s+", " ".join(text.split())) if s]
    pieces: list[str] = []
    for sentence in sentences:
        pieces += halve(sentence)
    return pieces


def halve(text: str) -> list[str]:
    """Splits a sentence that is too long at the comma, dash or space nearest its middle."""
    if len(text) <= MAX_CUE:
        return [text]
    middle = len(text) / 2
    breaks = [m.end() for m in re.finditer(r"[,;:—–]\s+|\s+-\s+", text)] or [m.end() for m in re.finditer(r"\s+",
                                                                                                         text)]
    if not breaks:
        return [text]
    cut = min(breaks, key=lambda b: abs(b - middle))
    return halve(text[:cut].strip()) + halve(text[cut:].strip())


def ease(p: float) -> float:
    """Ease in and out (cubic), for camera, cursor and scroll moves."""
    p = min(1.0, max(0.0, p))
    return 4 * p * p * p if p < 0.5 else 1 - (-2 * p + 2) ** 3 / 2


def fade(t: float, start: float, end: float, fade_in: float, fade_out: float) -> float:
    """Opacity of something shown from `start` to `end`, fading in and out."""
    if t < start or t > end:
        return 0.0
    rise = 1.0 if fade_in <= 0 else min(1.0, (t - start) / fade_in)
    fall = 1.0 if fade_out <= 0 else min(1.0, (end - t) / fade_out)
    return round(max(0.0, min(rise, fall)), 4)


def srt(cues: tuple[Cue, ...]) -> str:
    def stamp(seconds: float) -> str:
        ms = int(round(seconds * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "\n".join(f"{i}\n{stamp(c.start)} --> {stamp(c.end)}\n{c.text}\n" for i, c in enumerate(cues, 1))
