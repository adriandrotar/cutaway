"""The steps that turn a film.toml into a video: narrate, check, time, mix, record and encode; and the live preview."""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from cutaway import check, media, voices
from cutaway.browser import film_url, open_page
from cutaway.director import Director
from cutaway.film import Film, Voice
from cutaway.timeline import END_KEY, Plan, plan, srt

DRAFT_FPS = 15
RETRIES = 2  # extra takes of a line the check finds words missing from (for engines whose takes differ)


class CheckFailed(RuntimeError):
    """Some lines still miss words after the retries."""


@dataclass(frozen=True)
class Options:
    draft: bool
    gif: bool
    poster: bool
    check: bool
    out: Path


def narration(film: Film, redo: set[str]) -> tuple[Voice, dict[str, Path]]:
    voice = voices.resolve(film.voice)
    voices.check_engine(voice)
    return voice, voices.narrate(film, voice, redo)


def listen(film: Film, voice: Voice, clips: dict[str, Path], model: str) -> dict[str, Path]:
    """Checks every line not checked before; retakes failing lines where a retake can differ. Returns the final
    clips; raises CheckFailed if words are still missing."""
    script = {line.key: line.text for line in voices.lines_of(film)}
    passed_file = film.work / "checked.json"
    passed: set[str] = set(json.loads(passed_file.read_text())) if passed_file.exists() else set()
    todo = {key: clip for key, clip in clips.items() if heard_key(clip, model, script[key]) not in passed}
    if not todo:
        print("✓ Narration checked (no line changed since)")
        return clips
    for attempt in range(RETRIES + 1):
        results = check.listen(todo, script, model, film.title)
        for result in results:
            if result.ok:
                passed.add(heard_key(todo[result.key], model, script[result.key]))
                print(f"  ✓ {result.key}")
            else:
                print(f"  ✗ {result.key}: missing “{' '.join(result.missing)}” (heard: “{result.heard}”)")
        passed_file.write_text(json.dumps(sorted(passed), indent=1))
        failing = {r.key for r in results if not r.ok}
        if not failing:
            return clips
        if voice.engine not in voices.NONDETERMINISTIC or attempt == RETRIES:
            break
        print(f"Retaking {len(failing)} line{'s' * (len(failing) != 1)}…")
        clips = voices.narrate(film, voice, failing)
        todo = {key: clips[key] for key in failing}
    raise CheckFailed(
        f"words are missing from: {', '.join(sorted(failing))}. Retake them with `cutaway narrate FILM --redo "
        f"{' '.join(sorted(failing))}`, reword the line (names are the usual trouble), or render anyway with "
        "--no-check.")


def heard_key(clip: Path, model: str, text: str) -> str:
    """What a passed check is remembered by: the sound and the words it was checked against, so a re-recorded take,
    or a line whose words changed while its recording didn't (your own recordings), is listened to again."""
    sound = hashlib.sha256(clip.read_bytes()).hexdigest()[:16]
    words = hashlib.sha256(text.encode()).hexdigest()[:8]
    return f"{sound}:{words}:{model}"


def timing(film: Film, clips: dict[str, Path]) -> Plan:
    lengths = {key: media.seconds(clip) for key, clip in clips.items()}
    return plan(film, lengths)


def soundtrack(film: Film, the_plan: Plan, clips: dict[str, Path]) -> Path:
    work = film.work
    placed = [(clips[s.scene.id], s.voice_at) for s in the_plan.scenes]
    if the_plan.end_voice_at is not None:
        placed.append((clips[END_KEY], the_plan.end_voice_at))
    voice_track, bed, mixed = work / "voice.wav", work / "music.wav", work / "mix.wav"
    media.voice_track(placed, voice_track, the_plan.total)
    has_music = media.music(film.music, film.folder, bed, the_plan.total)
    media.mix(voice_track, bed if has_music else None, mixed)
    return mixed


