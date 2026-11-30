"""End to end, in a real browser: the clock, the overlay, and whole films rendered to MP4."""
import re
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from cutaway import media
from cutaway.browser import asset, launch
from cutaway.cli import main
from cutaway.film import load
from cutaway.make import Options, make

CLOCKED_PAGE = """<!doctype html><body><div id=a></div><div id=box style="width:10px;height:10px;
transition:transform 1s linear"></div><script>
window.log = [];
setTimeout(() => log.push(['timeout', performance.now()]), 250);
let n = 0;
const id = setInterval(() => { log.push(['interval', performance.now()]); if (++n == 3) clearInterval(id) }, 100);
requestAnimationFrame(t => log.push(['raf', t]));
setTimeout(() => document.getElementById('box').style.transform = 'translateX(100px)', 0);
</script>"""


def probe(video: Path) -> tuple[float, str]:
    out = subprocess.run([media.ffmpeg(), "-hide_banner", "-i", str(video)], capture_output=True, text=True).stderr
    hours, minutes, seconds = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out).groups()  # type: ignore[union-attr]
    size = re.search(r"Video: .*?(\d{3,4}x\d{3,4})", out).group(1)  # type: ignore[union-attr]
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds), size


def test_the_clock_only_moves_when_told() -> None:
    with sync_playwright() as playwright:
        browser = launch(playwright, headless=True, args=[])
        page = browser.new_page()
        page.add_init_script(asset("clock.js"))
        page.route("http://clock.test/", lambda route: route.fulfill(body=CLOCKED_PAGE, content_type="text/html"))
        page.goto("http://clock.test/")  # init scripts run on navigation (set_content would skip them)
        page.wait_for_timeout(400)  # real time passes; the page's doesn't
        assert page.evaluate("log") == []
        for _ in range(10):
            page.evaluate("window.__cutawayClock.tick(50)")
        log = page.evaluate("log")
        assert ["timeout", 250] in log
        assert [entry for entry in log if entry[0] == "interval"] == [["interval", 100], ["interval", 200],
                                                                       ["interval", 300]]
        assert ["raf", 50] in log
        page.evaluate("window.__cutawayClock.tick(0)")
        x = page.evaluate("new DOMMatrix(getComputedStyle(document.getElementById('box')).transform).m41")
        assert x == pytest.approx(50, abs=1)  # 500 ms into a 1 s transition from 0 to 100 px
        assert page.evaluate("Date.now() - performance.now()") == page.evaluate("Date.now() - performance.now()")
        first = page.evaluate("[Math.random(), Math.random()]")
        page.reload()
        assert page.evaluate("[Math.random(), Math.random()]") == first  # seeded: the same film renders the same
        browser.close()


@pytest.fixture
def starter(tmp_path: Path) -> Path:
    assert main(["new", str(tmp_path / "demo")]) == 0
    toml = tmp_path / "demo" / "film.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace('engine = "auto"', 'engine = "silent"'),
                    encoding="utf-8")
    return tmp_path / "demo"


def test_starter_film_renders(starter: Path) -> None:
    film = load(starter)
    out = starter / "out"
    video = make(film, Options(draft=True, gif=True, poster=True, check=False, out=out))
    length, size = probe(video)
    assert size == "960x540"
    assert 20 < length < 45
    assert (out / "demo-draft.srt").read_text(encoding="utf-8").startswith("1\n00:00:0")
    assert (out / "demo-draft.gif").stat().st_size > 10_000
    assert (out / "demo-draft.jpg").stat().st_size > 5_000


def test_phone_film_with_navigation(tmp_path: Path) -> None:
    (tmp_path / "a.html").write_text('<a id=next href="b.html" style="font-size:40px">Next</a>', encoding="utf-8")
    (tmp_path / "b.html").write_text('<h1 id=there>Page two</h1><button id=b>Hi</button>', encoding="utf-8")
    (tmp_path / "film.toml").write_text("""
url = "a.html"
device = "iPhone 13"
music = "none"
[voice]
engine = "silent"
[[scene]]
say = "Tap through."
do = [{ click = "#next" }, { click = "#b" }]
""", encoding="utf-8")
    video = make(load(tmp_path), Options(draft=False, gif=False, poster=False, check=False, out=tmp_path))
    _, size = probe(video)
    assert size == "1170x1992"  # the iPhone 13 browser viewport, 390x664, at its 3x


def test_app_is_started_and_stopped(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1 id=hi>Served by the app</h1>", encoding="utf-8")
    with socket.socket() as probe_socket:  # a port that's free right now
        probe_socket.bind(("127.0.0.1", 0))
        port = probe_socket.getsockname()[1]
    (tmp_path / "film.toml").write_text(f"""
url = "http://127.0.0.1:{port}/"
music = "none"
[app]
command = '"{Path(sys.executable).as_posix()}" -m http.server {port} --bind 127.0.0.1'
[voice]
engine = "silent"
[[scene]]
say = "Hi."
do = [{{ highlight = "#hi" }}]
""", encoding="utf-8")
    make(load(tmp_path), Options(draft=True, gif=False, poster=False, check=False, out=tmp_path))
    from cutaway.browser import answers
    assert not answers(f"http://127.0.0.1:{port}/")


def test_missing_element_fails_clearly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "p.html").write_text("<p>nothing here</p>", encoding="utf-8")
    (tmp_path / "film.toml").write_text("""
url = "p.html"
[voice]
engine = "silent"
[[scene]]
id = "intro"
say = "Click it."
do = [{ click = "#missing" }]
""", encoding="utf-8")
    assert main(["make", str(tmp_path), "--draft"]) == 1
    assert "intro at 0.2s: click '#missing'" in capsys.readouterr().err
    assert not (tmp_path / f"{tmp_path.name}-draft.mp4").exists()


