"""Turns the plan into what the page shows at any moment: the cursor, clicks, typing, scrolling, the camera, the
spotlight, captions and cards. Things on the page (where a button is, how far a list scrolls) are looked up when
their action starts, through a Page, so the same director drives both the recording and the live preview."""
from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass, field
from typing import Protocol

from cutaway.film import Film
from cutaway.timeline import CARD_FADE, TYPE_SPEED, Plan, Timed, ease, fade

MOVE = 0.6  # seconds the cursor takes to reach a target
PRESS_AT = 0.68  # the click lands this long into a click action
RIPPLE = 0.45
CURSOR_LINGER = 1.6  # the cursor stays this long after its last action, then fades
SPOT_FADE = 0.4


class ActionError(RuntimeError):
    """An action could not be done on the page (its element is missing or off screen)."""


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def centre(self) -> tuple[float, float]:
        return self.x + self.w / 2, self.y + self.h / 2


@dataclass(frozen=True)
class ScrollPlan:
    container: int  # the page's id for the element that scrolls (0: the window)
    start: float
    end: float


class Page(Protocol):
    def rect(self, selector: str) -> Rect | None: ...
    def scroll_plan(self, target: str | float, align: str) -> ScrollPlan | None: ...
    def click(self, x: float, y: float) -> None: ...
    def move(self, x: float, y: float) -> None: ...
    def type(self, text: str) -> None: ...
    def press(self, key: str) -> None: ...
    def goto(self, url: str) -> None: ...
    def run(self, script: str) -> None: ...


@dataclass(frozen=True)
class Event:
    at: float
    order: int
    kind: str  # resolve, click, move, type, press, goto, js
    action: int  # index into Director.actions
    text: str = ""


@dataclass
class Resolved:
    cursor_from: tuple[float, float] | None = None
    cursor_to: tuple[float, float] | None = None
    camera_from: Rect | None = None
    camera_to: Rect | None = None
    scroll: ScrollPlan | None = None


@dataclass
class State:
    cursor: tuple[float, float]
    camera: Rect
    clicks: list[tuple[float, float, float]] = field(default_factory=list)  # (time, x, y)
    resolved: dict[int, Resolved] = field(default_factory=dict)


