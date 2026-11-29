from pathlib import Path

import pytest

from cutaway.film import FilmError, load, parse

FOLDER = Path("/films/demo")


def film(**top: object) -> dict[str, object]:
    raw: dict[str, object] = {"url": "page.html", "scene": [{"say": "Hello there."}]}
    raw.update(top)
    return raw


def test_minimal_film_gets_sensible_defaults() -> None:
    parsed = parse(film(), FOLDER)
    assert (parsed.width, parsed.height, parsed.fps, parsed.scale) == (1280, 720, 30, 1.5)
    assert parsed.name == "demo"
    assert parsed.scenes[0].id == "scene-01"
    assert parsed.scenes[0].caption == "Hello there."
    assert parsed.voice.engine == "auto"
    assert parsed.title_hold == 0.0  # no title, no title card
    assert parsed.is_local_page()


@pytest.mark.parametrize(("top", "scale"), [
    ({"size": "1920x1080"}, 1.0), ({"size": "1920x1080", "quality": "4k"}, 2.0), ({"size": "1080x1920"}, 1.0),
    ({"size": "1440x810", "quality": "4k"}, 2160 / 810), ({"device": "iPhone 15", "quality": "4k"}, 2.0),
])
def test_quality_sets_the_videos_size_whatever_the_pages(top: dict[str, object], scale: float) -> None:
    assert parse(film(**top), FOLDER).scale == pytest.approx(scale)


def test_title_brings_a_title_card() -> None:
    assert parse(film(title="Demo"), FOLDER).title_hold == 2.5


def test_actions_are_parsed_with_their_options() -> None:
    scene = {"say": "Look.", "do": [{"click": "#go", "at": 1.5}, {"type": "hi", "into": "#q", "speed": 10},
                                    {"zoom": "#map", "scale": 2}, {"wait": 1}, {"scroll": 400}]}
    actions = parse(film(scene=[scene]), FOLDER).scenes[0].actions
    assert [a.verb for a in actions] == ["click", "type", "zoom", "wait", "scroll"]
    assert actions[0].options == {"at": 1.5}
    assert actions[1].options == {"into": "#q", "speed": 10.0}
    assert actions[4].target == 400.0


@pytest.mark.parametrize(("scene", "message"), [
    ({"say": "x", "do": [{"clik": "#go"}]}, "unknown: clik"),
    ({"say": "x", "do": [{"click": "#a", "hover": "#b"}]}, "exactly one"),
    ({"say": "x", "do": [{"click": "#a", "into": "#b"}]}, "click doesn't take into"),
    ({"say": "x", "do": [{"wait": "long"}]}, "wait takes seconds"),
    ({"say": "x", "do": [{"zoom": "#a", "scale": 9}]}, "between 1 and 4"),
    ({"say": "x", "do": [{"scroll": "#a", "align": "left"}]}, "align must be"),
    ({"say": "x", "do": {"click": "#a"}}, "do must be a list"),
    ({"say": "x", "id": "End"}, "lowercase"),
    ({"say": "x", "id": "end"}, "kept for the [end]"),
    ({"do": []}, "say is missing"),
    ({"say": "x", "sya": "y"}, "unknown sya"),
])
def test_scene_mistakes_are_named(scene: dict[str, object], message: str) -> None:
    with pytest.raises(FilmError, match=None) as caught:
        parse(film(scene=[scene]), FOLDER)
    assert message in str(caught.value)


@pytest.mark.parametrize(("top", "message"), [
    ({"size": "big"}, "size must look like"),
    ({"device": "iPhone 15", "size": "800x600"}, "either size or device"),
    ({"quality": "8k"}, "quality must be"),
    ({"fps": 29}, "fps must be"),
    ({"music": "missing.mp3"}, "music file"),
    ({"scene": []}, "at least one"),
    ({"scene": [{"say": "a", "id": "x"}, {"say": "b", "id": "x"}]}, "used twice"),
    ({"voice": {"engine": "siri"}}, "engine must be"),
    ({"voice": {"speed": 3}}, "speed must be"),
    ({"style": {"accent": "teal"}}, "must be a colour"),
    ({"app": {"command": "npm start"}}, "url must be http"),
    ({"captions": "yes"}, "true or false"),
    ({"titel": "x"}, "unknown titel"),
])
def test_film_mistakes_are_named(top: dict[str, object], message: str) -> None:
    with pytest.raises(FilmError) as caught:
        parse(film(**top), FOLDER)
    assert message in str(caught.value)


def test_load_reads_a_folder_or_the_file(tmp_path: Path) -> None:
    (tmp_path / "film.toml").write_text('url = "https://example.com"\n[[scene]]\nsay = "Hi."\n', encoding="utf-8")
    assert load(tmp_path).url == load(tmp_path / "film.toml").url == "https://example.com"
    assert not load(tmp_path).is_local_page()


def test_load_reports_toml_syntax_and_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FilmError, match="no film.toml"):
        load(tmp_path)
    (tmp_path / "film.toml").write_text("url = ", encoding="utf-8")
    with pytest.raises(FilmError, match="film.toml"):
        load(tmp_path)


def test_voice_settings_pass_through_for_the_engine() -> None:
    voice = parse(film(voice={"engine": "command", "command": ["say", "{text}"], "exaggeration": 0.5}),
                  FOLDER).voice
    assert voice.settings == {"command": ["say", "{text}"], "exaggeration": 0.5}


def test_caption_can_be_replaced_or_hidden() -> None:
    scenes = parse(film(scene=[{"say": "Spoken.", "caption": "Shown."}, {"say": "Quiet.", "caption": False}]),
                   FOLDER).scenes
    assert [s.caption for s in scenes] == ["Shown.", None]


def test_logo_must_exist_and_be_an_image(tmp_path: Path) -> None:
    (tmp_path / "logo.svg").write_text("<svg/>", encoding="utf-8")
    assert parse(film(style={"logo": "logo.svg"}), tmp_path).style.logo == tmp_path / "logo.svg"
    with pytest.raises(FilmError, match="logo"):
        parse(film(style={"logo": "logo.gif"}), tmp_path)
