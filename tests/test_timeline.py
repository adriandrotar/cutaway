from pathlib import Path

import pytest

from cutaway.film import parse
from cutaway.timeline import ACTIONS_AFTER, LEAD_IN, MAX_CUE, chunk, ease, fade, plan, split_cues, srt, time_actions


def make(scenes: list[dict[str, object]], **top: object) -> object:
    return parse({"url": "p.html", "scene": scenes, **top}, Path("/f/demo"))


def test_scenes_follow_the_narration() -> None:
    film = make([{"say": "One.", "id": "a"}, {"say": "Two.", "id": "b"}], title="T", gap=0.5)
    p = plan(film, {"a": 2.0, "b": 3.0})  # type: ignore[arg-type]
    a, b = p.scenes
    assert a.start == 2.5 and a.voice_at == 2.5 + LEAD_IN
    assert a.length == pytest.approx(LEAD_IN + 2.0 + 0.5)
    assert b.start == pytest.approx(a.end)
    assert p.total == pytest.approx(b.end + 0.2)
    assert p.end_voice_at is None


def test_long_actions_stretch_their_scene() -> None:
    film = make([{"say": "Quick.", "do": [{"wait": 6}]}])
    scene = plan(film, {"scene-01": 1.0}).scenes[0]  # type: ignore[arg-type]
    assert scene.length == pytest.approx(ACTIONS_AFTER + 6 + 0.3)


def test_actions_run_in_order_and_at_jumps_ahead() -> None:
    film = make([{"say": "x", "do": [{"click": "#a"}, {"wait": 1, "at": 5}, {"hover": "#b", "for": 2}]}])
    timed = time_actions(film.scenes[0].actions, 10.0)  # type: ignore[attr-defined]
    assert [t.start for t in timed] == [10.2, 15.4, 16.4]  # `at` counts from when the line starts
    assert [t.duration for t in timed] == [1.0, 1.0, 2.0]


def test_typing_takes_as_long_as_the_text() -> None:
    film = make([{"say": "x", "do": [{"type": "abcdefghij", "into": "#q", "speed": 10}]}])
    timed = time_actions(film.scenes[0].actions, 0.0)  # type: ignore[attr-defined]
    assert timed[0].duration == pytest.approx(0.9 + 1.0)


def test_end_card_with_a_line() -> None:
    film = make([{"say": "x"}], end={"text": "example.com", "say": "Bye."})
    p = plan(film, {"scene-01": 1.0, "end": 1.0})  # type: ignore[arg-type]
    assert p.end_voice_at == pytest.approx(p.end_start + 0.8)
    assert p.total > p.end_start + 3


def test_missing_narration_is_an_error() -> None:
    with pytest.raises(ValueError, match="scene-01"):
        plan(make([{"say": "x"}]), {})  # type: ignore[arg-type]


def test_captions_split_into_readable_pieces() -> None:
    text = ("Tessera is a living world of three hundred creatures, each with a name and a family, "
            "left alone for weeks. Nobody steers it.")
    pieces = chunk(text)
    assert all(len(piece) <= MAX_CUE for piece in pieces)
    assert " ".join(pieces) == text
    assert pieces[-1] == "Nobody steers it."


def test_cues_share_the_narration_by_length() -> None:
    cues = split_cues("Short one. A much longer second sentence here.", 1.0, 5.0)
    assert cues[0].start == 1.0 and cues[-1].end == pytest.approx(5.0)
    assert cues[1].end - cues[1].start > cues[0].end - cues[0].start


def test_srt_format() -> None:
    cues = split_cues("Hello.", 61.5, 63.25)
    assert srt(tuple(cues)) == "1\n00:01:01,500 --> 00:01:03,250\nHello.\n"


def test_ease_and_fade_edges() -> None:
    assert ease(-1) == 0 and ease(0.5) == 0.5 and ease(2) == 1
    assert fade(0.5, 1, 3, 0.5, 0.5) == 0
    assert fade(1.25, 1, 3, 0.5, 0.5) == 0.5
    assert fade(2, 1, 3, 0.5, 0.5) == 1
    assert fade(2.9, 1, 3, 0.5, 0.5) == pytest.approx(0.2)
