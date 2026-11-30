"""The browser side: a Chromium page with Cutaway's clock and overlay installed, the film's page loaded in it, and
the actions (click, type, scroll…) done to it as real input. Also serves a local page and starts the film's app."""
from __future__ import annotations

import base64
import contextlib
import functools
import http.server
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, Error, Page, Playwright, Request, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from cutaway.director import Rect, ScrollPlan
from cutaway.film import LOGO_TYPES, Action, App, Film, FilmError

ELEMENT_WAIT = 4.0  # real seconds an element may take to appear (data still loading) before it counts as missing
NAVIGATION_WAIT = 30.0  # real seconds a new page may take to arrive after a click


BEFORE_TIMEOUT_MS = 10_000  # how long a `before` action waits for what it acts on


class BrowserError(RuntimeError):
    """No usable Chromium, or the film's page or app could not be reached."""


def asset(name: str) -> str:
    return resources.files("cutaway").joinpath("assets", name).read_text(encoding="utf-8")


def launch(playwright: Playwright, headless: bool, args: list[str]) -> Browser:
    """Playwright's own Chromium if it's installed, otherwise Chrome or Edge from the system."""
    errors = []
    for channel in (None, "chrome", "msedge"):
        try:
            return playwright.chromium.launch(channel=channel, headless=headless, args=args)
        except Error as error:
            errors.append(str(error).splitlines()[0])
    raise BrowserError("no Chromium found. Install one with: python -m playwright install chromium\n  "
                       + "\n  ".join(errors))


@dataclass(frozen=True)
class Screen:
    width: int  # CSS pixels
    height: int
    scale: float  # device pixels per CSS pixel
    mobile: bool
    context: dict[str, object]  # Playwright new_context() arguments


def screen_for(film: Film, playwright: Playwright) -> Screen:
    if film.device:
        if film.device not in playwright.devices:
            close = [name for name in playwright.devices if film.device.lower() in name.lower()][:6]
            hint = f" Close matches: {', '.join(close)}" if close else ""
            raise FilmError(f"unknown device {film.device!r}.{hint}")
        device = dict(playwright.devices[film.device])
        device.pop("default_browser_type", None)
        viewport = device["viewport"]
        assert isinstance(viewport, dict)
        scale = float(str(device.get("device_scale_factor", 1))) * film.scale / 1.0
        device["device_scale_factor"] = scale
        return Screen(int(viewport["width"]), int(viewport["height"]), scale, bool(device.get("is_mobile")), device)
    viewport = {"width": film.width, "height": film.height}
    return Screen(film.width, film.height, film.scale, False,
                  {"viewport": viewport, "device_scale_factor": film.scale})


