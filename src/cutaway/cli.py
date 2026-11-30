"""cutaway: narrated videos of web pages, written as a script.

  cutaway new NAME              start a film: NAME/film.toml and a page to film
  cutaway draft NAME --url URL  have a language model write NAME/film.toml for a page, rehearsed so it runs
  cutaway guide                 how to write a film: for you, or for your AI assistant to follow
  cutaway look URL              a page's elements and selectors, and a screenshot, to write a film from
  cutaway rehearse FILM         run FILM silently at draft size: proof every action works, and stills to check
  cutaway make FILM             narrate, check, record and render FILM (a film.toml or its folder)
  cutaway preview FILM          play FILM live in a browser window, with sound
  cutaway narrate FILM          narrate only (--redo KEY… retakes those lines; --redo all, every line)
  cutaway check FILM            listen to the narration for dropped words
  cutaway voices                the voice engines, and which are installed here
"""
from __future__ import annotations

import argparse
import shutil
import sys
from importlib import resources
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from cutaway import __version__, check, voices
from cutaway.browser import BrowserError
from cutaway.director import ActionError
from cutaway.draft import DraftError, draft, look, pick, rehearsal_voice, rehearse, report
from cutaway.film import FilmError, load, parse, slug
from cutaway.make import CheckFailed, Options, listen, make, narration, preview
from cutaway.media import MediaError


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="cutaway", description="Narrated videos of web pages, written as a script.",
                                   formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    root.add_argument("--version", action="version", version=f"cutaway {__version__}")
    steps = root.add_subparsers(dest="step", required=True, metavar="STEP")

    new = steps.add_parser("new", help="start a film from a working example")
    new.add_argument("name", type=Path)

    write = steps.add_parser("draft", help="have a language model write a film for a page")
    write.add_argument("name", type=Path, help="the film's folder")
    write.add_argument("--url", required=True, help="the page: an address, or a file in the film's folder")
    write.add_argument("--about", default="", help='what the video should show ("how to add a habit")')
    write.add_argument("--provider", default="auto", choices=("auto", "anthropic", "openai"),
                       help="who writes it (auto: Claude if its SDK, anthropic, is installed, else OpenAI-compatible)")
    write.add_argument("--model", default="", help="the model (default for Claude: claude-opus-5-5)")
    write.add_argument("--base-url", default="", help="an OpenAI-compatible server, e.g. http://localhost:11434/v1")
    write.add_argument("--force", action="store_true", help="replace an existing film.toml")

    steps.add_parser("guide", help="how to write a film (for you, or your AI assistant)")
    see = steps.add_parser("look", help="a page's elements and selectors, and a screenshot")
    see.add_argument("url", help="an address, or a page file in --folder")
    see.add_argument("--folder", type=Path, default=Path("."), help="the film's folder (default: here)")
    see.add_argument("--size", default="1280x720", help="the window the page is laid out in")
    see.add_argument("--check", action="append", default=[], metavar="SELECTOR",
                     help="also say what this selector matches (repeat for more)")

    film = argparse.ArgumentParser(add_help=False)
    film.add_argument("film", type=Path, nargs="?", default=Path("."), help="film.toml, or the folder holding it")

    mk = steps.add_parser("make", parents=[film], help="make the video")
    mk.add_argument("--draft", action="store_true", help="half size, 15 frames a second: fast, for checking")
    mk.add_argument("--gif", action="store_true", help="also a silent looping GIF (for a README)")
    mk.add_argument("--poster", action="store_true", help="also a still from the first scene (JPEG)")
    mk.add_argument("--no-check", action="store_true", help="don't listen to the narration for dropped words")
    mk.add_argument("--out", type=Path, help="folder for the video (default: beside film.toml)")

    steps.add_parser("preview", parents=[film], help="play the film live in a browser window")
    narrate = steps.add_parser("narrate", parents=[film], help="narrate the script")
    narrate.add_argument("--redo", nargs="+", default=[], metavar="KEY", help="scene ids to retake, or all")
    steps.add_parser("check", parents=[film], help="listen to the narration for dropped words")
    steps.add_parser("rehearse", parents=[film], help="run the film silently, to prove every action works")
    steps.add_parser("voices", help="voice engines and ready-made voices")
    return root


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a Windows pipe can't encode ✓; never crash over a tick mark
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parser().parse_args(argv)
    try:
        return run(args)
    except (FilmError, ActionError, BrowserError, voices.VoiceError, MediaError, CheckFailed, DraftError) as error:
        print(f"✗ {error}", file=sys.stderr)
        return 1
    except PlaywrightError as error:  # something on the page the browser couldn't do: one line, not a traceback
        message = str(error).splitlines()[0] if str(error) else type(error).__name__
        print(f"✗ the browser stopped: {message}\n  (if it happens again on this page, please report it: "
              "https://github.com/adriandrotar/cutaway/issues)", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130


def run(args: argparse.Namespace) -> int:
    if args.step == "new":
        return new(args.name)
    if args.step == "voices":
        return list_voices()
    if args.step == "guide":
        print(resources.files("cutaway").joinpath("assets", "guide.md").read_text(encoding="utf-8"))
        return 0
    if args.step == "look":
        folder = args.folder.resolve()
        base = parse({"url": args.url, "size": args.size, "scene": [{"say": "A placeholder."}]}, folder)
        print(report(base, look(base, args.check), folder / ".cutaway" / "look"))
        return 0
    if args.step == "draft":
        toml, video = draft(args.name, args.url, args.about, pick(args.provider, args.model, args.base_url),
                            args.force)
        print(f"✓ Wrote {toml}\n  Its silent rehearsal: {video}\n  Edit the lines, then: cutaway preview {args.name}"
              f"  or  cutaway make {args.name}")
        return 0
    film = load(args.film)
    if args.step == "make":
        make(film, Options(draft=args.draft, gif=args.gif, poster=args.poster, check=not args.no_check,
                           out=(args.out or film.folder).resolve()))
    elif args.step == "rehearse":
        video = rehearse(film, rehearsal_voice(film))
        print(f"✓ Rehearsed: every action ran. Video: {video}")
    elif args.step == "preview":
        preview(film)
    elif args.step == "narrate":
        keys = {line.key for line in voices.lines_of(film)}
        redo = keys if args.redo == ["all"] else set(args.redo)
        if redo - keys:
            raise FilmError(f"no such scene: {', '.join(sorted(redo - keys))} (scenes: {', '.join(sorted(keys))})")
        narration(film, redo)
    elif args.step == "check":
        if not check.available():
            raise FilmError("checking needs Whisper: pip install faster-whisper")
        voice, clips = narration(film, set())
        if voice.engine == "silent":
            print("Nothing to check: the narration is silent.")
            return 0
        listen(film, voice, clips, str(film.voice.settings.get("check_model", check.DEFAULT_MODEL)))
    return 0


def new(target: Path) -> int:
    if target.exists() and any(target.iterdir()):
        raise FilmError(f"{target} already exists and isn't empty")
    template = resources.files("cutaway").joinpath("assets", "starter")
    target.mkdir(parents=True, exist_ok=True)
    for item in template.iterdir():
        if item.is_file():
            with resources.as_file(item) as source:
                shutil.copyfile(source, target / item.name)
    toml = target / "film.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace('name = "starter"', f'name = "{slug(target.name)}"'),
                    encoding="utf-8")
    print(f"✓ Created {target}/film.toml and the page it films ({target}/page.html).\n"
          f"  Watch it live:  cutaway preview {target}\n  Make the video: cutaway make {target}")
    return 0


def list_voices() -> int:
    rows = [
        ("chatterbox", "chatterbox", "natural; copies any short voice clip",
         "pip install chatterbox-tts 'setuptools<81'"),
        ("kokoro", "kokoro_onnx", "fast, clear; ~100× faster", "pip install kokoro-onnx"),
        ("openai", None, "cloud; needs OPENAI_API_KEY", ""),
        ("elevenlabs", None, "cloud; needs ELEVENLABS_API_KEY", ""),
        ("command", None, "any program that writes an audio file", ""),
        ("files", None, "your own recordings, one per scene", ""),
        ("silent", None, "no voice; timing from the script", ""),
    ]
    print("Voice engines ([voice] engine = …):\n")
    for name, module, about, install in rows:
        ready = "✓" if module is None or voices.installed(module) else "·"
        print(f"  {ready} {name:<11} {about}" + (f"  ({install})" if ready == "·" and install else ""))
    print("\nReady-made voices for chatterbox and kokoro ([voice] voice = …):\n")
    for name in voices.PRESETS:
        print(f"    {name}" + ("  (default)" if name == voices.DEFAULT_PRESET else ""))
    listening = "✓ installed" if check.available() else "pip install faster-whisper"
    print(f"\nListening check: {listening}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
