"""Narration: each scene's line spoken by the film's voice engine, made uniform and cached, so changing one line
re-records only that line.

Engines: chatterbox (natural, local), kokoro (fast, local), openai and elevenlabs (cloud, your own key), command
(any program), files (your own recordings) and silent (timing only)."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import warnings
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from cutaway import media
from cutaway.film import Film, FilmError, Voice, local_path

CACHE = Path(os.environ.get("CUTAWAY_CACHE") or Path.home() / ".cache" / "cutaway")
RECORDING_EXTENSIONS = (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aiff", ".aif")
WORDS_PER_SECOND = 2.6  # a calm narrator, for the silent engine's timing

# Ready-made voices: (Kokoro voice, Kokoro speed). Chatterbox copies the style of a short reference clip; Cutaway's
# reference clips are these Kokoro voices reading a fixed passage (tools/make_voices.py), so no real person's
# voice is involved and every clip can be remade from source.
PRESETS = {
    "british-man": ("bm_george", 1.07),
    "british-woman": ("bf_emma", 1.0),
    "american-man": ("am_michael", 1.0),
    "american-woman": ("af_heart", 1.0),
}
DEFAULT_PRESET = "british-man"
KOKORO_FILES = {  # name: (url, sha256)
    "kokoro-v1.0.onnx": ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
                         "kokoro-v1.0.onnx", "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5"),
    "voices-v1.0.bin": ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
                        "voices-v1.0.bin", "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"),
}


class VoiceError(RuntimeError):
    """An engine isn't installed, isn't set up, or failed to speak a line."""


@dataclass(frozen=True)
class Line:
    key: str
    text: str


# (lines, voice, temp dir, film folder) → a raw clip per key, written in the temp dir
Render = Callable[[list[Line], Voice, Path, Path], dict[str, Path]]


def lines_of(film: Film) -> list[Line]:
    lines = [Line(scene.id, scene.say) for scene in film.scenes]
    if film.end_say:
        lines.append(Line("end", film.end_say))
    return lines


def installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def resolve(voice: Voice) -> Voice:
    """`auto` becomes the best engine installed here."""
    if voice.engine != "auto":
        return voice
    for engine, module in (("chatterbox", "chatterbox"), ("kokoro", "kokoro_onnx")):
        if installed(module):
            return Voice(engine, voice.voice, voice.speed, voice.settings)
    print("! No voice engine is installed, so the narration is silent (the timing still follows the script).\n"
          "  For a natural voice: pip install chatterbox-tts 'setuptools<81'   or a fast one: pip install kokoro-onnx",
          file=sys.stderr)
    return Voice("silent", voice.voice, voice.speed, voice.settings)


NOT_SOUND = {"check_model"}  # [voice] settings that don't change the recording, so changing them re-records nothing


def fingerprint(voice: Voice, line: Line) -> str:
    sound = {key: value for key, value in voice.settings.items() if key not in NOT_SOUND}
    data = json.dumps([3, voice.engine, voice.voice, voice.speed, sound, line.text], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()[:12]


def clip_path(work: Path, voice: Voice, line: Line) -> Path:
    return work / "voice" / f"{line.key}.{fingerprint(voice, line)}.wav"


def narrate(film: Film, voice: Voice, redo: set[str]) -> dict[str, Path]:
    """Every line's clip, rendering only what is missing (or named in `redo`). Returns {key: clip}."""
    lines = lines_of(film)
    folder = film.work / "voice"
    folder.mkdir(parents=True, exist_ok=True)
    clips = {line.key: clip_path(film.work, voice, line) for line in lines}
    # Recordings can change under the same text, so they are always taken afresh (it only costs a conversion).
    todo = [line for line in lines if line.key in redo or not clips[line.key].exists() or voice.engine == "files"]
    if todo:
        lines_word = f"{len(todo)} line{'s' * (len(todo) != 1)}"
        print(f"Timing {lines_word} at a calm reading pace (no voice)…" if voice.engine == "silent"
              else f"Narrating {lines_word} with {describe(voice)}…")
        with tempfile.TemporaryDirectory(prefix="cutaway-") as temp:
            raw = ENGINES[voice.engine](todo, voice, Path(temp), film.folder)
            for line in todo:
                # Written beside the cache and moved in whole, so an interrupted run never leaves half a clip that
                # a later run would take for a finished one.
                partial = folder / f"{line.key}.partial.wav"
                if voice.engine == "silent":
                    shutil.copyfile(raw[line.key], partial)
                else:
                    media.normalise(raw[line.key], partial)
                for old in folder.glob(f"{line.key}.*.wav"):
                    if old != partial:
                        old.unlink()
                os.replace(partial, clips[line.key])
                print(f"  ✓ {line.key} ({media.seconds(clips[line.key]):.1f} s)")
    return clips


