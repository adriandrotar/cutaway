"""What real websites and real use threw at Cutaway: cookie banners, very long pages, ids that change on every load,
scripts that open menus, and the edge cases a review found. Each was a bug or a gap once."""
import json
import tomllib
import urllib.request
from pathlib import Path

import pytest
from test_director import FakePage, film_with, run
from test_render import film_folder, frame_at

from cutaway import voices
from cutaway.browser import serve
from cutaway.cli import main
from cutaway.director import Director, Rect, ScrollPlan
from cutaway.draft import answer_of, film_toml
from cutaway.film import FilmError, Voice, load, parse
from cutaway.make import Options, heard_key, make
from cutaway.timeline import plan

# ---------- the director ----------


def test_a_script_runs_before_the_next_action_looks_for_what_it_opened() -> None:
    class Menu(FakePage):
        def rect(self, selector: str) -> Rect | None:
            self.done.append(("rect", selector))
            opened = any(kind == "js" for kind, _ in self.done)
            return Rect(100, 100, 200, 40) if selector == "#menu" and opened else None

    page = Menu({})
    run(film_with([{"js": "openMenu()"}, {"click": "#menu"}]), page, 3)
    kinds = [kind for kind, _ in page.done]
    assert kinds.index("js") < kinds.index("rect") and ("click", (200.0, 120.0)) in page.done


def test_a_scroll_too_fast_to_follow_is_flagged(capsys: pytest.CaptureFixture[str]) -> None:
    class LongPage(FakePage):
        def scroll_plan(self, target: str | float, align: str) -> ScrollPlan | None:
            return ScrollPlan(0, 0.0, 1080.0 * 12)  # twelve screens down

    run(film_with([{"scroll": "#deep"}]), LongPage({"#deep": Rect(0, 0, 10, 10)}), 3)
    assert 'scrolling 12 screens in 1.2 s is a blur; give it longer, e.g. { scroll = "#deep", for = 4 }' in \
        capsys.readouterr().err
    run(film_with([{"scroll": "#deep", "for": 5}]), LongPage({"#deep": Rect(0, 0, 10, 10)}), 7)
    assert "blur" not in capsys.readouterr().err


# ---------- before: off camera ----------


@pytest.mark.parametrize(("before", "message"), [
    ([{"zoom": "#x"}], "zoom is for the camera"),
    ([{"click": "#x", "at": 1.0}], "nothing before the film is timed"),
    ({"click": "#x"}, "before is a list of actions"),
])
def test_before_takes_only_off_camera_actions(before: object, message: str) -> None:
    with pytest.raises(FilmError, match=message):
        parse({"url": "p.html", "before": before, "scene": [{"say": "Hi."}]}, Path("/f"))


BANNER = '''<style>body{margin:0;background:#fff}#cookies{position:fixed;inset:0 0 auto 0;height:300px;background:#c00}
</style><div id=cookies><button data-reject-cookies="true" onclick="cookies.remove()">Reject</button></div>
<h1 id=t style="margin-top:400px">Hello</h1>'''


def test_a_cookie_banner_is_refused_off_camera(tmp_path: Path) -> None:
    folder = film_folder(tmp_path, BANNER, '[[scene]]\nsay = "Hello there."\ndo = [{ highlight = "#t" }]',
                         'before = [{ click = "button[data-reject-cookies=\\"true\\"]" }]')
    make(load(folder), Options(draft=True, gif=False, poster=False, check=False, out=tmp_path))
    red, green, blue = frame_at(tmp_path / f"{load(folder).name}-draft.mp4", 0.2, 320, 60)
    assert not (red > 150 and green < 80 and blue < 80)  # the banner never reaches the first frame


def test_a_before_action_that_finds_nothing_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = film_folder(tmp_path, "<h1 id=t>Hi</h1>", '[[scene]]\nsay = "Hello."\ndo = [{ highlight = "#t" }]',
                         'before = [{ click = "#no-such-banner" }]')
    assert main(["rehearse", str(folder)]) == 1
    assert "before, action 1" in capsys.readouterr().err


# ---------- the page map ----------


LONG_PAGE = ('<button data-reject-cookies="true">Reject</button><input id="search-main-b975a6a7">'
             + "<nav>" + "".join(f'<a href="#a{i}">Link {i}</a><br>' for i in range(400)) + "</nav>"
             + '<div style="height:20000px"></div><h2 id="Late_section">Late section</h2>')


