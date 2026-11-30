# Making a film with Cutaway

You are helping someone make a narrated video of a web page with Cutaway. A film is one small file,
`film.toml`: what a narrator says, scene by scene, and what happens on the page while it is said. Cutaway
records it in a real browser, frame by frame, times each scene by its spoken line, and renders an MP4 with
captions. Work in this order, and don't skip the rehearsal.

## 1. Look at the page

    cutaway look URL --folder FILM_FOLDER

URL is an address (a local dev server is fine, but it must be running) or a page file inside FILM_FOLDER. It
prints the page's elements, each with a selector that finds exactly that element and how far down the page it
sits, in screens (0 = the first screen, 1.5 = halfway down the second), and the page's text. It saves a
screenshot: open it and look. Prefer selectors from this list (the full map is in
`.cutaway/look/page.json`). Any CSS selector works; to try one of your own, add `--check "SELECTOR"` (repeat it
for more) and `look` says what it matches and where.

If the person hasn't said what the video should show, decide from the page what it is for, and say what you
chose.

## 2. Write FILM_FOLDER/film.toml

```toml
title = "Name"                 # title card: the product's name (leave out for none)
subtitle = "A few words"
url = "http://localhost:3000"  # the same URL you looked at
size = "1280x720"              # the window the page is laid out in (default)

[voice]
voice = "british-man"          # british-woman, american-man, american-woman

[[scene]]
id = "intro"                   # lowercase letters, digits, dashes; unique; not "end"
say = "What the narrator says while this scene plays."
do = [{ highlight = "#hero" }]

[[scene]]
id = "search"
say = "Type what you're after, and the results appear as you go."
do = [{ type = "red shoes", into = "#q" }, { press = "Enter" }, { scroll = "#results", align = "top" }]

[end]                          # optional end card
text = "example.com"
say = "A short closing line."
```

Actions run one after another while the line is spoken:

| Action | Does | Takes about |
|---|---|---|
| `{ click = "SEL" }` | moves the cursor there and clicks | 1 s |
| `{ hover = "SEL" }` | moves the cursor there | 0.8 s |
| `{ type = "text", into = "SEL" }` | clicks the field and types | 1 s + 14 characters a second |
| `{ press = "Enter" }` | a key: `"Tab"`, `"Escape"`, `"ArrowDown"`, `"ControlOrMeta+A"` (Ctrl, or Cmd on a Mac) | 0.4 s |
| `{ scroll = "SEL" }` | scrolls it into view, centred (`align = "top"`: to the top); also `"top"`, `"bottom"` | 1.2 s |
| `{ zoom = "SEL" }` | the camera moves in to frame it; `{ zoom = "out" }` goes back | 1.1 s |
| `{ highlight = "SEL" }` | dims everything else until the scene ends; `{ highlight = "off" }` | 0.5 s |
| `{ wait = 1.5 }` | waits | |
| `{ goto = "/settings" }` | opens another page of the same site | 0.6 s |

Any action can take `at = 2.0`, seconds after the line starts, to land it on a word, and `for = 3` to last at least
that long (a long scroll reads better slower).

A cookie banner, newsletter pop-up or "accept" bar on a real site: deal with it off camera, before the first frame,
with `before = [...]` at the top of film.toml (click, type, press, hover, scroll, wait and goto). For cookies, refuse
the optional ones (the "reject" button `look` lists), and add a second click if the site then shows a confirmation:

```toml
before = [{ click = "button[data-reject-cookies=\"true\"]" }, { click = "button[data-hide-cookie-banner=\"true\"]" }]
```

What makes a good film:
- 4 to 7 scenes telling one story: what it is, what you do with it, why it's worth it. Show, don't list.
- Each line is one or two short sentences, 10 to 25 words. It's spoken at about 2.5 words a second, and the
  scene's actions should fit in that time.
- Write for the ear: plain, warm, like showing a friend, never like an advert. No symbols, URLs, quotation marks
  or abbreviations a voice would stumble on. Describe only what the page really shows; invent nothing.
- An element has to be on screen to be clicked, hovered, typed into, zoomed or highlighted. Anything from 0 to
  0.8 screens down is on the first screen; scroll to anything further down first. Keep track of where each scene
  leaves the page: clicking a link to `#something` scrolls too, putting that element at the top of the screen,
  so a tall section below it may need a centred scroll of its own.
- Zoom only on small things worth seeing up close (a button, a line of text, a chart), never on something that
  already fills much of the screen: Cutaway warns when a zoom barely moves in. Highlight bigger things instead.
- While zoomed in, only what's inside the zoom is on screen: zoom out before acting on anything outside it.
  Zoom out again within the same scene.
- Scroll to a block that fits the screen centred (the default). `align = "top"` is for a heading you want at
  the top; on a tall block it hides the bottom part.
- Captions sit over the bottom sixth of the frame. Keep what a line talks about above that, or set
  `captions = false` at the top of the film (an .srt is written either way).
- The end card's `say` is a full sentence, not two or three words; it is the last thing heard.
- Never do anything with real effects on a live site: no buying, deleting, sending, signing in or out,
  submitting real forms, or links that leave the site. Use a local or test copy for anything like that.

## 3. Rehearse it, and fix it until it passes

    cutaway rehearse FILM_FOLDER

This records the whole film at draft size, running every action as the real render will. It narrates with the
real voice when a local one is installed, so its timing is the final video's. Narration is kept: a rehearsal
after an edit only narrates the lines you changed, and `make` reuses it all;
otherwise it times the lines at a calm reading pace, and the real voice will be quicker. If an action fails, it
stops with the scene, the time and the reason: fix film.toml and rehearse again. When it passes, open the sheet
of stills it saves (`sheet.jpg`: each scene's start, middle and end, one scene a row) and check the film looks
right: things on screen when they're talked about, nothing cut in half or hidden under a caption, zooms that
frame what they should. Read any `!` warnings too: a zoom that barely moves in, something that reaches down under
the captions, or a scroll too fast to follow. A failure to rehearse is never a reason to drop the
rehearsal.

## 4. Make the video

    cutaway make FILM_FOLDER

This narrates each line with the best voice installed (`cutaway voices` shows them), listens back to check no
word was dropped, and writes `FILM_FOLDER/NAME.mp4` and `NAME.srt` (NAME is the folder's name, or
`name = "..."` at the top of film.toml). It takes a few minutes, longer the first time (the voice and listening
models download once, a few GB): if your commands time out, run it in the background and wait for it. Add `--gif` for a looping GIF for a README.
If the check reports a line missing words, retake it (`cutaway narrate FILM_FOLDER --redo SCENE_ID`) or reword it
(names are the usual trouble). With no voice installed the film is silent: say so, and that
`pip install kokoro-onnx` (fast) or `pip install chatterbox-tts` (most natural) adds one.

Tell the person where the video is, what the film shows, and which lines they might want to reword.
