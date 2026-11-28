// Cutaway's clock: the page's time stands still and moves forward only when the recorder asks, one frame at a
// time, so every frame is drawn exactly when it should be, however long it takes to capture. Covers timers,
// requestAnimationFrame, Date, performance.now(), CSS animations and transitions (through the Web Animations API)
// and <video>, and seeds Math.random. Runs before any of the page's own scripts.
(() => {
  if (window.__cutawayClock || window !== window.top) return; // frames inside the page keep real time
  const RealDate = Date, origin = RealDate.now(), realSetTimeout = window.setTimeout.bind(window);
  const MAX_TIMERS_PER_TICK = 10000; // a page that reschedules a 0 ms timer forever must not hang the recording
  let now = 0, nextId = 1;
  const timers = new Map();
  let frames = new Map();
  const animationStarts = new WeakMap(), videoClocks = new WeakMap();

  // A seeded Math.random: the same film renders the same way every time (crypto.getRandomValues is untouched).
  let seed = 0x2f6b1d3a;
  Math.random = () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let r = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    r = (r + Math.imul(r ^ (r >>> 7), 61 | r)) ^ r;
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
  performance.now = () => now;
  class CutawayDate extends RealDate {
    constructor(...args) { if (args.length) super(...args); else super(origin + now); }
    static now() { return origin + now; }
  }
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

  const call = (fn, args) => {
    try { typeof fn === "function" ? fn(...args) : (0, eval)(String(fn)); }
    catch (error) { console.error(error); }
  };

  function syncAnimations() {
    for (const animation of document.getAnimations()) {
      if (!animationStarts.has(animation)) {
        animationStarts.set(animation, now - (Number(animation.currentTime) || 0));
        animation.pause();
      }
      animation.currentTime = now - animationStarts.get(animation);
    }
  }

  async function syncVideos(ms) {
    const seeks = [];
    for (const video of document.querySelectorAll("video")) {
      if (!videoClocks.has(video)) {
        if (video.paused && !video.autoplay) continue; // a video nobody started stays where it is
        videoClocks.set(video, video.currentTime);
        video.pause();
      }
      let t = videoClocks.get(video) + ms / 1000;
      if (video.duration && t > video.duration) t = video.loop ? t % video.duration : video.duration;
      videoClocks.set(video, t);
      video.currentTime = t;
      seeks.push(new Promise(done => {
        const finish = () => { video.removeEventListener("seeked", finish); done(); };
        video.addEventListener("seeked", finish);
        realSetTimeout(finish, 500); // a seek that never reports back must not stall the recording
      }));
    }
    await Promise.all(seeks);
  }

  window.__cutawayClock = {
    async tick(ms) {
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
