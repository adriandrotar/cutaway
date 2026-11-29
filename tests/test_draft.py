import http.server
import json
import shutil
import threading
import tomllib
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from cutaway.cli import main
from cutaway.draft import DraftError, Unusable, answer_of, draft, film_toml, pick
from cutaway.film import parse


def act(do: str, selector: str = "none", text: str = "", seconds: float = 0, at: float = 0) -> dict[str, object]:
    return {"do": do, "selector": selector, "text": text, "seconds": seconds, "at": at, "align_top": False}


def answer(*actions: dict[str, object]) -> str:
    return json.dumps({"title": "Streak", "subtitle": "", "voice": "british-woman", "end_text": "", "end_say": "",
                       "scenes": [{"id": "Add habit", "say": "Type a habit, press Enter.", "actions": list(actions)}]})


GOOD = answer(act("type", "#habit", "Read"), act("press", text="Enter"))


def starter(folder: Path) -> Path:
    folder.mkdir()
    with resources.as_file(resources.files("cutaway").joinpath("assets", "starter", "page.html")) as page:
        shutil.copyfile(page, folder / "page.html")
    return folder


class Scripted:
    """Stands in for the model: replies in turn, and keeps what it was shown."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.turns: list[str] = []
        self.shots: tuple[bytes, ...] = ()

    def __call__(self, system: str, shots: tuple[bytes, ...], turns: list[str], shape: dict[str, Any]) -> str:
        self.turns, self.shots, self.shape = list(turns), shots, shape
        return self.replies.pop(0)


def test_the_answer_becomes_a_well_formed_film() -> None:
    reply = json.dumps({**json.loads(GOOD), "end_text": "streak.app", "end_say": 'Say "hi".'})
    toml = film_toml(answer_of(reply), "page.html", ["#habit"])
    film = parse(tomllib.loads(toml), Path("/films/x"))
    assert film.scenes[0].id == "add-habit" and film.voice.voice == "british-woman"
    assert [(a.verb, a.target, a.options) for a in film.scenes[0].actions] == [
        ("type", "Read", {"into": "#habit"}), ("press", "Enter", {})]
    assert film.end_say == 'Say "hi".' and film.title == "Streak" and film.subtitle == ""


@pytest.mark.parametrize(("action", "message"), [
    (act("click", "#made-up"), "needs a selector from the page's map"),
    (act("zoom", "off"), 'or "out"'),
    (act("type", "#habit"), "needs the text"),
    (act("wait"), "needs seconds"),
])
def test_unusable_answers_say_what_is_wrong(action: dict[str, object], message: str) -> None:
    with pytest.raises(Unusable, match=None) as caught:
        film_toml(answer_of(answer(action)), "page.html", ["#habit"])
    assert message in str(caught.value) and "scene 1 (add-habit), action 1" in str(caught.value)


def test_a_fenced_or_broken_answer() -> None:
    assert answer_of("```json\n" + GOOD + "\n```")["title"] == "Streak"
    with pytest.raises(Unusable, match="valid JSON"):
        answer_of("{nope")


def test_a_film_that_fails_on_the_page_goes_back_to_be_fixed(tmp_path: Path) -> None:
    broken = answer(act("click", "#stats"))  # a real element, but below the screen: it needs a scroll first
    writer = Scripted(broken, GOOD)
    toml, video = draft(starter(tmp_path / "film"), "page.html", "adding a habit", writer, force=False)
    assert "doesn't work yet" in writer.turns[2] and "#stats" in writer.turns[2]  # the error, sent back
    assert '{ type = "Read", into = "#habit" }' in toml.read_text(encoding="utf-8")
    assert "#habit" in writer.shape["properties"]["scenes"]["items"]["properties"]["actions"]["items"][
        "properties"]["selector"]["enum"]  # only the page's own selectors may be used
    assert video is not None and video.stat().st_size > 10_000  # the rehearsal was recorded
    assert writer.shots[0][:2] == b"\xff\xd8"  # a JPEG screenshot of the page
    first = writer.turns[0]
    assert "adding a habit" in first and '"#habit"' in first and "Stretch" not in first  # the page's real map


def test_it_gives_up_after_the_repairs_and_leaves_the_film_to_fix(tmp_path: Path) -> None:
    broken = answer(act("click", "#stats"))
    with pytest.raises(DraftError, match="still fails"):
        draft(starter(tmp_path / "film"), "page.html", "", Scripted(broken, broken, broken), force=False)
    assert "#stats" in (tmp_path / "film" / "film.toml").read_text(encoding="utf-8")


def test_an_existing_film_is_kept_unless_forced(tmp_path: Path) -> None:
    folder = starter(tmp_path / "film")
    (folder / "film.toml").write_text("mine", encoding="utf-8")
    with pytest.raises(DraftError, match="--force"):
        draft(folder, "page.html", "", Scripted(GOOD), force=False)
    assert (folder / "film.toml").read_text(encoding="utf-8") == "mine"


class FakeModel(http.server.BaseHTTPRequestHandler):
    """Stands in for a model API (Anthropic's or an OpenAI-compatible one): records the request, answers GOOD."""
    requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def do_POST(self) -> None:  # noqa: N802 - the stdlib's name
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeModel.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        if self.path.endswith("/messages"):
            reply: dict[str, Any] = {
                "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                "content": [{"type": "text", "text": GOOD}], "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1}}
        else:
            reply = {"choices": [{"message": {"role": "assistant", "content": GOOD}}]}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


