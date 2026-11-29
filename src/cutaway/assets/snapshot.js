// What `cutaway draft` tells the writer about a page: its text in reading order, and the elements a film can act on,
// each with a selector checked to find exactly that element, and where it sits (in screens from the top, so the
// writer knows what needs a scroll first). Runs once, in the page, and returns plain data.
(() => {
  const LIMIT = 160, TEXT = 90;
  const H = innerHeight;
  const clean = s => (s || "").replace(/\s+/g, " ").trim().slice(0, TEXT);
  const visible = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.visibility !== "hidden" && s.display !== "none" && Number(s.opacity) > 0.05;
  };
  const quoted = v => `"${v.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`; // an attribute value, as written
  const unique = sel => { try { return document.querySelectorAll(sel).length === 1; } catch { return false; } };

  function selector(el) {
    if (el.id && unique(`#${CSS.escape(el.id)}`)) return `#${CSS.escape(el.id)}`;
    for (const attr of ["data-testid", "data-test", "data-cy", "name", "aria-label", "placeholder"]) {
      const v = el.getAttribute(attr);
      if (v && v.length < 60) {
        const sel = `${el.tagName.toLowerCase()}[${attr}=${quoted(v)}]`;
        if (unique(sel)) return sel;
      }
    }
    // A path of tag:nth-of-type steps, up to the nearest ancestor with an id (or the body).
    const steps = [];
    for (let node = el; node && node !== document.body; node = node.parentElement) {
      if (node !== el && node.id && unique(`#${CSS.escape(node.id)}`)) { steps.unshift(`#${CSS.escape(node.id)}`); break; }
      const same = [...(node.parentElement?.children || [])].filter(c => c.tagName === node.tagName);
      const tag = node.tagName.toLowerCase();
      steps.unshift(same.length > 1 ? `${tag}:nth-of-type(${same.indexOf(node) + 1})` : tag);
      const sel = steps.join(" > ");
      if (unique(sel)) return sel;
    }
    const sel = steps.join(" > ");
    return unique(sel) ? sel : null;
  }

  const where = el => {
    const r = el.getBoundingClientRect();
    return { screen: Math.round(((r.top + scrollY) / H) * 10) / 10, w: Math.round(r.width), h: Math.round(r.height) };
  };
  const label = el => clean(el.getAttribute("aria-label") || el.innerText || el.value || el.getAttribute("placeholder")
    || el.getAttribute("title") || el.getAttribute("alt") || "");

  const ACTIVE = "a[href], button, input:not([type=hidden]), textarea, select, summary, [role=button], [role=tab], " +
    "[role=link], [role=checkbox], [role=switch], [role=menuitem], [contenteditable=true]";
  const BLOCKS = "h1, h2, h3, section, article, main > *, nav, form, table, figure, canvas, svg, video, img, ul, ol, " +
    "[class*=card], [class*=panel], [id]";
  const TEXTS = "p, li, blockquote, figcaption, dd, h4, h5, h6"; // things a narrator might point at, of any size
  const seen = new Set(), elements = [];
  const add = (el, kind) => {
    if (elements.length >= LIMIT || seen.has(el) || !visible(el)) return;
    const sel = selector(el);
    if (!sel) return;
    seen.add(el);
    const item = { kind, tag: el.tagName.toLowerCase(), selector: sel, text: label(el), ...where(el) };
    if (el.type && el.tagName === "INPUT") item.type = el.type;
    if (el.tagName === "A") item.href = clean(el.getAttribute("href"));
    elements.push(item);
  };
  document.querySelectorAll(ACTIVE).forEach(el => add(el, "control"));
  document.querySelectorAll(BLOCKS).forEach(el => {
    const r = el.getBoundingClientRect();
    if (/^H[1-3]$/.test(el.tagName) || (r.width > 160 && r.height > 60)) add(el, "block");
  });
  // Paragraphs worth a sentence; list items (tags, menu entries, features) whatever their length.
  document.querySelectorAll(TEXTS).forEach(el => {
    if (clean(el.innerText).length >= (el.tagName === "LI" || el.tagName === "DD" ? 1 : 12)) add(el, "text");
  });
  elements.sort((a, b) => a.screen - b.screen);

  return {
    title: document.title,
    description: clean(document.querySelector('meta[name="description"]')?.content),
    url: location.href,
    screens: Math.round((document.documentElement.scrollHeight / H) * 10) / 10,
    text: (document.body.innerText || "").replace(/\n{3,}/g, "\n\n").trim().slice(0, 6000),
    elements,
  };
})()