class Director:
    def __init__(self, film: Film, plan: Plan, width: int, height: int) -> None:
        self.film = film
        self.plan = plan
        self.width = width
        self.height = height
        self.actions: list[tuple[Timed, str, float]] = []  # (timed action, scene id, scene end)
        for scene in plan.scenes:
            for timed in scene.actions:
                self.actions.append((timed, scene.scene.id, scene.end))
        # At the same moment, an earlier action finishes first: a script that opens a menu runs before the next
        # action looks for an item in it.
        self.events = sorted(events_for(self.actions), key=lambda e: (e.at, e.action, e.order))
        self.pointer = pointer_spans(self.actions)
        self.spots = spot_spans(self.actions)
        self.next_event = 0
        self.state = State(cursor=(width * 0.62, height * 0.7), camera=Rect(0, 0, width, height))

    def advance(self, t: float, page: Page) -> None:
        """Does everything due by film time `t`, in order."""
        while self.next_event < len(self.events) and self.events[self.next_event].at <= t:
            event = self.events[self.next_event]
            self.next_event += 1
            self.fire(event, page)

    def fire(self, event: Event, page: Page) -> None:
        timed, scene_id, _ = self.actions[event.action]
        action = timed.action
        where = f"{scene_id} at {event.at:.1f}s: {action.describe()}"
        resolved = self.state.resolved.setdefault(event.action, Resolved())
        try:
            if event.kind == "resolve":
                self.resolve(event, resolved, page, where)
            else:
                self.act(event, resolved, page)
        except ActionError:
            raise
        except Exception as error:  # the browser's own complaint (an unknown key, a script error), with context
            detail = str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
            raise ActionError(f"{where}: {detail}") from error

    def act(self, event: Event, resolved: Resolved, page: Page) -> None:
        action = self.actions[event.action][0].action
        target = resolved.cursor_to
        if event.kind == "click" and target:
            page.click(*target)
            self.state.clicks.append((event.at, *target))
        elif event.kind == "move" and target:
            page.move(*target)
        elif event.kind == "type":
            page.type(event.text)
        elif event.kind == "press":
            page.press(str(action.target))
        elif event.kind == "goto":
            page.goto(str(action.target))
        elif event.kind == "js":
            page.run(str(action.target))

    def resolve(self, event: Event, resolved: Resolved, page: Page, where: str) -> None:
        timed, _, _ = self.actions[event.action]
        action = timed.action
        verb = action.verb
        if verb in ("click", "hover") or (verb == "type" and "into" in action.options):
            selector = str(action.options["into"]) if verb == "type" else str(action.target)
            rect = self.on_screen(page, selector, where)
            if self.film.captions and rect.centre[1] > self.height * (1 - CAPTION_BAND):
                self.under_captions(page, selector, rect, where)
            resolved.cursor_from = self.state.cursor
            resolved.cursor_to = rect.centre
            self.state.cursor = rect.centre
        elif verb == "zoom":
            resolved.camera_from = self.state.camera
            if action.target == "out":
                resolved.camera_to = Rect(0, 0, self.width, self.height)
            else:
                rect = self.on_screen(page, str(action.target), where)
                scale = action.options.get("scale")
                resolved.camera_to = (frame_rect(rect, self.width, self.height) if scale is None
                                      else centre_rect(rect, float(scale), self.width, self.height))
                closer = self.width / resolved.camera_to.w
                if closer < MEANINGFUL_ZOOM:
                    print(f"! {where}: zoom on {action.target!r} barely moves in ({closer:.2f}×): it already fills "
                          "most of the screen. Zoom on something smaller, or highlight it instead.", file=sys.stderr)
            self.state.camera = resolved.camera_to
        elif verb == "highlight" and action.target != "off":
            lit = page.rect(str(action.target))
            if lit is None:  # a typo would otherwise just film no spotlight
                raise ActionError(f"{where}: no visible element matches {action.target!r}")
            band = self.height * (1 - CAPTION_BAND)  # where the captions start
            limit = band if self.film.captions else self.height
            if lit.h <= band and lit.y + lit.h > limit + self.height * 0.02:
                advice = ("scroll so all of it shows (it fits)" if self.can_raise(page, str(action.target), lit, limit)
                          else self.page_ends())
                print(f"! {where}: {action.target!r} is cut off at the bottom of the frame" +
                      (" or runs under the captions" if self.film.captions else "") + f"; {advice}", file=sys.stderr)
        elif verb == "scroll":
            plan = page.scroll_plan(action.target, str(action.options.get("align", "center")))
            if plan is None:
                raise ActionError(f"{where}: no element matches {action.target!r}")
            resolved.scroll = plan
            screens = abs(plan.end - plan.start) / self.height
            if timed.duration and screens / timed.duration > FASTEST_SCROLL:
                slower = max(2.0, round(screens / FASTEST_SCROLL * 2) / 2)
                target = json.dumps(action.target) if isinstance(action.target, str) else action.target
                print(f"! {where}: scrolling {screens:.0f} screens in {timed.duration:.1f} s is a blur; give it "
                      f"longer, e.g. {{ scroll = {target}, for = {slower:g} }}", file=sys.stderr)

    def under_captions(self, page: Page, selector: str, rect: Rect, where: str) -> None:
        band = self.height * (1 - CAPTION_BAND)
        advice = ("scroll so it sits higher, or set captions = false"
                  if self.can_raise(page, selector, Rect(rect.x, rect.centre[1], 0, 0), band) else self.page_ends())
        print(f"! {where}: {selector!r} reaches into the bottom of the frame, where captions are shown; {advice}",
              file=sys.stderr)

    @staticmethod
    def can_raise(page: Page, selector: str, rect: Rect, limit: float) -> bool:
        """Whether the page can still scroll far enough to bring the bottom of `rect` up to `limit`."""
        plan = page.scroll_plan(selector, "top")
        return plan is not None and plan.end - plan.start >= rect.y + rect.h - limit

    def page_ends(self) -> str:
        return ("the page ends there, so no scroll lifts it higher: point at a smaller part of it" +
                (", or set captions = false" if self.film.captions else ""))

    def on_screen(self, page: Page, selector: str, where: str) -> Rect:
        rect = page.rect(selector)
        if rect is None:
            raise ActionError(f"{where}: no visible element matches {selector!r}")
        cx, cy = rect.centre
        if not (0 <= cx <= self.width and 0 <= cy <= self.height):
            raise ActionError(f"{where}: {selector!r} is off screen; scroll to it first, e.g. "
                              f'{{ scroll = "{selector}" }}')
        camera = self.state.camera
        if not (camera.x <= cx <= camera.x + camera.w and camera.y <= cy <= camera.y + camera.h):
            raise ActionError(f"{where}: {selector!r} is outside the zoomed-in camera, so it wouldn't be seen; "
                              'zoom out first ({ zoom = "out" }) or zoom on something that includes it')
        return rect

    def frame(self, t: float) -> dict[str, object]:
        """What the overlay shows at film time `t`, and where each running scroll should be."""
        state = self.state
        scrolls = []
        camera = Rect(0, 0, self.width, self.height)
        cursor = state.cursor
        press = 0.0
        for index, (timed, _, _) in enumerate(self.actions):
            resolved = state.resolved.get(index)
            if timed.start > t or resolved is None:
                continue
            p = (t - timed.start) / timed.duration if timed.duration else 1.0
            if resolved.scroll and p <= 1.05:
                s = resolved.scroll
                scrolls.append({"id": s.container, "y": round(s.start + (s.end - s.start) * ease(p), 2)})
            if resolved.camera_to and resolved.camera_from:
                camera = blend(resolved.camera_from, resolved.camera_to, ease(p))
            if resolved.cursor_to and resolved.cursor_from:
                move_p = (t - timed.start) / MOVE
                cursor = arc(resolved.cursor_from, resolved.cursor_to, ease(move_p))
                if timed.action.verb in ("click", "type"):
                    press = max(press, bump(t - timed.start - PRESS_AT + 0.08, 0.22))
        last_click = next(((at, x, y) for at, x, y in reversed(state.clicks) if t - at < RIPPLE), None)
        cursor_opacity = max((fade(t, start, end, 0.3, 0.4) for start, end in self.pointer), default=0.0)
        spotlight = None
        best = 0.0
        for selector, start, end, rise in self.spots:  # while one hands over to the next, the stronger shows
            opacity = fade(t, start, end, rise, SPOT_FADE)
            if opacity > best:
                spotlight, best = {"selector": selector, "o": opacity}, opacity
        return {
            "scroll": scrolls,
            "camera": [round(v, 2) for v in (camera.x, camera.y, camera.w, camera.h)],
            "cursor": {"x": round(cursor[0], 1), "y": round(cursor[1], 1), "o": cursor_opacity,
                       "press": round(press, 3)},
            "ripple": None if not last_click else {"x": last_click[1], "y": last_click[2],
                                                   "p": round((t - last_click[0]) / RIPPLE, 3)},
            "spot": spotlight,
            "card": self.card(t),
            "caption": self.caption(t),
        }

    def card(self, t: float) -> dict[str, object]:
        film, plan = self.film, self.plan
        if film.title and t < plan.title_hold + CARD_FADE:
            return {"o": round(1 - ease((t - plan.title_hold) / CARD_FADE), 4) if t > plan.title_hold else 1.0,
                    "title": film.title, "line": film.subtitle}
        if (film.end_text or film.end_say) and t >= plan.end_start:
            return {"o": round(ease((t - plan.end_start) / CARD_FADE), 4), "title": film.title or "",
                    "line": film.end_text}
        return {"o": 0.0}

    def caption(self, t: float) -> dict[str, object]:
        if not self.film.captions:
            return {"o": 0.0}
        cues = self.plan.cues
        for i, cue in enumerate(cues):
            # Pieces of one line follow each other with a straight cut; only a line's first piece fades in and
            # its last fades out, so the caption never blinks between pieces.
            joined_before = i > 0 and cue.start - cues[i - 1].end < 0.05
            joined_after = i + 1 < len(cues) and cues[i + 1].start - cue.end < 0.05
            start = cue.start if joined_before else cue.start - 0.15
            end = cue.end if joined_after else cue.end + 0.25
            opacity = fade(t, start, end, 0.0 if joined_before else 0.2, 0.0 if joined_after else 0.2)
            if opacity > 0 and (t < end or not joined_after):
                return {"o": opacity, "text": cue.text}
        return {"o": 0.0}


