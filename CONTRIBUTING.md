# Contributing

Cutaway is young, so the most useful thing you can do is use it on a real page and say what happened.

## Reporting a problem

Open an issue with the bug template. The things that make a problem fixable:

- the `film.toml` (or the smallest one that shows the problem), and the page if it's public;
- the command you ran and its full output, including any `!` warnings;
- for something that looks wrong rather than fails, the rehearsal's `sheet.jpg` (`cutaway rehearse FILM`);
- your OS, Python version and `cutaway voices`.

Pages behind a login or on a private network can't be reproduced from outside: a small local page that shows the
same thing is worth a lot.

## Changing the code

```sh
git clone https://github.com/adriandrotar/cutaway && cd cutaway
python -m venv .venv && .venv/bin/pip install -e ".[dev]" && .venv/bin/python -m playwright install chromium
.venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/pytest -q
```

All three must pass; CI runs them on macOS, Windows and Linux. Add a test for a bug you fix, and check it fails
without the fix. Keep changes small and focused, and match the style around them. For anything larger than a fix,
open an issue first to talk it through.

How it fits together: `film.py` reads film.toml, `timeline.py` works out when everything happens, `director.py`
turns that into what each frame shows, `browser.py` drives the page, `assets/clock.js` holds the page's time still
between frames, `assets/overlay.js` draws the cursor, captions and cards, `voices.py` and `check.py` narrate and
listen, `make.py` puts it together, and `draft.py` covers `look`, `rehearse` and `draft`.
