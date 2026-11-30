// Cutaway's clock: the page's time stands still and moves forward only when the recorder asks, one frame at a
// time, so every frame is drawn exactly when it should be, however long it takes to capture. Covers timers,
// requestAnimationFrame, Date, performance.now(), CSS animations and transitions and element.animate() (through the
// Web Animations API) and <video>, and seeds Math.random. Runs before any of the page's own scripts.
(() => {
  if (window.__cutawayClock || window !== window.top) return; // frames inside the page keep real time
  const RealDate = Date, origin = RealDate.now();
  const realSetTimeout = window.setTimeout.bind(window), realClearTimeout = window.clearTimeout.bind(window);
  const MAX_TIMERS_PER_TICK = 10000; // a page that reschedules a 0 ms timer forever must not hang the recording
  const SEEK_WAIT = 150; // ms a video gets to show a seeked frame; one that can't is left alone from then on
  let now = 0, nextId = 1, driving = false;
  const timers = new Map();
  let frames = new Map();
  const started = new WeakMap(); // animation → the page time it started at
  const heldByPage = new WeakSet(); // animations and videos the page itself paused: left alone
  const videoTimes = new WeakMap(), stuckVideos = new WeakSet();

  // A seeded Math.random: the same film renders the same way every time (crypto.getRandomValues is untouched).
  let seed = 0x2f6b1d3a;
  Math.random = () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let r = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    r = (r + Math.imul(r ^ (r >>> 7), 61 | r)) ^ r;
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };

  performance.now = () => now;
  // Date as a function, not a class: Date() without `new` must still return a string, as it normally does.
  function CutawayDate(...args) {
    if (!new.target) return new RealDate(origin + now).toString();
    return args.length ? new RealDate(...args) : new RealDate(origin + now);
  }
  CutawayDate.prototype = RealDate.prototype;
  CutawayDate.now = () => origin + now;
  CutawayDate.parse = RealDate.parse;
  CutawayDate.UTC = RealDate.UTC;
  window.Date = CutawayDate;

  const schedule = (fn, ms, args, repeat) => {
    const id = nextId++, wait = Math.max(repeat ? 1 : 0, Number(ms) || 0);
    timers.set(id, { at: now + wait, fn, args, every: repeat ? wait : 0 });
    return id;
  };
  window.setTimeout = (fn, ms, ...args) => schedule(fn, ms, args, false);
  window.setInterval = (fn, ms, ...args) => schedule(fn, ms, args, true);
  window.clearTimeout = window.clearInterval = id => { timers.delete(id); };
  window.requestAnimationFrame = fn => { const id = nextId++; frames.set(id, fn); return id; };
  window.cancelAnimationFrame = id => { frames.delete(id); };

  // Remember what the page itself pauses and plays, so the clock only drives what the page meant to run.
  for (const [proto, isMedia] of [[Animation.prototype, false], [HTMLMediaElement.prototype, true]]) {
    const pause = proto.pause, play = proto.play;
    proto.pause = function (...args) { if (!driving) heldByPage.add(this); return pause.apply(this, args); };
    proto.play = function (...args) {
      if (driving) return play.apply(this, args);
      heldByPage.delete(this);
      if (isMedia) { videoTimes.set(this, this.currentTime); return Promise.resolve(); } // driven frame by frame
      started.delete(this); // an animation played again restarts from where it stands
      return play.apply(this, args);
    };
  }

  const call = (fn, args) => {
    try { typeof fn === "function" ? fn(...args) : (0, eval)(String(fn)); }
    catch (error) { console.error(error); }
  };

  function syncAnimations() {
    driving = true;
    try {
      for (const animation of document.getAnimations()) {
        if (heldByPage.has(animation) || animation.playState === "finished") continue;
        // A scroll-driven animation (CSS animation-timeline: scroll() or view()) follows the scroll position, which
        // the film already moves frame by frame: it has no time to hold, and setting one throws.
        if (animation.timeline && !(animation.timeline instanceof DocumentTimeline)) continue;
        try {
          if (!started.has(animation)) {
            // It starts when the clock first sees it (counting any progress it already has), the same every render.
            started.set(animation, now - (animation.playState === "paused" ? Number(animation.currentTime) || 0 : 0));
            animation.pause();
          }
          const t = now - started.get(animation);
          const timing = animation.effect && animation.effect.getComputedTiming();
          if (timing && Number.isFinite(timing.endTime) && t >= timing.endTime) animation.finish(); // fires finished
          else animation.currentTime = t;
        } catch (error) {
          heldByPage.add(animation);  // one the browser won't move by time: left to run its own way, never fatal
        }
      }
    } finally { driving = false; }
  }

  async function syncVideos(ms) {
    driving = true;
    const seeks = [];
    try {
      for (const video of document.querySelectorAll("video")) {
        if (heldByPage.has(video) || stuckVideos.has(video)) continue;
        if (!videoTimes.has(video)) {
          if (video.paused && !video.autoplay) continue; // a video nobody started stays where it is
          videoTimes.set(video, video.currentTime);
        }
        if (!video.paused) video.pause();
        if (video.readyState < 1 || !video.seekable.length) continue; // nothing to show yet (or ever)
        let t = videoTimes.get(video) + ms / 1000;
        if (video.duration && t > video.duration) t = video.loop ? t % video.duration : video.duration;
        videoTimes.set(video, t);
        video.currentTime = t;
        seeks.push(new Promise(done => {
          const timer = realSetTimeout(() => { stuckVideos.add(video); done(); }, SEEK_WAIT);
          video.addEventListener("seeked", () => { realClearTimeout(timer); done(); }, { once: true });
        }));
      }
    } finally { driving = false; }
    await Promise.all(seeks);
  }

  window.__cutawayClock = {
    now: () => now,
    async tick(ms) {
      syncAnimations(); // anything started since the last frame begins now
      const end = now + ms;
      for (let ran = 0; ran < MAX_TIMERS_PER_TICK; ran++) {
        let due = null;
        for (const [id, timer] of timers) if (timer.at <= end && (!due || timer.at < due[1].at)) due = [id, timer];
        if (!due) break;
        const [id, timer] = due;
        now = Math.max(now, timer.at);
        if (timer.every) timer.at += timer.every; else timers.delete(id);
        call(timer.fn, timer.args);
        await Promise.resolve();
        syncAnimations(); // a transition the timer started begins now, not at the end of the frame
      }
      now = end;
      const batch = frames;
      frames = new Map();
      for (const fn of batch.values()) call(fn, [now]);
      await Promise.resolve();
      syncAnimations();
      await syncVideos(ms);
      return now;
    },
  };
})();