@pytest.fixture
def fake_model() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    FakeModel.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_claude_is_sent_the_screenshot_page_and_conversation(fake_model: str,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake_model)
    write = pick("anthropic", "", "")
    assert write("system", (b"\xff\xd8jpeg",), ["page", "reply", "fix it"], {"type": "object"}) == GOOD
    path, headers, body = FakeModel.requests[0]
    assert path == "/v1/messages" and "test-key" in (headers.get("x-api-key", "") + headers.get("authorization", ""))
    assert "server-side-fallback-2026-07-01" in headers["anthropic-beta"] and body["fallbacks"] == "default"
    assert body["model"] == "claude-opus-5-5" and body["system"] == "system"
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": {"type": "object"}}
    first = body["messages"][0]["content"]
    assert first[0]["type"] == "image" and first[0]["source"]["media_type"] == "image/jpeg"
    assert first[1] == {"type": "text", "text": "page"}
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]


def test_an_openai_compatible_server_is_sent_the_same(fake_model: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    write = pick("openai", "llava", fake_model + "/v1")  # a local server needs no key
    assert write("system", (b"\xff\xd8jpeg",), ["page"], {"type": "object"}) == GOOD
    path, headers, body = FakeModel.requests[0]
    assert path == "/v1/chat/completions" and "authorization" not in headers
    assert body["messages"][0] == {"role": "system", "content": "system"}
    assert body["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert body["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_openai_needs_a_key_and_a_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    with pytest.raises(DraftError, match="OPENAI_API_KEY"):
        pick("openai", "gpt", "")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    with pytest.raises(DraftError, match="--model"):
        pick("openai", "", "")


def test_look_and_rehearse_for_an_assistant(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = starter(tmp_path / "film")
    assert main(["look", "page.html", "--folder", str(folder), "--check", "#list li", "--check", "#nope"]) == 0
    shown = capsys.readouterr().out
    assert "#habit  input [text]" in shown and "Small things, every day." in shown
    assert "#list li  matches 2 visible elements" in shown and "#nope  matches nothing" in shown
    assert (folder / ".cutaway" / "look" / "screenshot.jpg").read_bytes()[:2] == b"\xff\xd8"
    (folder / "film.toml").write_text(toml_of_good(), encoding="utf-8")
    assert main(["rehearse", str(folder)]) == 0
    assert "every action ran" in capsys.readouterr().out
    assert (folder / ".cutaway" / "film" / "rehearsal" / "sheet.jpg").stat().st_size > 5_000
    (folder / "film.toml").write_text(toml_of_good().replace('"#habit"', '"#stats"'), encoding="utf-8")
    assert main(["rehearse", str(folder)]) == 1  # typing into something off screen: stopped, with the reason
    assert "off screen" in capsys.readouterr().err


def test_the_guide_is_there_for_assistants(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["guide"]) == 0
    guide = capsys.readouterr().out
    assert "cutaway look" in guide and "cutaway rehearse" in guide and "cutaway make" in guide


def toml_of_good() -> str:
    return film_toml(answer_of(GOOD), "page.html", ["#habit"]).replace(
        "[voice]\n", '[voice]\nengine = "silent"\n')