def film_folder(tmp_path: Path, page: str, scenes: str, extra: str = "") -> Path:
    (tmp_path / "p.html").write_text(page, encoding="utf-8")
    (tmp_path / "film.toml").write_text(f'url = "p.html"\nmusic = "none"\n{extra}\n[voice]\nengine = "silent"\n'
                                        + scenes, encoding="utf-8")
    return tmp_path


def frame_at(video: Path, seconds: float, x: int, y: int) -> tuple[int, int, int]:
    raw = subprocess.run([media.ffmpeg(), "-v", "error", "-ss", f"{seconds}", "-i", str(video), "-frames:v", "1",
                          "-vf", f"crop=1:1:{x}:{y},format=rgb24", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    return raw[0], raw[1], raw[2]


def test_the_clock_keeps_date_and_web_animations_working() -> None:
    with sync_playwright() as playwright:
        browser = launch(playwright, headless=True, args=[])
        page = browser.new_page()
        page.add_init_script(asset("clock.js"))
        page.route("http://clock.test/", lambda route: route.fulfill(body="<div id=d></div>", content_type="text/html"))
        page.goto("http://clock.test/")
        assert page.evaluate("typeof Date()") == "string"  # without new, as old code does
        assert page.evaluate("new Date(2020, 0, 2).getFullYear()") == 2020
        assert page.evaluate("new Date() instanceof Date && Date.now() === new Date().getTime()")
        page.evaluate("""window.done = false; document.getElementById('d').animate([{opacity: 0}, {opacity: 1}],
                         500).finished.then(() => { window.done = true; })""")
        for _ in range(20):
            page.evaluate("window.__cutawayClock.tick(33)")
        assert page.evaluate("window.done")  # `await el.animate(...).finished` must not hang a page
        browser.close()


def test_overlay_stays_above_a_modal_dialog(tmp_path: Path) -> None:
    page = """<body style="margin:0;background:#fff"><dialog id=box style="width:300px;height:120px">
      <button id=inside style="font-size:30px">Inside</button></dialog>
      <script>document.getElementById('box').showModal()</script>"""
    folder = film_folder(tmp_path, page, '[[scene]]\nsay = "Look inside the dialog."\ndo = [{ highlight = "#inside" }]')
    video = make(load(folder), Options(draft=False, gif=False, poster=False, check=False, out=tmp_path))
    in_dialog = frame_at(video, 1.5, 1080, 585)  # inside the white dialog, away from the button
    assert max(in_dialog) < 200  # dimmed (white is 255): the spotlight is drawn above the dialog, not hidden under it


def test_overlay_works_on_a_page_whose_policy_forbids_inline_styles(tmp_path: Path) -> None:
    page = """<meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'self'">
      <body><h1 id=big>Big</h1><p id=far>Far away</p></body>"""
    folder = film_folder(tmp_path, page, '[[scene]]\nsay = "Look at the heading."\ndo = [{ highlight = "#big" }]')
    video = make(load(folder), Options(draft=False, gif=False, poster=False, check=False, out=tmp_path))
    assert max(frame_at(video, 1.5, 1700, 900)) < 200  # the corner is dimmed: the overlay's styles applied


def test_elements_shown_by_a_timer_are_waited_for(tmp_path: Path) -> None:
    page = """<button id=open style="font-size:30px">Open</button><script>
      document.getElementById('open').onclick = () => setTimeout(() => {
        const b = document.createElement('button'); b.id = 'late'; b.textContent = 'Late';
        document.body.appendChild(b); }, 600);</script>"""
    folder = film_folder(tmp_path, page, '[[scene]]\nsay = "Open it, then click."\n'
                                         'do = [{ click = "#open" }, { click = "#late" }]')
    make(load(folder), Options(draft=True, gif=False, poster=False, check=False, out=tmp_path))


def test_a_broken_autoplay_video_does_not_slow_the_render(tmp_path: Path) -> None:
    import time

    folder = film_folder(tmp_path, '<video autoplay muted src="missing.mp4"></video><h1>Hi</h1>',
                         '[[scene]]\nsay = "A page with a broken video."')
    began = time.monotonic()
    make(load(folder), Options(draft=True, gif=False, poster=False, check=False, out=tmp_path))
    assert time.monotonic() - began < 20


def test_local_url_may_carry_a_query(tmp_path: Path) -> None:
    folder = film_folder(tmp_path, '<h1 id=q></h1><script>q.textContent = location.search</script>',
                         '[[scene]]\nsay = "Hi."\ndo = [{ highlight = "#q" }]')
    toml = folder / "film.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace('url = "p.html"', 'url = "p.html?demo=1"'),
                    encoding="utf-8")
    make(load(folder), Options(draft=True, gif=False, poster=False, check=False, out=tmp_path))


def test_hidden_files_are_not_served(tmp_path: Path) -> None:
    import urllib.error
    import urllib.request

    from cutaway.browser import serve

    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / "p.html").write_text("ok", encoding="utf-8")
    with serve(tmp_path) as root:
        assert urllib.request.urlopen(root + "p.html").read() == b"ok"
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(root + ".env")
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(root + "%2Eenv")
