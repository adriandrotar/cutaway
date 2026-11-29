"""Listens to the narration: each line is transcribed back (Whisper, locally) and compared with the script, because
voice models sometimes drop, repeat or slur a word, and nobody wants to find that out from a viewer."""
from __future__ import annotations

import difflib
import importlib.util
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from cutaway import media

ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
        "seventeen eighteen nineteen").split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
DEFAULT_MODEL = "small.en"


@dataclass(frozen=True)
class Result:
    key: str
    heard: str
    missing: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.missing


def available() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def number_word(n: int) -> str:
    """0-99 as one word, the way a hyphenated script word normalises (64 → sixtyfour); whole hundreds likewise."""
    if n == 100:
        return "hundred"
    if 100 < n < 1000 and n % 100 == 0:
        return ONES[n // 100] + "hundred"
    if n < 20:
        return ONES[n]
    return TENS[n // 10] + (ONES[n % 10] if n % 10 else "")


def spoken_as_word(token: str) -> bool:
    return token.isdigit() and (int(token) <= 100 or (int(token) % 100 == 0 and int(token) < 1000))


def words(text: str) -> list[str]:
    plain = text.lower().replace("-", "").replace("’", "").replace("'", "")  # it's and its sound the same
    plain = re.sub(r"(\d+)\s*[x×]\s*(\d+)", r"\1 by \2", plain)  # "8x8" is said "eight by eight"
    plain = re.sub(r"(\d),(\d{3})", r"\1\2", plain)  # 1,000 → 1000
    return [number_word(int(w)) if spoken_as_word(w) else w for w in re.findall(r"[a-z0-9]+", plain)]


def close(a: str, b: str) -> bool:
    """Heard well enough: the same word, or a long name spelled a little differently (Tessera / Tesera)."""
    return a == b or (min(len(a), len(b)) >= 5 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8)


def missing_words(script: str, heard: str) -> tuple[str, ...]:
    """Script words the transcript doesn't contain, in order and counting repeats. Two script words heard as one
    ("Rift Coach" → "RiftCoach") count as present."""
    pool = words(heard)
    expected = words(script)
    gone = []
    i = 0
    while i < len(expected):
        word = expected[i]
        joined = word + expected[i + 1] if i + 1 < len(expected) else ""
        match = next((h for h in pool if close(word, h)), None)
        if match is not None:
            pool.remove(match)
        elif joined and joined in pool:
            pool.remove(joined)
            i += 1
        else:
            gone.append(word)
        i += 1
    return tuple(gone)


def names(text: str) -> str:
    """Capitalised words that aren't starting a sentence: product names, to help the transcriber spell them."""
    found = re.findall(r"(?<![.!?]\s)(?<!^)\b([A-Z][a-zA-Z0-9]+)", text)
    return " ".join(dict.fromkeys(found))


def samples(clip: Path) -> object:
    """A clip as 16 kHz mono floats, as Whisper takes it (decoded here, so Whisper's own decoder isn't needed)."""
    import numpy as np

    done = subprocess.run([media.ffmpeg(), "-nostdin", "-v", "error", "-i", str(clip), "-ar", "16000", "-ac", "1",
                           "-f", "s16le", "-"], capture_output=True, check=True)
    return np.frombuffer(done.stdout, dtype="<i2").astype(np.float32) / 32768


MODELS: dict[str, object] = {}


def hotwords(script: dict[str, str], title: str) -> str:
    """The names the transcriber should expect: the film's title (the product, often the first word of a line, where
    it can't be told from any other capitalised word) and the script's capitalised words mid-sentence."""
    found = " ".join([title] + [names(text) for text in script.values()])
    return " ".join(dict.fromkeys(re.findall(r"[A-Za-z0-9]+", found)))


def listen(clips: dict[str, Path], script: dict[str, str], model_name: str, title: str) -> list[Result]:
    import logging

    import ctranslate2
    from faster_whisper import WhisperModel

    ctranslate2.set_log_level(logging.ERROR)
    print(f"Checking the narration (Whisper {model_name})…")
    if model_name not in MODELS:
        MODELS[model_name] = WhisperModel(model_name, device="auto", compute_type="int8")
    model = MODELS[model_name]
    assert isinstance(model, WhisperModel)
    # The whole film's names, not just the line's: "your streak grows" is about the product called Streak.
    expected = hotwords(script, title)
    results = []
    for key, clip in clips.items():
        segments, _ = model.transcribe(samples(clip), language="en", beam_size=5, vad_filter=False,
                                       hotwords=expected or None, condition_on_previous_text=False)
        heard = " ".join(segment.text.strip() for segment in segments)
        results.append(Result(key, heard, missing_words(script[key], heard)))
    return results
