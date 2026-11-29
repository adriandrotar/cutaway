from pathlib import Path

import pytest

from cutaway.director import ActionError, Director, Rect, ScrollPlan, centre_rect, frame_rect, keystrokes
from cutaway.film import Film, parse
from cutaway.timeline import plan


class FakePage:
    """Records what the director does to the page; every element sits at a known place."""

    def __init__(self, rects: dict[str, Rect]) -> None:
        self.rects = rects
        self.done: list[tuple[str, object]] = []

    def rect(self, selector: str) -> Rect | None:
        return self.rects.get(selector)

    def scroll_plan(self, target: str | float, align: str) -> ScrollPlan | None:
        return ScrollPlan(0, 0.0, 900.0) if target in self.rects or target == "bottom" else None

    def click(self, x: float, y: float) -> None:
        self.done.append(("click", (x, y)))

    def move(self, x: float, y: float) -> None:
        self.done.append(("move", (x, y)))

    def type(self, text: str) -> None:
        self.done.append(("type", text))

    def press(self, key: str) -> None:
        self.done.append(("press", key))

    def goto(self, url: str) -> None:
        self.done.append(("goto", url))

    def run(self, script: str) -> None:
        self.done.append(("js", script))


def film_with(actions: list[dict[str, object]], **top: object) -> Film:
    return parse({"url": "p.html", "scene": [{"say": "Watch this.", "do": actions}], **top}, Path("/f/d"))


def run(film: Film, page: FakePage, until: float, fps: int = 30) -> list[dict[str, object]]:
    director = Director(film, plan(film, {s.id: 2.0 for s in film.scenes}), 1920, 1080)
    frames = []
    for i in range(int(until * fps)):
        director.advance(i / fps, page)
        frames.append(director.frame(i / fps))
    return frames


def test_click_moves_the_cursor_then_clicks_the_middle_of_the_element() -> None:
    page = FakePage({"#go": Rect(100, 200, 200, 50)})
    frames = run(film_with([{"click": "#go"}]), page, 3)
    assert page.done == [("click", (200.0, 225.0))]
    cursors = [f["cursor"] for f in frames]
    assert cursors[0]["o"] == 0  # type: ignore[index]
    assert cursors[30]["x"] == 200 and cursors[30]["y"] == 225  # type: ignore[index]
    assert max(c["press"] for c in cursors) > 0.9  # type: ignore[index]
    assert any(f["ripple"] for f in frames)


def test_typing_clicks_the_field_then_types_each_character() -> None:
    page = FakePage({"#q": Rect(0, 0, 400, 40)})
    run(film_with([{"type": "hey", "into": "#q"}, {"press": "Enter"}]), page, 4)
    assert page.done == [("click", (200.0, 20.0)), ("type", "h"), ("type", "e"), ("type", "y"),
                         ("press", "Enter")]


def test_missing_element_names_scene_time_and_action() -> None:
    with pytest.raises(ActionError, match=r"scene-01 at 0.2s: click '#nope'"):
        run(film_with([{"click": "#nope"}]), FakePage({}), 2)


def test_off_screen_element_suggests_scrolling_to_it() -> None:
    with pytest.raises(ActionError, match="scroll = \"#low\""):
        run(film_with([{"hover": "#low"}]), FakePage({"#low": Rect(0, 2000, 100, 100)}), 2)


def test_scroll_eases_from_start_to_end() -> None:
    frames = run(film_with([{"scroll": "bottom"}]), FakePage({}), 2)
    ys = [f["scroll"][0]["y"] for f in frames if f["scroll"]]  # type: ignore[index]
    assert ys[0] == 0 and ys[-1] == 900
    assert ys == sorted(ys)


def test_zoom_frames_the_element_and_zooms_back_out() -> None:
    page = FakePage({"#map": Rect(800, 400, 320, 180)})
    film = film_with([{"zoom": "#map", "scale": 2}, {"wait": 0.5}, {"zoom": "out"}])
    frames = run(film, page, 4)
    widths = [f["camera"][2] for f in frames]  # type: ignore[index]
    assert min(widths) == pytest.approx(960)
    assert widths[-1] == 1920


def test_fitting_keeps_the_screen_shape_and_stays_on_the_page() -> None:
    corner = frame_rect(Rect(0, 0, 100, 100), 1920, 1080)
    assert (corner.x, corner.y) == (0, 0)
    assert corner.w / corner.h == pytest.approx(1920 / 1080)
    assert corner.w == pytest.approx(1920 / 2.5)  # small things: no closer than the limit
    big = frame_rect(Rect(0, 0, 1800, 1000), 1920, 1080)
    assert big.w == 1920  # never zooms out past the page


def test_a_given_scale_is_exact_even_for_a_big_element() -> None:
    camera = centre_rect(Rect(500, 0, 1000, 400), 1.5, 1920, 1080)
    assert camera.w == pytest.approx(1280)
    assert camera.x + camera.w / 2 == pytest.approx(1000)  # centred on the element
    assert camera.y == pytest.approx(0)  # but not above the page's top