def describe(voice: Voice) -> str:
    return voice.engine + (f" ({voice.voice})" if voice.voice else "")


# Engines ---------------------------------------------------------------------------------------------------------

def silent(lines: list[Line], voice: Voice, temp: Path, folder: Path) -> dict[str, Path]:
    out = {}
    for line in lines:
        path = temp / f"{line.key}.wav"
        media.silence(path, 0.4 + len(line.text.split()) / WORDS_PER_SECOND / voice.speed)
        out[line.key] = path
    return out


def files(lines: list[Line], voice: Voice, temp: Path, folder: Path) -> dict[str, Path]:
    recordings = local_path(folder, str(voice.settings.get("folder", "voice")))
    out = {}
    for line in lines:
        found = [recordings / f"{line.key}{ext}" for ext in RECORDING_EXTENSIONS
                 if (recordings / f"{line.key}{ext}").exists()]
        if not found:
            raise VoiceError(f"files: no recording for {line.key!r} in {recordings} (expected {line.key}.wav, "
                             ".mp3, …)")
        out[line.key] = found[0]
    return out


def command(lines: list[Line], voice: Voice, temp: Path, folder: Path) -> dict[str, Path]:
    template = voice.settings.get("command")
    if not isinstance(template, list) or not template:
        raise VoiceError('command: set command = ["program", "--out", "{out}", "{text}"] in [voice]')
    extension = str(voice.settings.get("extension", "wav")).lstrip(".")
    out = {}
    for line in lines:
        path = temp / f"{line.key}.{extension}"
        args = [part.replace("{text}", line.text).replace("{out}", str(path)).replace("{voice}", voice.voice)
                for part in template]
        done = subprocess.run(args, cwd=folder, capture_output=True, text=True, check=False)
        if done.returncode or not path.exists():
            raise VoiceError(f"command failed for {line.key!r} ({done.returncode}): {done.stderr.strip()[-400:]}")
        out[line.key] = path
    return out


def kokoro_model() -> tuple[Path, Path]:
    folder = CACHE / "kokoro"
    folder.mkdir(parents=True, exist_ok=True)
    for name, (url, digest) in KOKORO_FILES.items():
        path = folder / name
        if path.exists():
            continue
        print(f"  downloading the Kokoro voice model ({name}, once)…")
        download(url, path, digest)
    return folder / "kokoro-v1.0.onnx", folder / "voices-v1.0.bin"


def download(url: str, path: Path, digest: str) -> None:
    partial = path.with_suffix(path.suffix + ".part")
    sha = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=60) as reply, partial.open("wb") as out:
            while chunk := reply.read(1 << 20):
                sha.update(chunk)
                out.write(chunk)
    except OSError as error:
        partial.unlink(missing_ok=True)
        raise VoiceError(f"couldn't download {url}: {error}") from None
    if sha.hexdigest() != digest:
        partial.unlink()
        raise VoiceError(f"{url} didn't match its checksum; try again later")
    partial.replace(path)


def kokoro_voice(voice: Voice) -> tuple[str, float]:
    name = voice.voice or DEFAULT_PRESET
    if name in PRESETS:
        kokoro_name, pace = PRESETS[name]
        return kokoro_name, pace * voice.speed
    return name, voice.speed