class FilmPage:
    """The film's page in a browser, as the director's Page."""

    def __init__(self, page: Page, screen: Screen, recording: bool) -> None:
        self.page = page
        self.recording = recording
        self.navigated = False  # a new page has loaded and needs settling
        self.leaving = False  # a navigation has been asked for but the new page hasn't arrived yet
        self.mouse = (-1.0, -1.0)
        page.on("framenavigated", self.on_navigate)
        page.on("request", self.on_request)
        self.cdp = page.context.new_cdp_session(page) if recording else None
        if self.cdp:
            # A clipped screenshot resets the page's screen to the session's own settings when it's done; with
            # none set, the page would drop to 1x after the first frame (blurry canvases, low-res images).
            self.cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": screen.width, "height": screen.height, "deviceScaleFactor": screen.scale,
                "mobile": screen.mobile})

    def on_navigate(self, frame: object) -> None:
        if frame == self.page.main_frame:
            self.navigated = True
            self.leaving = False

    def on_request(self, request: Request) -> None:
        if request.is_navigation_request() and request.frame == self.page.main_frame:
            self.leaving = True

    def sync(self) -> None:
        """Before touching the page: if a click set off a navigation, wait for the new page and let it settle,
        however slow the server is, rather than acting on the page that's going away."""
        if self.leaving:
            try:
                self.page.wait_for_event("framenavigated", lambda frame: frame == self.page.main_frame,
                                         timeout=NAVIGATION_WAIT * 1000)
            except Error:
                pass  # no new page came (a download, a 204, a cancelled navigation): carry on with this one
            self.leaving = False
        if self.navigated:
            self.settle(0.5)

    def call(self, script: str, arg: object) -> Any:
        """Runs a script in the page; if the page is swapped while it runs, runs it again on the new page."""
        self.sync()
        try:
            return self.page.evaluate(script, arg)
        except Error as error:
            if "context was destroyed" not in str(error) and "navigat" not in str(error):
                raise
            self.leaving, self.navigated = False, True
            self.sync()
            return self.page.evaluate(script, arg)

    def settle(self, seconds: float) -> None:
        """Lets a freshly loaded page finish loading and run for `seconds` (unfilmed) so it starts the film
        looking ready rather than half-drawn."""
        try:
            self.page.wait_for_load_state("networkidle", timeout=15000)
        except Error:
            pass  # pages that poll forever never go idle; the load event has fired, which is enough
        self.page.evaluate("() => window.__cutaway.ready()")
        steps = max(1, int(seconds * 30))
        for _ in range(steps if self.recording else 0):
            self.page.evaluate("ms => window.__cutawayClock && window.__cutawayClock.tick(ms)", 1000 / 30)
        if not self.recording:
            self.page.wait_for_timeout(seconds * 1000)
        self.navigated = False

    def frame(self, state: dict[str, object], ms: float) -> tuple[float, float]:
        x, y = self.call("([s, ms]) => window.__cutaway.frame(s, ms)", [state, ms])
        return float(x), float(y)

    def follow(self, state: dict[str, object]) -> None:
        """Moves the real mouse with the drawn cursor, so hover effects light up as it passes over things."""
        cursor = state["cursor"]
        assert isinstance(cursor, dict)
        at = (float(cursor["x"]), float(cursor["y"]))
        if cursor["o"] and at != self.mouse:
            self.page.mouse.move(*at)
            self.mouse = at

    def capture(self, clip: tuple[float, float, float, float], zoom: float, quality: int) -> bytes:
        """The clip (page coordinates, CSS pixels) as a JPEG of clip size × zoom × the screen's scale, drawn afresh
        at that size, so a zoomed-in camera stays sharp."""
        assert self.cdp is not None
        x, y, w, h = clip
        shot = self.cdp.send("Page.captureScreenshot", {
            "format": "jpeg", "quality": quality, "optimizeForSpeed": True,
            "clip": {"x": x, "y": y, "width": w, "height": h, "scale": zoom}})
        return base64.b64decode(shot["data"])

    # The director's Page
    def rect(self, selector: str) -> Rect | None:
        """Where the element is. One that isn't there yet is waited for (up to a few seconds): while recording,
        the page's clock runs on meanwhile (unfilmed), so things a page shows after a timer appear too."""
        deadline = time.monotonic() + ELEMENT_WAIT
        while True:
            found = self.call("s => window.__cutaway.rect(s)", selector)
            if found:
                return Rect(found["x"], found["y"], found["w"], found["h"])
            if time.monotonic() > deadline:
                return None
            if self.recording:
                self.call("ms => window.__cutawayClock.tick(ms)", 100)
            self.page.wait_for_timeout(50)

    def scroll_plan(self, target: str | float, align: str) -> ScrollPlan | None:
        found = self.call("([t, a]) => window.__cutaway.scrollPlan(t, a)", [target, align])
        return ScrollPlan(int(found["id"]), float(found["start"]), float(found["end"])) if found else None

    def click(self, x: float, y: float) -> None:
        self.page.mouse.click(x, y)

    def move(self, x: float, y: float) -> None:
        self.page.mouse.move(x, y)

    def type(self, text: str) -> None:
        self.page.keyboard.type(text)

    def press(self, key: str) -> None:
        self.page.keyboard.press(key)

    def goto(self, url: str) -> None:
        self.page.goto(urllib.parse.urljoin(self.page.url, url), wait_until="load")
        self.navigated = True

    def run(self, script: str) -> None:
        self.call(f"async () => {{ {script}\n }}", None)


@contextmanager
def open_page(film: Film, url: str, recording: bool) -> Iterator[tuple[FilmPage, Screen]]:
    args = ["--hide-scrollbars", "--autoplay-policy=no-user-gesture-required", "--force-color-profile=srgb"]
    with sync_playwright() as playwright:
        screen = screen_for(film, playwright)
        browser = launch(playwright, headless=recording, args=args)
        try:
            # The overlay is drawn with inline styles, which a page's Content-Security-Policy may forbid.
            context = browser.new_context(**screen.context, bypass_csp=True)  # type: ignore[arg-type]
            style = {"width": screen.width, "height": screen.height, "background": film.style.background,
                     "text": film.style.text, "accent": film.style.accent, "font": film.style.font,
                     "logo": logo_uri(film.style.logo)}
            if recording:
                context.add_init_script(asset("clock.js"))
            context.add_init_script(f"window.__CUTAWAY_STYLE = {json.dumps(style)};\n" + asset("overlay.js"))
            page = context.new_page()
            try:
                page.goto(url, wait_until="load", timeout=60000)
            except Error as error:
                raise BrowserError(f"couldn't open {url}: {str(error).splitlines()[0]}") from None
            film_page = FilmPage(page, screen, recording)
            film_page.settle(film.settle)
            before(page, film_page, film.before)
            yield film_page, screen
        finally:
            browser.close()