def make(film: Film, options: Options) -> Path:
    started = time.monotonic()
    voice, clips = narration(film, set())
    if options.check and voice.engine != "silent":
        if check.available():
            clips = listen(film, voice, clips, str(film.voice.settings.get("check_model", check.DEFAULT_MODEL)))
        else:
            print("Tip: pip install faster-whisper and every line is listened back for dropped words.")
    if options.draft:
        film = replace(film, fps=DRAFT_FPS)
    the_plan = timing(film, clips)
    audio = soundtrack(film, the_plan, clips)
    options.out.mkdir(parents=True, exist_ok=True)
    name = f"{film.name}-draft" if options.draft else film.name  # a draft never replaces the final's files
    video = options.out / f"{name}.mp4"
    record(film, the_plan, audio, video, 0.5 if options.draft else 1.0)
    (options.out / f"{name}.srt").write_text(srt(the_plan.cues), encoding="utf-8")
    made = [video, options.out / f"{name}.srt"]
    if options.gif:
        media.gif(video, options.out / f"{name}.gif")
        made.append(options.out / f"{name}.gif")
    if options.poster:
        first = the_plan.scenes[0]
        media.poster(video, first.start + min(first.length / 2, 2.0), options.out / f"{name}.jpg")
        made.append(options.out / f"{name}.jpg")
    minutes, seconds = divmod(int(time.monotonic() - started), 60)
    print(f"✓ {the_plan.total:.1f} s film in {minutes}m{seconds:02d}s:")
    for path in made:
        print(f"  {path}")
    return video


def record(film: Film, the_plan: Plan, audio: Path, video: Path, size: float) -> None:
    frames = math.ceil(the_plan.total * film.fps)
    step = 1000 / film.fps
    fade_out = not (film.end_text or film.end_say)
    with film_url(film) as url, open_page(film, url, recording=True) as (page, screen):
        director = Director(film, the_plan, screen.width, screen.height)
        encoder = media.Encoder(video, film.fps, audio, the_plan.total, fade_out)
        quality = 90 if screen.scale * size > 1 else 92
        began = time.monotonic()
        try:
            for i in range(frames):
                t = i / film.fps
                director.advance(t, page)
                state = director.frame(t)
                page.follow(state)
                page_x, page_y = page.frame(state, step if i else 0.0)
                camera = state["camera"]
                assert isinstance(camera, list)
                x, y, w, h = (float(v) for v in camera)
                encoder.add(page.capture((page_x + x, page_y + y, w, h), screen.width / w * size, quality))
                progress(i, frames, film.fps, the_plan.total, time.monotonic() - began)
            print()
            encoder.finish()
        except BaseException:
            print()
            encoder.abort()
            raise


def progress(frame: int, frames: int, fps: int, total: float, spent: float) -> None:
    """One updating line in a terminal; a line every ten seconds of film in a log."""
    t = frame / fps
    live = sys.stdout.isatty()
    if frame % (fps if live else fps * 10) and frame != frames - 1:
        return
    pace = spent / max(t, 1 / fps)
    line = f"Recording {t:5.1f} / {total:.1f} s  ({pace:.1f}× real time)"
    print(f"\r{line}  " if live else line, end="" if live else "\n", flush=True)


SOUND = """t => { if (window.__cutawayAudio) return;
  const a = window.__cutawayAudio = new Audio('/__cutaway__/mix.wav');
  a.addEventListener('loadedmetadata', () => { a.currentTime = t; }, { once: true });
  a.play().catch(() => {}); }"""


def preview(film: Film) -> None:
    """Plays the film live in a browser window, with its sound: for working on timing and actions without
    recording. The camera's zoom shows as a frame rather than a crop."""
    voice, clips = narration(film, set())
    the_plan = timing(film, clips)
    audio = soundtrack(film, the_plan, clips)
    body = audio.read_bytes()
    with film_url(film) as url, open_page(film, url, recording=False) as (page, screen):
        page.page.route("**/__cutaway__/mix.wav", lambda route: route.fulfill(body=body, content_type="audio/wav"))
        director = Director(film, the_plan, screen.width, screen.height)
        began, heard_at = time.monotonic(), -1.0
        while (t := time.monotonic() - began) < the_plan.total:
            if t - heard_at >= 0.5:  # a page that navigated has dropped the sound: start it again where the film is
                heard_at = t
                with contextlib.suppress(PlaywrightError):  # mid-navigation; the next check catches up
                    page.page.evaluate(SOUND, t)
            director.advance(t, page)
            state = director.frame(t)
            page.follow(state)
            page.frame(state, 0.0)
            page.page.wait_for_timeout(max(0.0, 1000 / 30 - (time.monotonic() - began - t) * 1000))
        print("✓ Preview finished")


def fail(message: str) -> int:
    print(f"✗ {message}", file=sys.stderr)
    return 1