def kokoro(lines: list[Line], voice: Voice, temp: Path, folder: Path) -> dict[str, Path]:
    if not installed("kokoro_onnx"):
        raise VoiceError("kokoro isn't installed: pip install kokoro-onnx")
    import numpy as np
    from kokoro_onnx import Kokoro

    model, voices = kokoro_model()
    if "kokoro" not in MODELS:
        MODELS["kokoro"] = Kokoro(str(model), str(voices))
    engine = MODELS["kokoro"]
    assert isinstance(engine, Kokoro)
    name, speed = kokoro_voice(voice)
    if name not in engine.get_voices():
        raise VoiceError(f"kokoro has no voice {name!r}. Ready-made: {', '.join(PRESETS)}; "
                         f"or one of Kokoro's own: {', '.join(sorted(engine.get_voices())[:12])}, …")
    language = str(voice.settings.get("language", "en-gb" if name.startswith("b") else "en-us"))
    out = {}
    for line in lines:
        samples, rate = engine.create(line.text, voice=name, speed=speed, lang=language)
        out[line.key] = write_wav(temp / f"{line.key}.wav", np.asarray(samples), rate)
    return out


def write_wav(path: Path, samples: object, rate: int) -> Path:
    import wave

    import numpy as np

    pcm = (np.clip(np.asarray(samples, dtype=np.float32).reshape(-1), -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes(pcm.tobytes())
    return path


def preset_clip(name: str) -> Path:
    resource = resources.files("cutaway").joinpath("assets", "voices", f"{name}.flac")
    with resources.as_file(resource) as path:
        return Path(path)


@contextlib.contextmanager
def quiet() -> Iterator[None]:
    """Model libraries print progress bars, deprecation notices and load messages that say nothing to someone
    making a video; errors still come through as exceptions."""
    os.environ.setdefault("TQDM_DISABLE", "1")
    sink = io.StringIO()
    with warnings.catch_warnings(), contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        warnings.simplefilter("ignore")
        yield


MODELS: dict[str, object] = {}  # loaded once per run: a retake shouldn't load a model again


def chatterbox(lines: list[Line], voice: Voice, temp: Path, folder: Path) -> dict[str, Path]:
    if not installed("chatterbox"):
        raise VoiceError("chatterbox isn't installed: pip install chatterbox-tts 'setuptools<81'")
    with quiet():
        import torch
        from chatterbox.tts import ChatterboxTTS

    name = voice.voice or DEFAULT_PRESET
    if name in PRESETS:
        reference = preset_clip(name)
    else:
        reference = local_path(folder, name)
        if not reference.is_file():
            raise VoiceError(f"chatterbox: {name!r} is neither a ready-made voice ({', '.join(PRESETS)}) nor an "
                             "audio file to copy the voice of")
    if "device" in voice.settings:
        device = str(voice.settings["device"])
    else:
        device = "cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu"
    if device == "cpu":
        print("  (no graphics card found: Chatterbox runs on the processor, which takes a few minutes a minute of "
              "narration. For drafts, engine = \"kokoro\" is ~100× faster.)")
    key = f"chatterbox:{device}"
    if key not in MODELS:
        print("  loading Chatterbox (a ~3 GB download the very first time only)…")
        with quiet():
            MODELS[key] = ChatterboxTTS.from_pretrained(device=device)
    model = MODELS[key]
    assert isinstance(model, ChatterboxTTS)
    exaggeration = float(str(voice.settings.get("exaggeration", 0.35)))  # calm, documentary delivery
    cfg_weight = float(str(voice.settings.get("cfg_weight", 0.5)))
    out = {}
    for line in lines:
        with quiet():
            wav = model.generate(line.text, audio_prompt_path=str(reference), exaggeration=exaggeration,
                                 cfg_weight=cfg_weight)
        path = write_wav(temp / f"{line.key}.wav", wav.squeeze(0).cpu().numpy(), model.sr)
        if voice.speed != 1.0:
            sped = temp / f"{line.key}.speed.wav"
            media.run(["-i", str(path), "-af", f"atempo={voice.speed}", str(sped)])
            path = sped
        out[line.key] = path
    return out


def api_key(variable: str, engine: str) -> str:
    key = os.environ.get(variable, "").strip()
    if not key:
        raise VoiceError(f"{engine}: set {variable} in your environment (it is read from there, never from "
                         "film.toml, so it can't end up in a repository)")
    return key


def base_url(voice: Voice, default: str, variable: str) -> str:
    """The API's address. Another one (a proxy, a compatible server) is allowed, but said out loud: the key from
    the environment goes wherever film.toml points."""
    url = str(voice.settings.get("base_url", default)).rstrip("/")
    if url != default:
        print(f"  note: sending {variable} to {url} (base_url in film.toml)", file=sys.stderr)
    return url


def post(url: str, headers: dict[str, str], body: dict[str, object], engine: str) -> bytes:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(request, timeout=120) as reply:
            return bytes(reply.read())
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:300]
        raise VoiceError(f"{engine} refused the request ({error.code}): {detail}") from None
    except OSError as error:
        raise VoiceError(f"{engine} couldn't be reached: {error}") from None


def openai(lines: list[Line], voice: Voice, temp: Path, folder: Path) -> dict[str, Path]:
    key = api_key("OPENAI_API_KEY", "openai")
    base = base_url(voice, "https://api.openai.com/v1", "OPENAI_API_KEY")
    out = {}
    for line in lines:
        body: dict[str, object] = {"model": str(voice.settings.get("model", "gpt-4o-mini-tts")), "input": line.text,
                                   "voice": voice.voice or "onyx", "response_format": "wav", "speed": voice.speed}
        if "instructions" in voice.settings:
            body["instructions"] = str(voice.settings["instructions"])
        path = temp / f"{line.key}.wav"
        path.write_bytes(post(f"{base}/audio/speech", {"Authorization": f"Bearer {key}"}, body, "openai"))
        out[line.key] = path
    return out


def elevenlabs(lines: list[Line], voice: Voice, temp: Path, folder: Path) -> dict[str, Path]:
    key = api_key("ELEVENLABS_API_KEY", "elevenlabs")
    if not voice.voice:
        raise VoiceError("elevenlabs: set voice to a voice id from your ElevenLabs voice library")
    base = base_url(voice, "https://api.elevenlabs.io/v1", "ELEVENLABS_API_KEY")
    out = {}
    for line in lines:
        body: dict[str, object] = {"text": line.text,
                                   "model_id": str(voice.settings.get("model", "eleven_multilingual_v2"))}
        if voice.speed != 1.0:
            body["voice_settings"] = {"speed": voice.speed}
        path = temp / f"{line.key}.mp3"
        path.write_bytes(post(f"{base}/text-to-speech/{voice.voice}?output_format=mp3_44100_128",
                              {"xi-api-key": key}, body, "elevenlabs"))
        out[line.key] = path
    return out


ENGINES: dict[str, Render] = {"silent": silent, "files": files, "command": command, "kokoro": kokoro,
                              "chatterbox": chatterbox, "openai": openai, "elevenlabs": elevenlabs}
NONDETERMINISTIC = {"chatterbox", "openai", "elevenlabs"}  # a second take of a line can come out differently


def check_engine(voice: Voice) -> None:
    """Fails early, before anything is rendered, when the engine can't work here."""
    needs = {"chatterbox": ("chatterbox", "chatterbox-tts 'setuptools<81'"), "kokoro": ("kokoro_onnx", "kokoro-onnx")}
    if voice.engine in needs and not installed(needs[voice.engine][0]):
        raise FilmError(f"[voice] engine {voice.engine} isn't installed: pip install {needs[voice.engine][1]}")
    if voice.engine == "openai":
        api_key("OPENAI_API_KEY", "openai")
    if voice.engine == "elevenlabs":
        api_key("ELEVENLABS_API_KEY", "elevenlabs")