def test_a_long_page_is_mapped_to_its_end_with_lasting_selectors(tmp_path: Path) -> None:
    (tmp_path / "page.html").write_text(LONG_PAGE, encoding="utf-8")
    assert main(["look", "page.html", "--folder", str(tmp_path)]) == 0
    mapped = json.loads((tmp_path / ".cutaway" / "look" / "page.json").read_text())["elements"]
    selectors = {e["selector"] for e in mapped}
    assert "#Late_section" in selectors  # far below hundreds of links, still on the map
    assert 'button[data-reject-cookies="true"]' in selectors  # what the button does, not where it sits
    assert not any("b975a6a7" in s for s in selectors)  # an id made up on each load would break the next visit


# ---------- edge cases from the review ----------


def test_a_local_address_may_route_inside_its_fragment(tmp_path: Path) -> None:
    folder = film_folder(tmp_path, '<h1 id=q></h1><script>q.textContent = location.hash</script>',
                         '[[scene]]\nsay = "Hi."\ndo = [{ highlight = "#q" }]')
    toml = folder / "film.toml"
    toml.write_text(toml.read_text().replace('url = "p.html"', 'url = "p.html#/search?q=x"'))
    make(load(folder), Options(draft=True, gif=False, poster=False, check=False, out=tmp_path))


def test_a_draft_never_replaces_the_final_films_files(tmp_path: Path) -> None:
    folder = film_folder(tmp_path, "<h1 id=t>Hi</h1>", '[[scene]]\nsay = "Hello."\ndo = [{ highlight = "#t" }]')
    make(load(folder), Options(draft=True, gif=False, poster=True, check=False, out=tmp_path / "out"))
    name = load(folder).name
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [f"{name}-draft.jpg", f"{name}-draft.mp4",
                                                                    f"{name}-draft.srt"]


def test_the_page_server_answers_head_with_headers_only(tmp_path: Path) -> None:
    (tmp_path / "p.html").write_text("x" * 5000, encoding="utf-8")
    with serve(tmp_path) as root:
        answer = urllib.request.urlopen(urllib.request.Request(root + "p.html", method="HEAD"))
        assert answer.headers["Content-Length"] == "5000" and answer.read() == b""


def test_drafted_scene_ids_never_collide() -> None:
    reply = {"title": "", "subtitle": "", "voice": "british-man", "end_text": "", "end_say": "",
             "scenes": [{"id": i, "say": "Hi there.", "actions": []} for i in ("x", "x-3", "x")]}
    film = parse(tomllib.loads(film_toml(answer_of(json.dumps(reply)), "p.html", [])), Path("/f"))
    assert len({s.id for s in film.scenes}) == 3


@pytest.mark.parametrize("action", [{"wait": True}, {"scroll": True}])
def test_true_is_not_a_number_of_seconds_or_pixels(action: dict[str, object]) -> None:
    with pytest.raises(FilmError):
        film_with([action])


def test_a_check_is_redone_when_the_words_change_but_the_recording_doesnt(tmp_path: Path) -> None:
    clip = tmp_path / "intro.wav"
    clip.write_bytes(b"the same recording")
    assert heard_key(clip, "small.en", "Welcome to Streak") != heard_key(clip, "small.en", "Welcome to Streak Pro")


def test_changing_the_listening_model_re_records_nothing() -> None:
    line = voices.lines_of(film_with([]))[0]
    plain = Voice("kokoro", "british-man", 1.0, {})
    checked = Voice("kokoro", "british-man", 1.0, {"check_model": "medium.en"})
    assert voices.fingerprint(plain, line) == voices.fingerprint(checked, line)


def test_planning_still_works_for_every_kind_of_film() -> None:  # the director's sort key changed
    film = film_with([{"click": "#a"}, {"js": "x()"}, {"type": "hi", "into": "#a"}])
    director = Director(film, plan(film, {s.id: 2.0 for s in film.scenes}), 1920, 1080)
    times = [e.at for e in director.events]
    assert times == sorted(times)


SCROLL_DRIVEN = '''<style>body{margin:0;height:3000px}
#bar{position:fixed;top:0;left:0;height:8px;width:100%;background:#0a7;transform-origin:left;
animation:grow linear both;animation-timeline:scroll()}@keyframes grow{from{transform:scaleX(0)}
to{transform:scaleX(1)}}</style><div id=bar></div><h1 id=t style="margin-top:200px">Reading progress</h1>
<h2 id=end style="margin-top:2400px">The end</h2>'''


def test_a_page_with_scroll_driven_animations_films(tmp_path: Path) -> None:
    folder = film_folder(tmp_path, SCROLL_DRIVEN, '[[scene]]\nsay = "Scroll down to the end."\n'
                                                  'do = [{ highlight = "#t" }, { scroll = "#end" }]')
    make(load(folder), Options(draft=True, gif=False, poster=False, check=False, out=tmp_path))  # used to crash
