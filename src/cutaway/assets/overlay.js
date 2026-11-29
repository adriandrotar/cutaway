// Cutaway's overlay: the cursor, click ripples, spotlight, captions and title/end cards, drawn over any page in a
// shadow root so the page's styles can't reach them (nor theirs the page). It draws exactly the state it is given
// each frame, so it never animates on its own and survives the page navigating. window.__CUTAWAY_STYLE is set
// just before this runs.
(() => {
  if (window.__cutaway || window !== window.top) return;
  const style = window.__CUTAWAY_STYLE;
  const W = style.width, H = style.height;
  const containers = [window];
  let host = null, parts = null;

  const CSS = `
    :host { contain: strict }
    * { box-sizing: border-box }
    .page, .screen { position: fixed; left: 0; top: 0; width: ${W}px; height: ${H}px; overflow: hidden }
    .screen { transform-origin: 0 0 }
    .spot { position: absolute; border-radius: 12px; box-shadow: 0 0 0 2px ${style.accent},
      0 0 ${H * 0.05}px ${H * 0.012}px rgba(4, 6, 10, .22), 0 0 0 200vmax rgba(4, 6, 10, .38); opacity: 0 }
    .cursor { position: absolute; left: 0; top: 0; width: ${H * 0.034}px; transform-origin: 0 0;
      filter: drop-shadow(0 ${H * 0.003}px ${H * 0.005}px rgba(0, 0, 0, .35)); opacity: 0 }
    .ripple { position: absolute; width: ${H * 0.07}px; height: ${H * 0.07}px; margin: -${H * 0.035}px 0 0 -${H * 0.035}px;
      border-radius: 50%; border: ${H * 0.003}px solid ${style.accent}; opacity: 0 }
    .card { position: absolute; inset: 0; display: grid; place-content: center; text-align: center;
      gap: ${H * 0.03}px; background: radial-gradient(${W * 0.5}px ${H * 0.5}px at 50% 38%,
      color-mix(in srgb, ${style.accent} 14%, transparent), transparent 70%), ${style.background}; opacity: 0;
      font-family: ${style.font} }
    .card img { display: block; margin: 0 auto ${H * 0.01}px; height: ${H * 0.09}px; max-width: ${W * 0.4}px;
      object-fit: contain }
    .card h1 { margin: 0; color: ${style.text}; font: 700 ${H * 0.1}px/1 ${style.font}; letter-spacing: -.03em }
    .card h1:empty { display: none }
    .card p { margin: 0; color: color-mix(in srgb, ${style.text} 62%, transparent);
      font: 500 ${H * 0.022}px/1.4 ${style.font}; letter-spacing: .16em; text-transform: uppercase }
    .caption { position: absolute; left: 50%; bottom: ${H * 0.055}px; max-width: ${W * 0.74}px; width: max-content;
      padding: ${H * 0.011}px ${H * 0.022}px; border-radius: ${H * 0.014}px; background: rgba(10, 12, 16, .8);
      color: #f2f4f8; font: 500 ${H * 0.026}px/1.38 ${style.font}; text-align: center; opacity: 0;
      text-wrap: balance }
  `;
  const CURSOR = `<svg viewBox="0 0 24 34" xmlns="http://www.w3.org/2000/svg"><path d="M2 2v26l6.6-6.2 4.3 9.6
    4.6-2-4.2-9.4H22z" fill="#fff" stroke="#111" stroke-width="1.6" stroke-linejoin="round"/></svg>`;

  function mount() {
    if (host && host.isConnected) return;
    host = document.createElement("cutaway-overlay");
    const root = host.attachShadow({ mode: "closed" });
    root.innerHTML = `<style>${CSS}</style><div class="page"><div class="spot"></div><div class="ripple"></div>
      <div class="cursor">${CURSOR}</div></div><div class="screen"><div class="card">${style.logo ? `<img alt="" src="${style.logo}">` : ""}<h1></h1><p></p></div>
      <div class="caption"></div></div>`;
    const q = s => root.querySelector(s);
    parts = { spot: q(".spot"), ripple: q(".ripple"), cursor: q(".cursor"), screen: q(".screen"), card: q(".card"),
      title: q(".card h1"), line: q(".card p"), caption: q(".caption") };
    // Inline and !important: the page's own CSS (and the browser's popover styles) must not move or hide it.
    host.setAttribute("style", "all: initial !important; position: fixed !important; inset: 0 !important; " +
      "width: 100vw !important; height: 100vh !important; margin: 0 !important; padding: 0 !important; " +
      "border: 0 !important; background: transparent !important; overflow: visible !important; " +
      "z-index: 2147483647 !important; pointer-events: none !important; display: block !important");
    if (host.showPopover) host.setAttribute("popover", "manual");
    document.documentElement.appendChild(host);
    topLayer = "";
  }

  // A modal dialog, popover or fullscreen element sits in the browser's top layer, above any z-index. The overlay
  // is a popover too, and re-joins the top layer (last in is drawn on top) whenever what's there changes.
  let topLayer = "";
  function stayOnTop() {
    if (!host.showPopover) return;
    const open = [...document.querySelectorAll(":modal, :popover-open, :fullscreen")].filter(el => el !== host);
    const now = open.length + ":" + open.map(el => el.tagName + el.id).join(",");
    if (now === topLayer && host.matches(":popover-open")) return;
    topLayer = now;
    if (host.matches(":popover-open")) host.hidePopover();
    host.showPopover();
  }

  function visible(el) {
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== "hidden" ? r : null;
  }

  function find(selector) {
    for (const el of document.querySelectorAll(selector)) { const r = visible(el); if (r) return [el, r]; }
    return null;
  }

  function scroller(el) {
    for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (/(auto|scroll)/.test(s.overflowY) && p.scrollHeight > p.clientHeight + 1) return p;
    }
    return window;
  }

  const top = c => c === window ? scrollY : c.scrollTop;
  const max = c => c === window ? document.documentElement.scrollHeight - innerHeight : c.scrollHeight - c.clientHeight;
  const setTop = (c, y) => c === window ? scrollTo({ top: y, behavior: "instant" }) : c.scrollTo({ top: y, behavior: "instant" });

  function render(s) {
    mount();
    stayOnTop();
    const [cx, cy, cw, ch] = s.camera, zoom = cw / W;
    parts.screen.style.transform = `translate(${cx}px, ${cy}px) scale(${zoom})`;
    const card = s.card;
    parts.card.style.opacity = card.o;
    if (card.o > 0) { parts.title.textContent = card.title || ""; parts.line.textContent = card.line || ""; }
    parts.caption.style.opacity = s.caption.o;
    if (s.caption.o > 0) {
      parts.caption.textContent = s.caption.text;
      parts.caption.style.transform = `translate(-50%, ${(1 - s.caption.o) * H * 0.01}px)`;
    }
    const c = s.cursor;
    parts.cursor.style.opacity = c.o;
    parts.cursor.style.transform = `translate(${c.x}px, ${c.y}px) scale(${zoom * (1 - 0.14 * c.press)})`;
    if (s.ripple) {
      const p = s.ripple.p;
      parts.ripple.style.opacity = (1 - p) * 0.9;
      parts.ripple.style.transform = `translate(${s.ripple.x}px, ${s.ripple.y}px) scale(${(0.3 + p) * zoom})`;
    } else parts.ripple.style.opacity = 0;
    const spot = s.spot && find(s.spot.selector);
    if (spot) {
      const r = spot[1], pad = H * 0.012;
      Object.assign(parts.spot.style, { left: `${r.left - pad}px`, top: `${r.top - pad}px`,
        width: `${r.width + 2 * pad}px`, height: `${r.height + 2 * pad}px`, opacity: s.spot.o });
    } else parts.spot.style.opacity = 0;
  }

  window.__cutaway = {
    async frame(s, ms) {
      for (const { id, y } of s.scroll) if (containers[id]) setTop(containers[id], y);
      if (window.__cutawayClock && ms > 0) await window.__cutawayClock.tick(ms);
      render(s);
      return [visualViewport.pageLeft, visualViewport.pageTop];
    },
    rect(selector) {
      const found = find(selector);
      return found && { x: found[1].left, y: found[1].top, w: found[1].width, h: found[1].height };
    },
    scrollPlan(target, align) {
      let c = window, end;
      if (target === "top") end = 0;
      else if (target === "bottom") end = max(window);
      else if (typeof target === "number") end = target;
      else {
        const found = find(target) || [document.querySelector(target), null];
        if (!found[0]) return null;
        const el = found[0], r = el.getBoundingClientRect();
        c = scroller(el);
        const box = c === window ? { top: 0, height: innerHeight } : c.getBoundingClientRect();
        const offset = align === "top" ? box.height * 0.1 : (box.height - Math.min(r.height, box.height)) / 2;
        end = top(c) + (r.top - box.top) - offset;
      }
      end = Math.max(0, Math.min(max(c), end));
      let id = containers.indexOf(c);
      if (id < 0) id = containers.push(c) - 1;
      return { id, start: top(c), end };
    },
    ready: () => document.fonts.ready.then(() => true),
  };
})();