def before(page: Page, film_page: FilmPage, actions: tuple[Action, ...]) -> None:
    """The film's `before` actions, done off camera once the page has loaded: a cookie banner refused, a pop-up
    closed. Each gets a moment for the page to react before the next, and the first frame."""
    for n, action in enumerate(actions, 1):
        where = f"before, action {n} ({action.describe()})"
        target = str(action.options.get("into", action.target))
        try:
            if action.verb == "wait":
                film_page.settle(float(action.target))
                continue
            if action.verb == "goto":
                film_page.goto(str(action.target))
            elif action.verb == "press":
                page.keyboard.press(str(action.target))
            elif action.verb == "scroll" and (action.target in ("top", "bottom") or isinstance(action.target, float)):
                page.evaluate("t => scrollTo(0, t === 'top' ? 0 : t === 'bottom' ? document.body.scrollHeight : t)",
                              action.target)
            else:
                found = page.locator(target).first
                found.wait_for(state="visible", timeout=BEFORE_TIMEOUT_MS)
                if action.verb == "click":
                    found.click(force=True, timeout=BEFORE_TIMEOUT_MS)  # force: the held clock stops "stable" checks
                elif action.verb == "hover":
                    found.hover(force=True, timeout=BEFORE_TIMEOUT_MS)
                elif action.verb == "type":
                    found.fill(str(action.target), timeout=BEFORE_TIMEOUT_MS)
                else:
                    found.scroll_into_view_if_needed(timeout=BEFORE_TIMEOUT_MS)
        except PlaywrightTimeout:
            raise BrowserError(f"{where}: nothing visible matches {target!r} within "
                               f"{BEFORE_TIMEOUT_MS // 1000} seconds (has the page changed?)") from None
        film_page.settle(0.6)


def logo_uri(logo: Path | None) -> str:
    if logo is None:
        return ""
    return f"data:{LOGO_TYPES[logo.suffix.lower()]};base64,{base64.b64encode(logo.read_bytes()).decode()}"


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Serves the film's folder, except hidden files and folders (.env, .git, Cutaway's own .cutaway)."""

    def hidden(self) -> bool:
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        return any(part.startswith(".") for part in path.split("/") if part)

    def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
        if self.hidden():
            self.send_error(404)
            return
        super().do_GET()

    def do_HEAD(self) -> None:  # noqa: N802 - headers only: a HEAD answer must not carry the file
        if self.hidden():
            self.send_error(404)
            return
        super().do_HEAD()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the stdlib's name
        pass


@contextmanager
def serve(folder: Path) -> Iterator[str]:
    """Serves the film's folder on a free local port (pages opened as files can't load their own data)."""
    handler = functools.partial(QuietHandler, directory=str(folder))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def run_app(app: App, url: str, folder: Path) -> Iterator[None]:
    """Starts the film's app (its own command, in the film's folder), waits until `url` answers, and stops it (and
    everything it started) afterwards."""
    if answers(url):
        raise BrowserError(f"something is already answering at {url}; stop it, or remove [app] to film it as is")
    # Its own process group, so stopping it also stops whatever it started (a dev server's workers).
    if sys.platform == "win32":
        process = subprocess.Popen(app.command, shell=True, cwd=folder,
                                   creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        process = subprocess.Popen(app.command, shell=True, cwd=folder, start_new_session=True)
    try:
        deadline = time.monotonic() + app.timeout
        while not answers(url):
            if process.poll() is not None:
                raise BrowserError(f"[app] command exited ({process.returncode}) before {url} answered")
            if time.monotonic() > deadline:
                raise BrowserError(f"[app] {url} didn't answer within {app.timeout:.0f} s")
            time.sleep(0.25)
        yield
    finally:
        stop(process)


def answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2):
            return True
    except urllib.error.HTTPError:
        return True  # it answered, even if with an error page
    except OSError:
        return False


def stop(process: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=10)
        return
    if process.poll() is not None:  # the shell has gone, but what it started may still run: the group goes too
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        return
    os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    # The shell may be gone while something it started ignores SIGTERM: whatever is left of the group goes now.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


@contextmanager
def film_url(film: Film) -> Iterator[str]:
    """The address to film: the local page served, or the app started, or the URL as given."""
    if film.is_local_page():
        cut = min((i for i in (film.url.find("?"), film.url.find("#")) if i >= 0), default=len(film.url))
        path, query = film.url[:cut], film.url[cut:]  # whichever of ? and # comes first ends the file's name
        page = (film.folder / path).resolve()
        if not page.is_file() or not page.is_relative_to(film.folder):
            raise FilmError(f"url: {film.url} is neither a web address nor a file in the film's folder")
        with serve(film.folder) as root:
            yield root + page.relative_to(film.folder).as_posix() + query
    elif film.app:
        with run_app(film.app, film.url, film.folder):
            yield film.url
    else:
        yield film.url