def events_for(actions: list[tuple[Timed, str, float]]) -> list[Event]:
    events = []
    for index, (timed, _, _) in enumerate(actions):
        verb, start = timed.action.verb, timed.start
        events.append(Event(start, 0, "resolve", index))
        if verb == "click":
            events.append(Event(start + PRESS_AT, 1, "click", index))
        elif verb == "hover":
            events.append(Event(start + MOVE, 1, "move", index))
        elif verb == "type":
            first = start
            if "into" in timed.action.options:
                events.append(Event(start + PRESS_AT, 1, "click", index))
                first = start + 0.9
            speed = float(timed.action.options.get("speed", TYPE_SPEED))
            for i, (offset, char) in enumerate(keystrokes(str(timed.action.target), speed)):
                events.append(Event(first + offset, 2 + i, "type", index, char))
        elif verb in ("press", "goto", "js"):
            events.append(Event(start + (0.1 if verb == "press" else 0.0), 1, verb, index))
    return events


def keystrokes(text: str, speed: float) -> list[tuple[float, str]]:
    """When each character is typed: a person's uneven rhythm (a little slower after spaces and punctuation), the
    same every render, finishing in the time the plan gives the text."""
    weights = []
    for i, char in enumerate(text):
        jitter = 0.7 + 0.6 * ((i * 7919 + ord(char) * 104729) % 1000) / 1000  # 0.7-1.3, deterministic
        weights.append(jitter * (1.6 if i and text[i - 1] in " ,.;:!?" else 1.0))
    unit = len(text) / speed / sum(weights) if weights else 0.0
    times, t = [], 0.0
    for weight, char in zip(weights, text, strict=True):
        times.append((round(t, 4), char))
        t += weight * unit
    return times


