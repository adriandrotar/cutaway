import http.server
import json
import sys
import threading
import wave
from collections.abc import Iterator
from pathlib import Path

import pytest

from cutaway import media, voices
from cutaway.film import Film, FilmError, Voice, parse


def film_in(folder: Path, voice: dict[str, object], scenes: int = 2) -> Film:
    raw: dict[str, object] = {"url": "p.html", "voice": voice, "scene": [{"say": f"Line number {i}.", "id": f"s{i}"}
                                                      for i in range(scenes)]}
    return parse(raw, folder)


def tone(path: Path, seconds: float) -> Path:
    media.run(["-f", "lavfi", "-i", f"aevalsrc=0.3*sin(2*PI*440*t):s=44100:d={seconds}", str(path)])
    return path


def test_silent_engine_times_lines_by_their_words(tmp_path: Path) -> None:
    film = film_in(tmp_path, {"engine": "silent"})
    clips = voices.narrate(film, film.voice, set())
    assert set(clips) == {"s0", "s1"}
    assert media.seconds(clips["s0"]) == pytest.approx(0.4 + 3 / voices.WORDS_PER_SECOND, abs=0.01)


def test_unchanged_lines_are_not_narrated_again(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    film = film_in(tmp_path, {"engine": "silent"})
    first = voices.narrate(film, film.voice, set())
    capsys.readouterr()
    again = voices.narrate(film, film.voice, set())
    assert again == first and "Timing" not in capsys.readouterr().out
    voices.narrate(film, film.voice, {"s1"})
    assert "Timing 1 line at a calm reading pace" in capsys.readouterr().out


def test_changing_a_line_replaces_only_its_clip(tmp_path: Path) -> None:
    film = film_in(tmp_path, {"engine": "silent"})
    before = voices.narrate(film, film.voice, set())
    raw: dict[str, object] = {"url": "p.html", "voice": {"engine": "silent"},
           "scene": [{"say": "Line number 0.", "id": "s0"}, {"say": "A new second line.", "id": "s1"}]}
    after = voices.narrate(parse(raw, tmp_path), film.voice, set())
    assert after["s0"] == before["s0"] and after["s1"] != before["s1"]
    assert not before["s1"].exists()


def test_files_engine_uses_recordings_and_trims_their_silence(tmp_path: Path) -> None:
    (tmp_path / "voice").mkdir()
    for key in ("s0", "s1"):
        media.run(["-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-f", "lavfi", "-i",
                   "aevalsrc=0.3*sin(2*PI*440*t):d=1", "-filter_complex",
                   "[0]atrim=0:0.5[a];[1][a]concat=n=2:v=0:a=1[b];[b]apad=pad_dur=0.5[o]", "-map", "[o]",
                   str(tmp_path / "voice" / f"{key}.mp3")])
    film = film_in(tmp_path, {"engine": "files"})
    clips = voices.narrate(film, film.voice, set())
    with wave.open(str(clips["s0"])) as clip:
        assert clip.getframerate() == media.RATE and clip.getnchannels() == 1
    assert media.seconds(clips["s0"]) == pytest.approx(1.0, abs=0.12)


def test_files_engine_names_the_missing_recording(tmp_path: Path) -> None:
    film = film_in(tmp_path, {"engine": "files"})
    with pytest.raises(voices.VoiceError, match="no recording for 's0'"):
        voices.narrate(film, film.voice, set())


def test_command_engine_fills_in_text_and_out(tmp_path: Path) -> None:
    script = tmp_path / "speak.py"
    script.write_text(
        "import sys, wave\n"
        "text, out = sys.argv[1], sys.argv[2]\n"
        "w = wave.open(out, 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)\n"
        "w.writeframes((b'\\x00\\x10' * 1600) * len(text.split())); w.close()\n", encoding="utf-8")
    film = film_in(tmp_path, {"engine": "command", "command": [sys.executable, "speak.py", "{text}", "{out}"]}, 1)
    clip = voices.narrate(film, film.voice, set())["s0"]
    assert media.seconds(clip) == pytest.approx(0.3, abs=0.05)  # 3 words × 0.1 s


def test_command_engine_reports_a_failing_program(tmp_path: Path) -> None:
    film = film_in(tmp_path, {"engine": "command", "command": [sys.executable, "-c", "import sys; sys.exit(3)"]}, 1)
    with pytest.raises(voices.VoiceError, match="command failed for 's0' \\(3\\)"):
        voices.narrate(film, film.voice, set())


def test_presets_ship_with_the_package() -> None:
    for name in voices.PRESETS:
        assert voices.preset_clip(name).stat().st_size > 50_000


def test_auto_falls_back_to_silent_with_advice(monkeypatch: pytest.MonkeyPatch,
                                               capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(voices, "installed", lambda module: False)
    assert voices.resolve(Voice("auto", "", 1.0, {})).engine == "silent"
    assert "pip install chatterbox-tts" in capsys.readouterr().err


def test_missing_engine_and_key_fail_before_any_work(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voices, "installed", lambda module: False)
    with pytest.raises(FilmError, match="pip install kokoro-onnx"):
        voices.check_engine(Voice("kokoro", "", 1.0, {}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(voices.VoiceError, match="OPENAI_API_KEY"):
        voices.check_engine(Voice("openai", "", 1.0, {}))


class FakeSpeech(http.server.BaseHTTPRequestHandler):
    """Stands in for a cloud speech API: records each request and answers with a short WAV."""
    requests: list[tuple[str, dict[str, str], dict[str, object]]] = []

    def do_POST(self) -> None:  # noqa: N802 - the stdlib's name
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeSpeech.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        audio = Path(self.server.audio)  # type: ignore[attr-defined]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(audio.read_bytes())

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


@pytest.fixture
def fake_api(tmp_path: Path) -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeSpeech)
    server.audio = str(tone(tmp_path / "a.wav", 0.5))  # type: ignore[attr-defined]
    FakeSpeech.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


def test_openai_request(tmp_path: Path, fake_api: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    film = film_in(tmp_path, {"engine": "openai", "voice": "alloy", "base_url": fake_api,
                              "instructions": "Calm."}, 1)
    clips = voices.narrate(film, film.voice, set())
    path, headers, body = FakeSpeech.requests[0]
    assert path == "/v1/audio/speech"
    assert headers["authorization"] == "Bearer test-key"
    assert body == {"model": "gpt-4o-mini-tts", "input": "Line number 0.", "voice": "alloy",
                    "response_format": "wav", "speed": 1.0, "instructions": "Calm."}
    assert media.seconds(clips["s0"]) > 0.4


def test_elevenlabs_request(tmp_path: Path, fake_api: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    film = film_in(tmp_path, {"engine": "elevenlabs", "voice": "abc123", "base_url": fake_api}, 1)
    voices.narrate(film, film.voice, set())
    path, headers, body = FakeSpeech.requests[0]
    assert path == "/v1/text-to-speech/abc123?output_format=mp3_44100_128"
    assert headers["xi-api-key"] == "test-key"
    assert body == {"text": "Line number 0.", "model_id": "eleven_multilingual_v2"}