def test_spotlight_fades_in_and_lasts_the_scene() -> None:
    frames = run(film_with([{"highlight": "#x"}]), FakePage({"#x": Rect(10, 10, 100, 50)}), 3.5)
    spots = [f["spot"] for f in frames]
    assert spots[0] is None
    assert spots[30] == {"selector": "#x", "o": 1.0}
    assert spots[-1] is None


def test_title_card_then_captions_then_end_card() -> None:
    film = film_with([], title="Demo", subtitle="sub", end={"text": "example.com"})
    frames = run(film, FakePage({}), 9)
    assert frames[0]["card"] == {"o": 1.0, "title": "Demo", "line": "sub"}
    assert frames[int(3.6 * 30)]["card"]["o"] == 0  # type: ignore[index]
    assert frames[int(3.6 * 30)]["caption"]["text"] == "Watch this."  # type: ignore[index]
    assert frames[-1]["card"]["line"] == "example.com"  # type: ignore[index]


def test_no_captions_when_switched_off() -> None:
    frames = run(film_with([], captions=False), FakePage({}), 2)
    assert all(f["caption"] == {"o": 0.0} for f in frames)


def test_typing_has_a_human_rhythm_but_keeps_its_time() -> None:
    times = keystrokes("hello, world", 12.0)
    gaps = [b[0] - a[0] for a, b in zip(times, times[1:], strict=False)]
    assert "".join(char for _, char in times) == "hello, world"
    assert len(set(round(g, 3) for g in gaps)) > 3  # not machine-even
    assert times[-1][0] < len("hello, world") / 12.0  # done within the planned time
    assert keystrokes("hello, world", 12.0) == times  # the same every render


def test_a_misspelt_highlight_is_an_error_not_a_missing_spotlight() -> None:
    with pytest.raises(ActionError, match="no visible element matches '#typo'"):
        run(film_with([{"highlight": "#typo"}]), FakePage({}), 2)


def test_browser_errors_carry_the_scene_time_and_action() -> None:
    class Grumpy(FakePage):
        def press(self, key: str) -> None:
            raise RuntimeError(f'Unknown key: "{key}"\nCall log: …')

    with pytest.raises(ActionError, match=r"scene-01 at 0.3s: press 'Ctrl\+A': Unknown key: \"Ctrl\+A\"$"):
        run(film_with([{"press": "Ctrl+A"}]), Grumpy({}), 2)


def test_caption_pieces_of_one_line_cut_without_a_blink() -> None:
    long_line = "This is the first sentence of a line. And this is its second sentence, said right after."
    film = parse({"url": "p.html", "scene": [{"say": long_line}]}, Path("/f/d"))
    director = Director(film, plan(film, {"scene-01": 6.0}), 1920, 1080)
    first, second = director.plan.cues
    handover = [director.caption(first.end + d) for d in (-0.02, 0.0, 0.02)]
    assert all(c["o"] == 1.0 for c in handover)
    assert [c["text"] for c in handover] == [first.text, second.text, second.text]


def test_a_zoom_that_barely_moves_in_is_flagged(capsys: pytest.CaptureFixture[str]) -> None:
    run(film_with([{"zoom": "#hero"}]), FakePage({"#hero": Rect(100, 100, 1500, 800)}), 2)
    assert "barely moves in" in capsys.readouterr().err
    run(film_with([{"zoom": "#button"}]), FakePage({"#button": Rect(100, 100, 200, 60)}), 2)
    assert capsys.readouterr().err == ""


def test_acting_outside_the_zoomed_camera_is_stopped() -> None:
    page = FakePage({"#mail": Rect(800, 500, 300, 40), "#github": Rect(1700, 900, 100, 30)})
    with pytest.raises(ActionError, match="outside the zoomed-in camera"):
        run(film_with([{"zoom": "#mail"}, {"hover": "#github"}]), page, 4)
    run(film_with([{"zoom": "#mail"}, {"zoom": "out"}, {"hover": "#github"}]), page, 5)  # zoomed out first: fine


def test_something_under_the_captions_is_flagged(capsys: pytest.CaptureFixture[str]) -> None:
    low = FakePage({"#low": Rect(100, 950, 300, 60), "#card": Rect(100, 300, 600, 900)})
    run(film_with([{"hover": "#low"}]), low, 2)
    assert "where captions are shown" in capsys.readouterr().err
    run(film_with([{"highlight": "#card"}]), low, 2)
    assert "'#card' is cut off at the bottom of the frame or runs under the captions" in capsys.readouterr().err
    run(film_with([{"hover": "#low"}], captions=False), low, 2)
    assert capsys.readouterr().err == ""


def test_at_the_end_of_the_page_it_says_no_scroll_will_help(capsys: pytest.CaptureFixture[str]) -> None:
    class Bottom(FakePage):  # scrolled as far as the page goes
        def scroll_plan(self, target: str | float, align: str) -> ScrollPlan | None:
            return ScrollPlan(0, 900.0, 900.0)

    page = Bottom({"#low": Rect(100, 950, 300, 60), "#list": Rect(100, 500, 600, 520)})
    run(film_with([{"highlight": "#list"}, {"hover": "#low"}]), page, 3)
    err = capsys.readouterr().err
    assert err.count("the page ends there, so no scroll lifts it higher") == 2 and "scroll so" not in err