def pointer_spans(actions: list[tuple[Timed, str, float]]) -> list[tuple[float, float]]:
    """When the cursor is shown: from each pointer action until it has lingered, overlapping spans merged."""
    spans: list[tuple[float, float]] = []
    for timed, _, _ in actions:
        action = timed.action
        if action.verb in ("click", "hover") or (action.verb == "type" and "into" in action.options):
            start, end = timed.start, timed.start + timed.duration + CURSOR_LINGER
            if spans and start <= spans[-1][1] + 0.5:
                spans[-1] = (spans[-1][0], max(end, spans[-1][1]))
            else:
                spans.append((start, end))
    return spans


def spot_spans(actions: list[tuple[Timed, str, float]]) -> list[tuple[str, float, float, float]]:
    """Each spotlight: (selector, start, end, fade-in seconds). It lasts until the next highlight (or "off") in its
    scene, or the scene's end."""
    spots = []
    for i, (timed, scene_id, scene_end) in enumerate(actions):
        if timed.action.verb != "highlight" or timed.action.target == "off":
            continue
        later = [t.start for t, sid, _ in actions[i + 1:] if sid == scene_id and t.action.verb == "highlight"]
        end = min(later, default=scene_end) + SPOT_FADE
        spots.append((str(timed.action.target), timed.start, end, timed.duration))
    return spots


AUTO_ZOOM_LIMIT = 2.5
FASTEST_SCROLL = 3.0  # screens a second a viewer can still follow
CAPTION_BAND = 0.13  # the bottom of the frame a caption (of up to two lines) covers
MEANINGFUL_ZOOM = 1.15  # closer than this, a zoom shows nothing new


def frame_rect(target: Rect, width: int, height: int) -> Rect:
    """The camera window that shows all of `target` with room around it (at most 2.5 times closer)."""
    scale = min(AUTO_ZOOM_LIMIT, width / (target.w * 1.35), height / (target.h * 1.35))
    return centre_rect(target, scale, width, height)


def centre_rect(target: Rect, scale: float, width: int, height: int) -> Rect:
    """The camera window `scale` times closer, centred on `target` as far as the page's edges allow, in the
    screen's shape."""
    scale = max(1.0, scale)
    w, h = width / scale, height / scale
    cx, cy = target.centre
    x = min(max(0.0, cx - w / 2), width - w)
    y = min(max(0.0, cy - h / 2), height - h)
    return Rect(x, y, w, h)


def blend(a: Rect, b: Rect, p: float) -> Rect:
    return Rect(a.x + (b.x - a.x) * p, a.y + (b.y - a.y) * p, a.w + (b.w - a.w) * p, a.h + (b.h - a.h) * p)


def arc(a: tuple[float, float], b: tuple[float, float], p: float) -> tuple[float, float]:
    """A hand's path: a gentle curve rather than a ruler-straight line."""
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    dx, dy = b[0] - a[0], b[1] - a[1]
    cx, cy = mx - dy * 0.12, my + dx * 0.12
    q = 1 - p
    return q * q * a[0] + 2 * q * p * cx + p * p * b[0], q * q * a[1] + 2 * q * p * cy + p * p * b[1]


def bump(t: float, length: float) -> float:
    """0 → 1 → 0 over `length` seconds (a button press)."""
    if t < 0 or t > length:
        return 0.0
    return math.sin(math.pi * t / length)
