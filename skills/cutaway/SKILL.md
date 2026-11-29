---
name: cutaway
description: Make a narrated video of a web page or web app with Cutaway (a demo, walkthrough or promo video, with voice and captions). Use when asked for a video of a site, a page or a local app.
---

Cutaway turns a short script, `film.toml`, into a narrated MP4 of a web page. Run `cutaway guide` and follow it:
look at the page, write the film, rehearse it until it passes, then make the video.

If `cutaway` isn't installed, ask before installing it:
`pip install "cutaway[kokoro,check] @ git+https://github.com/adriandrotar/cutaway"`, then
`python -m playwright install chromium`.
