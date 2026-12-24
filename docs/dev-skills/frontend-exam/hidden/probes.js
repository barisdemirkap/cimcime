(() => {
  const CONTROLS = "a[href],button,input:not([type=hidden]),select,textarea,[role=button],[role=link],[tabindex='0']";
  const visible = e => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1 && e.checkVisibility({ opacityProperty: true, visibilityProperty: true }); };
  const label = e => `${e.tagName.toLowerCase()}[${e.dataset.testid || e.id || e.className}] "${(e.innerText || e.value || "").slice(0, 30)}"`;
  const controls = () => [...document.querySelectorAll(CONTROLS)].filter(e => visible(e) && !e.disabled);
  const parked = e => { const r = e.getBoundingClientRect(); return e.matches("a[href^='#']") && !e.dataset.testid && (r.right <= 0 || r.bottom <= 0); };   // skip link
  const texts = () => {
    const out = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
      const e = walk.currentNode.parentElement;
      if (!walk.currentNode.data.trim() || !visible(e) || e.closest("option,script,style") || parked(e)) continue;
      const range = document.createRange(); range.selectNodeContents(walk.currentNode);
      out.push({ e, r: range.getBoundingClientRect() });
    }
    return out;
  };
  const paint = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  const rgba = c => { paint.clearRect(0, 0, 1, 1); paint.fillStyle = c; paint.fillRect(0, 0, 1, 1); const d = paint.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const over = (a, b) => [0, 1, 2].map(i => a[i] * a[3] + b[i] * (1 - a[3]));
  const light = c => { const [r, g, b] = c.map(v => (v /= 255) <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  window.__probe = {
    sideways: () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    cut: () => {
      const bad = [], width = document.documentElement.clientWidth;
      for (const { e, r } of [...texts(), ...controls().filter(c => !parked(c)).map(e => ({ e, r: e.getBoundingClientRect() }))]) {
        let left = r.left, right = r.right, ok = false;
        for (let p = e; p && p !== document.documentElement; p = p.parentElement) {
          const s = getComputedStyle(p), b = p.getBoundingClientRect();
          if (/auto|scroll/.test(s.overflowX) && p !== document.body) { ok = true; break; }
          if (/hidden|clip/.test(s.overflowX) && p !== document.body && !(p === e && p.matches("input,select,textarea,button"))) {
            if (s.textOverflow === "ellipsis") { ok = true; break; }
            if (right > b.right + 1 || left < b.left - 1) { bad.push("clipped " + label(e)); ok = true; break; }
          }
        }
        if (!ok && (right > width + 1 || left < -1)) bad.push("outside " + label(e));
      }
      return bad;
    },
    unreachable: () => controls().filter(e => !parked(e)).filter(e => {
      e.scrollIntoView({ block: "center", behavior: "instant" });
      const r = e.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !hit || !(e.contains(hit) || hit.contains(e) && hit.matches("label,a,button") || hit.closest("label")?.control === e);
    }).map(label),
    small: () => controls().filter(e => !parked(e)).filter(e => {
      const box = e.matches("input[type=checkbox],input[type=radio]") && e.closest("label") || e, r = box.getBoundingClientRect();
      return r.width < 47.5 || r.height < 47.5;
    }).map(label),
    faint: () => texts().filter(({ e }) => !e.closest(":disabled,[aria-disabled=true]")).filter(({ e }) => {
      const layers = []; let alpha = 1;
      for (let p = e; p; p = p.parentElement) {
        const s = getComputedStyle(p);
        if (s.backgroundImage !== "none") return false;
        alpha *= Number(s.opacity);
        const c = rgba(s.backgroundColor); layers.push(c);
        if (c[3] === 1) break;
      }
      const back = layers.reverse().reduce((b, c) => over(c, b), [255, 255, 255]), front = rgba(getComputedStyle(e).color);
      front[3] *= alpha;
      const [a, b] = [light(over(front, back)), light(back)];
      return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05) < 4.45;
    }).map(({ e }) => label(e)),
    unnamed: () => controls().filter(e => !(e.getAttribute("aria-label") || e.title || (e.getAttribute("aria-labelledby") || "").split(" ").some(i => i && document.getElementById(i)?.textContent.trim())
      || (e.matches("input,select,textarea") ? [...(e.labels || [])].some(l => l.textContent.trim()) : e.textContent.trim() || e.querySelector("img[alt]:not([alt=''])")))).map(label),
  };
})();
