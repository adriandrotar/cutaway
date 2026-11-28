"""The browser side: a Chromium page with Cutaway's clock and overlay installed, the film's page loaded in it, and
the actions (click, type, scroll…) done to it as real input. Also serves a local page and starts the film's app."""
from __future__ import annotations

import base64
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

from playwright.sync_api import Browser, Error, Page, Playwright, sync_playwright

from cutaway.director import Rect, ScrollPlan
from cutaway.film import LOGO_TYPES, App, Film, FilmError

ELEMENT_WAIT = 4.0  # real seconds an element may take to appear (data still loading) before it counts as missing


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
        self.navigated = False
        self.mouse = (-1.0, -1.0)
        page.on("framenavigated", self.on_navigate)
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
        if self.navigated:
            self.settle(0.5)
        try:
            x, y = self.page.evaluate("([s, ms]) => window.__cutaway.frame(s, ms)", [state, ms])
        except Error as error:
            if "context was destroyed" not in str(error) and "navigat" not in str(error):
                raise
            self.settle(0.5)  # the page navigated mid-frame: draw this frame on the new page
            x, y = self.page.evaluate("([s, ms]) => window.__cutaway.frame(s, ms)", [state, ms])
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
        deadline = time.monotonic() + ELEMENT_WAIT
        while True:
            found = self.page.evaluate("s => window.__cutaway.rect(s)", selector)
            if found:
                return Rect(found["x"], found["y"], found["w"], found["h"])
            if time.monotonic() > deadline:
                return None
            self.page.wait_for_timeout(100)

    def scroll_plan(self, target: str | float, align: str) -> ScrollPlan | None:
        found = self.page.evaluate("([t, a]) => window.__cutaway.scrollPlan(t, a)", [target, align])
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
        self.page.evaluate(f"async () => {{ {script}\n }}")


@contextmanager
def open_page(film: Film, url: str, recording: bool) -> Iterator[tuple[FilmPage, Screen]]:
    args = ["--hide-scrollbars", "--autoplay-policy=no-user-gesture-required", "--force-color-profile=srgb"]
    with sync_playwright() as playwright:
        screen = screen_for(film, playwright)
        browser = launch(playwright, headless=recording, args=args)
        try:
            context = browser.new_context(**screen.context)  # type: ignore[arg-type]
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
            yield film_page, screen
        finally:
            browser.close()


def logo_uri(logo: Path | None) -> str:
    if logo is None:
        return ""
    return f"data:{LOGO_TYPES[logo.suffix.lower()]};base64,{base64.b64encode(logo.read_bytes()).decode()}"


class QuietHandler(http.server.SimpleHTTPRequestHandler):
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
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        if sys.platform != "win32":
            os.killpg(process.pid, signal.SIGKILL)
        process.kill()


@contextmanager
def film_url(film: Film) -> Iterator[str]:
    """The address to film: the local page served, or the app started, or the URL as given."""
    if film.is_local_page():
        page = (film.folder / film.url).resolve()
        if not page.is_file() or not page.is_relative_to(film.folder):
            raise FilmError(f"url: {film.url} is neither a web address nor a file in the film's folder")
        with serve(film.folder) as root:
            yield root + page.relative_to(film.folder).as_posix()
    elif film.app:
        with run_app(film.app, film.url, film.folder):
            yield film.url
    else:
        yield film.url
