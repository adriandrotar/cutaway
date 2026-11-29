"""Remakes the ready-made voices' reference clips (src/cutaway/assets/voices/*.flac).

Chatterbox copies the voice of a short clip. These clips are Kokoro's own voices (Apache 2.0) reading the passage
below, so no real person's voice is involved and anyone can remake them:

    pip install -e '.[kokoro]' && python tools/make_voices.py
"""
import subprocess
import tempfile
from pathlib import Path

from cutaway import media, voices
from cutaway.film import Voice

PASSAGE = ("Every morning the harbour wakes before the town does. The boats go out in the half light, and by the "
           "time the cafés open, the first of them are already coming home, low in the water and in no hurry.")
OUT = Path(__file__).resolve().parent.parent / "src" / "cutaway" / "assets" / "voices"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name in voices.PRESETS:
        with tempfile.TemporaryDirectory() as temp:
            line = voices.Line(name, PASSAGE)
            raw = voices.kokoro([line], Voice("kokoro", name, 1.0, {}), Path(temp), Path(temp))[name]
            target = OUT / f"{name}.flac"
            subprocess.run([media.ffmpeg(), "-v", "error", "-y", "-i", str(raw), "-ar", "24000", "-ac", "1",
                            "-sample_fmt", "s16", str(target)], check=True)
            print(f"wrote {target.relative_to(OUT.parent.parent.parent.parent)} ({target.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
