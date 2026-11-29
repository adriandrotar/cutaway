"""Sound and video with ffmpeg: narration made uniform, the music bed, the mix, and the final encode fed frame by
frame. Uses a bundled ffmpeg (imageio-ffmpeg) unless CUTAWAY_FFMPEG points at another."""
from __future__ import annotations

import contextlib
import os
import subprocess
import wave
from pathlib import Path

import imageio_ffmpeg

from cutaway.film import local_path

RATE = 48000


class MediaError(RuntimeError):
    """ffmpeg failed; the message carries its own explanation."""


def ffmpeg() -> str:
    return os.environ.get("CUTAWAY_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe()


def run(args: list[str]) -> None:
    done = subprocess.run([ffmpeg(), "-nostdin", "-v", "error", "-y", *args], capture_output=True, text=True,
                          check=False)
    if done.returncode:
        raise MediaError(f"ffmpeg failed: {done.stderr.strip()[-600:]}")


def seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as clip:
        frames: int = clip.getnframes()
        rate: int = clip.getframerate()
    return frames / rate


def normalise(source: Path, out: Path) -> None:
    """Any narration clip → 48 kHz mono WAV with the silence at either end trimmed, so the timing follows the words,
    not the engine's padding."""
    trim = "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.05"
    run(["-i", str(source), "-af", f"{trim},areverse,{trim},areverse", "-ar", str(RATE), "-ac", "1",
         "-c:a", "pcm_s16le", str(out)])


def silence(out: Path, length: float) -> None:
    with wave.open(str(out), "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(RATE)
        clip.writeframes(b"\0\0" * int(length * RATE))


def voice_track(clips: list[tuple[Path, float]], out: Path, length: float) -> None:
    """Every narration clip at its moment, levelled to the loudness online video expects (−16 LUFS)."""
    if not clips:
        silence(out, length)
        return
    inputs, chains = [], []
    for i, (clip, at) in enumerate(clips):
        inputs += ["-i", str(clip)]
        ms = int(at * 1000)
        chains.append(f"[{i}:a]aformat=sample_rates={RATE}:channel_layouts=mono,adelay={ms}:all=1[v{i}]")
    labels = "".join(f"[v{i}]" for i in range(len(clips)))
    graph = ";".join(chains) + (f";{labels}amix=inputs={len(clips)}:normalize=0,apad,atrim=0:{length:.3f},"
                                "loudnorm=I=-16:TP=-1.5:LRA=9[out]")
    run([*inputs, "-filter_complex", graph, "-map", "[out]", "-ar", str(RATE), "-ac", "1", str(out)])


def pad_expression() -> str:
    """An ambient pad: A minor and F major 7 chords crossfading every 24 s, each channel shimmering at its own rate.
    Synthesised, so there is nothing to license."""
    a = ("(sin(2*PI*110*t)+0.6*sin(2*PI*110.4*t)+0.7*sin(2*PI*164.81*t)+0.55*sin(2*PI*220*t)"
         "+0.4*sin(2*PI*261.63*t)+0.3*sin(2*PI*329.63*t))")
    b = ("(sin(2*PI*87.31*t)+0.6*sin(2*PI*87.6*t)+0.7*sin(2*PI*130.81*t)+0.55*sin(2*PI*174.61*t)"
         "+0.4*sin(2*PI*220*t)+0.3*sin(2*PI*329.63*t))")
    w = "(0.5+0.5*cos(2*PI*t/24))"
    chord = f"0.07*({w}*{a}+(1-{w})*{b})"
    return f"{chord}*(0.8+0.2*sin(2*PI*0.11*t))|{chord}*(0.8+0.2*sin(2*PI*0.13*t+1))"


def music(choice: str, folder: Path, out: Path, length: float) -> bool:
    """The music bed, faded in and out; False when the film has none."""
    if choice == "none":
        return False
    fades = f"afade=t=in:d=2.5,afade=t=out:st={max(0.0, length - 4):.2f}:d=4"
    if choice == "ambient":
        run(["-f", "lavfi", "-i", f"aevalsrc='{pad_expression()}':s={RATE}:d={length:.3f}",
             "-af", f"lowpass=f=1400,aecho=0.8:0.7:120|260:0.35|0.25,{fades}", str(out)])
    else:
        run(["-stream_loop", "-1", "-i", str(local_path(folder, choice)), "-t", f"{length:.3f}",
             "-af", f"loudnorm=I=-24,{fades}", "-ar", str(RATE), "-ac", "2", str(out)])
    return True


def mix(voice: Path, bed: Path | None, out: Path) -> None:
    """Narration over the music, the music ducking under each line."""
    if bed is None:
        run(["-i", str(voice), "-ac", "2", "-c:a", "pcm_s16le", str(out)])
        return
    graph = ("[1:a]volume=1.5[m];[0:a]aformat=channel_layouts=stereo,asplit=2[vo][sc];"
             "[m][sc]sidechaincompress=threshold=0.03:ratio=4:attack=40:release=600[md];"
             "[md][vo]amix=inputs=2:normalize=0,alimiter=limit=0.89[a]")
    run(["-i", str(voice), "-i", str(bed), "-filter_complex", graph, "-map", "[a]", "-c:a", "pcm_s16le", str(out)])


class Encoder:
    """Takes JPEG frames one by one and writes the finished MP4 with the sound."""

    def __init__(self, out: Path, fps: int, audio: Path, length: float, fade_out: bool) -> None:
        self.out = out
        fade = f",fade=t=out:st={max(0.0, length - 0.8):.3f}:d=0.8" if fade_out else ""
        self.process = subprocess.Popen(
            [ffmpeg(), "-nostdin", "-v", "error", "-y", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(fps),
             "-i", "-", "-i", str(audio), "-map", "0:v", "-map", "1:a",
             # Screenshots are full-range sRGB; video players expect BT.709 in TV range, said so in the file.
             "-vf", ("scale=trunc(iw/2)*2:trunc(ih/2)*2:flags=lanczos+accurate_rnd:in_range=pc:out_range=tv:"
                     f"out_color_matrix=bt709,format=yuv420p,setparams=range=tv:colorspace=bt709:color_primaries=bt709:"
                     f"color_trc=bt709{fade}"),
             "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
             "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-tune", "animation", "-c:a", "aac", "-b:a",
             "192k", "-t", f"{length:.3f}", "-movflags", "+faststart", str(out)],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def add(self, jpeg: bytes) -> None:
        assert self.process.stdin is not None
        try:
            self.process.stdin.write(jpeg)
        except BrokenPipeError:
            self.finish()

    def finish(self) -> None:
        assert self.process.stdin is not None
        if not self.process.stdin.closed:
            with contextlib.suppress(BrokenPipeError):  # ffmpeg already stopped: its own message says why
                self.process.stdin.close()
        error = self.process.stderr.read().decode(errors="replace") if self.process.stderr else ""
        if self.process.wait():
            raise MediaError(f"ffmpeg failed while encoding {self.out.name}: {error.strip()[-600:]}")

    def abort(self) -> None:
        self.process.kill()
        self.process.wait()
        self.out.unlink(missing_ok=True)


def gif(video: Path, out: Path) -> None:
    """A silent, looping preview for a README: 960 px wide, 12 frames a second, its own palette."""
    run(["-i", str(video), "-vf", "fps=12,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=160[p];"
         "[b][p]paletteuse=dither=sierra2_4a", "-loop", "0", str(out)])


def poster(video: Path, at: float, out: Path) -> None:
    run(["-ss", f"{at:.2f}", "-i", str(video), "-frames:v", "1", "-q:v", "2", str(out)])


def stills(video: Path, times: list[float], fps: int, columns: int, out: Path) -> None:
    """Stills at the given moments on one image, in rows of `columns`, read left to right and top to bottom."""
    frames = "+".join(f"eq(n\\,{round(t * fps)})" for t in times)
    rows = -(-len(times) // columns)
    run(["-i", str(video), "-vf", f"select='{frames}',scale=480:-2,tile={columns}x{rows}:padding=6:color=white",
         "-fps_mode", "passthrough", "-frames:v", "1", "-q:v", "3", str(out)])
