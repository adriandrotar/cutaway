import http.server
import json
import shutil
import threading
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from cutaway.draft import DraftError, draft, pick, toml_of

GOOD = """```toml
title = "Streak"
url = "page.html"
[voice]
engine = "silent"
[[scene]]
id = "add"
say = "Type a habit and press Enter."
do = [{ type = "Read", into = "#habit" }, { press = "Enter" }]
```"""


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

    def __call__(self, system: str, shots: tuple[bytes, ...], turns: list[str]) -> str:
        self.turns, self.shots = list(turns), shots
        return self.replies.pop(0)


def test_the_reply_is_taken_from_its_toml_block() -> None:
    assert toml_of("Here it is:\n```toml\nurl = \"a\"\n```\nEnjoy.") == 'url = "a"\n'
    assert toml_of('url = "a"') == 'url = "a"\n'


def test_a_film_that_fails_on_the_page_goes_back_to_be_fixed(tmp_path: Path) -> None:
    broken = GOOD.replace("#habit", "#no-such-field")
    writer = Scripted(broken, GOOD)
    toml, video = draft(starter(tmp_path / "film"), "page.html", "adding a habit", writer, force=False)
    assert "#no-such-field" in writer.turns[2] and "doesn't work yet" in writer.turns[2]  # the error, sent back
    assert toml.read_text(encoding="utf-8") == toml_of(GOOD)
    assert video is not None and video.stat().st_size > 10_000  # the rehearsal was recorded
    assert writer.shots[0][:2] == b"\xff\xd8"  # a JPEG screenshot of the page
    first = writer.turns[0]
    assert "adding a habit" in first and '"#habit"' in first and "Stretch" not in first  # the page's real map


def test_a_wrong_url_is_sent_back(tmp_path: Path) -> None:
    writer = Scripted(GOOD.replace('url = "page.html"', 'url = "https://example.com"'), GOOD)
    draft(starter(tmp_path / "film"), "page.html", "", writer, force=False)
    assert 'url must be exactly "page.html"' in writer.turns[2]


def test_it_gives_up_after_the_repairs_and_leaves_the_film_to_fix(tmp_path: Path) -> None:
    broken = GOOD.replace("#habit", "#missing")
    with pytest.raises(DraftError, match="still fails"):
        draft(starter(tmp_path / "film"), "page.html", "", Scripted(broken, broken, broken), force=False)
    assert "#missing" in (tmp_path / "film" / "film.toml").read_text(encoding="utf-8")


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
    assert write("system", (b"\xff\xd8jpeg",), ["page", "reply", "fix it"]) == GOOD
    path, headers, body = FakeModel.requests[0]
    assert path == "/v1/messages" and "test-key" in (headers.get("x-api-key", "") + headers.get("authorization", ""))
    assert "server-side-fallback-2026-07-01" in headers["anthropic-beta"] and body["fallbacks"] == "default"
    assert body["model"] == "claude-opus-5-5" and body["system"] == "system"
    first = body["messages"][0]["content"]
    assert first[0]["type"] == "image" and first[0]["source"]["media_type"] == "image/jpeg"
    assert first[1] == {"type": "text", "text": "page"}
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]


def test_an_openai_compatible_server_is_sent_the_same(fake_model: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    write = pick("openai", "llava", fake_model + "/v1")  # a local server needs no key
    assert write("system", (b"\xff\xd8jpeg",), ["page"]) == GOOD
    path, headers, body = FakeModel.requests[0]
    assert path == "/v1/chat/completions" and "authorization" not in headers
    assert body["messages"][0] == {"role": "system", "content": "system"}
    assert body["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_openai_needs_a_key_and_a_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    with pytest.raises(DraftError, match="OPENAI_API_KEY"):
        pick("openai", "gpt", "")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    with pytest.raises(DraftError, match="--model"):
        pick("openai", "", "")
