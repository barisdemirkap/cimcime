// Deterministic design checks. Usage: node tools/check.mjs <dir-or-file> [--json]
// Mobile files (data-platform != web) run as ios and android; web files run at 1440 and 390.
// Checks: console errors, horizontal overflow, leftover [placeholders], emoji, external URLs,
// text contrast, touch target size, more than one accent action per screen, text cut by pinned bars,
// font fallback, clipped content, icon-button labels, dead links, fixed layers running off screen.
import { chromium } from 'playwright';
import fs from 'node:fs';
import path from 'node:path';

const arg = process.argv[2];
const asJson = process.argv.includes('--json');
if (!arg) { console.error('usage: node tools/check.mjs <dir-or-file>'); process.exit(1); }

const files = fs.statSync(arg).isDirectory()
  ? fs.readdirSync(arg, { recursive: true }).filter(f => f.endsWith('.html') && !f.split(path.sep).some(seg => seg.startsWith('.'))).map(f => path.join(arg, f))  // skip .scratch/ etc.
  : [arg];

const RUNS = {
  ios: { width: 390, height: 844, minTarget: 44 },
  android: { width: 412, height: 915, minTarget: 48 },
  web: { width: 1440, height: 900, minTarget: 24 },
  'web-phone': { width: 390, height: 844, minTarget: 24 },
};

// CHROMIUM_PATH overrides; otherwise Playwright's own installed browser (`npx playwright install chromium`).
const LOCAL = process.env.HOME + '/Library/Caches/ms-playwright/chromium_headless_shell-1243/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const executablePath = process.env.CHROMIUM_PATH || (fs.existsSync(LOCAL) ? LOCAL : undefined);
const browser = await chromium.launch({ executablePath });
const report = [];

for (const file of files) {
  const src = fs.readFileSync(file, 'utf8');
  const isWeb = /data-platform="web"/.test(src);
  const runs = isWeb ? ['web', 'web-phone'] : ['ios', 'android'];
  const issues = [];

  const staticIssues = [];
  const external = src.match(/(?:src|href)="https?:\/\/[^"]+"/g);
  if (external) staticIssues.push({ check: 'external-url', detail: external.slice(0, 3).join(', ') });
  // Link to a screen file that does not exist (a filled button must land on a screen in the set).
  const dead = [...src.matchAll(/href="([^"#:?]+\.html)(?:[#?][^"]*)?"/g)].map(m => m[1]).filter(h => !fs.existsSync(path.resolve(path.dirname(file), h)));
  if (dead.length && !file.split(path.sep).includes('directions')) staticIssues.push({ check: 'dead-link', detail: [...new Set(dead)].slice(0, 4).join(', ') });
  // Screenshot older than its HTML: the critic would judge a stale look (T5 r5: one 390 shot kept the r4 design).
  if (fs.statSync(arg).isDirectory()) {
    const shots = path.join(arg, 'shots'); const name = path.basename(file, '.html').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp(`(^|[._-])${name}\\.`);
    const htmlTime = fs.statSync(file).mtimeMs;
    const stale = fs.existsSync(shots) ? fs.readdirSync(shots).filter(f => f.endsWith('.png') && re.test(f) && (isWeb ? /web|390/ : /ios|android/).test(f) && fs.statSync(path.join(shots, f)).mtimeMs < htmlTime - 1000) : [];
    if (stale.length) staticIssues.push({ check: 'stale-shot', detail: stale.slice(0, 3).join(', ') + ' older than the HTML — re-render' });
  }

  for (const run of runs) {
    const cfg = RUNS[run];
    const page = await browser.newPage({ viewport: { width: cfg.width, height: cfg.height } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    await page.goto('file://' + path.resolve(file));
    if (!isWeb) await page.evaluate(p => { document.documentElement.dataset.platform = p; }, run);
    await page.waitForTimeout(250);

    const found = await page.evaluate((minTarget) => {
      const out = [];
      const visible = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const parse = c => {  // rgb()/rgba(), and color(srgb r g b / a) which color-mix() computes to (channels 0-1)
        const m = c.match(/rgba?\(([^)]+)\)/); if (m) { const [r, g, b, a = 1] = m[1].split(/[ ,/]+/).filter(Boolean).map(Number); return { r, g, b, a }; }
        const k = c.match(/color\(srgb ([^)]+)\)/); if (!k) return null;
        const [r, g, b, a = 1] = k[1].split(/[ /]+/).filter(Boolean).map(Number); return { r: r * 255, g: g * 255, b: b * 255, a };
      };
      const lum = ({ r, g, b }) => { const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
      const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
      const bgOf = el => { for (let n = el; n; n = n.parentElement) { const s = getComputedStyle(n); if (s.backgroundImage !== 'none') return null; const c = parse(s.backgroundColor); if (c && c.a > 0.9) return c; } return { r: 255, g: 255, b: 255, a: 1 }; };

      if (document.documentElement.scrollWidth > window.innerWidth + 1) out.push({ check: 'overflow-x', detail: `${document.documentElement.scrollWidth}px > ${window.innerWidth}px` });

      const text = document.body.innerText;
      const ph = text.match(/\[[^\]\n]{2,60}\]/g);
      if (ph) out.push({ check: 'placeholder-left', detail: [...new Set(ph)].slice(0, 5).join(' ') });
      // ©, ® and ™ are Extended_Pictographic but are ordinary text marks (T4 round 1 false positive).
      const emoji = (text.match(/\p{Extended_Pictographic}/gu) || []).filter(c => !'\u00A9\u00AE\u2122'.includes(c));
      if (emoji.length) out.push({ check: 'emoji', detail: emoji.slice(0, 5).join(' ') });

      const lowContrast = [];
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      const seen = new Set();
      while (walker.nextNode()) {
        const el = walker.currentNode.parentElement;
        if (!el || seen.has(el) || !walker.currentNode.textContent.trim() || !visible(el)) continue;
        seen.add(el);
        const s = getComputedStyle(el);
        const fg = parse(s.color); const bg = bgOf(el);
        if (!fg || !bg || el.closest('[disabled],[aria-disabled="true"],.ph')) continue;
        const size = parseFloat(s.fontSize); const bold = parseInt(s.fontWeight) >= 700;
        const need = size >= 24 || (bold && size >= 18.66) ? 3 : 4.5;
        const r = ratio(fg, bg);
        if (r < need) lowContrast.push(`"${walker.currentNode.textContent.trim().slice(0, 24)}" ${r.toFixed(2)}:1`);
      }
      if (lowContrast.length) out.push({ check: 'contrast', detail: lowContrast.slice(0, 5).join('; ') + (lowContrast.length > 5 ? ` (+${lowContrast.length - 5})` : '') });

      const small = [];
      document.querySelectorAll('button, a[href], [role="button"], [role="radio"], [role="tab"], input:not([type="hidden"]), select').forEach(el => {
        if (!visible(el) || el.closest('.sr-only')) return;
        const r = el.getBoundingClientRect();
        const inline = el.tagName === 'A' && getComputedStyle(el).display === 'inline';
        // A switch/checkbox inside a <label> or tappable row is hit through that row; measure the row.
        const host = el.tagName === 'INPUT' && el.closest('label, .row, .setting-row, .option');
        if (host) { const h = host.getBoundingClientRect(); if (h.width >= minTarget && h.height >= minTarget && (host.tagName === 'LABEL' || host.querySelector('label') || host.matches('label *'))) return; }
        if (!inline && (r.width < minTarget - 0.5 || r.height < minTarget - 0.5)) small.push(`${(el.getAttribute('aria-label') || el.innerText || el.tagName).trim().slice(0, 18)} ${Math.round(r.width)}x${Math.round(r.height)}`);
      });
      if (small.length) out.push({ check: 'target-size', detail: small.slice(0, 5).join('; ') + (small.length > 5 ? ` (+${small.length - 5})` : '') });

      const primaries = [...document.querySelectorAll('.btn.primary, .fab')].filter(visible).filter(el => !el.closest('.sheet') || true);
      const inSheet = primaries.filter(el => el.closest('.sheet'));
      const count = inSheet.length ? inSheet.length : primaries.length;
      if (count > 1) out.push({ check: 'multiple-primary', detail: `${count} accent actions visible` });

      // Text half-cut by a pinned bar at the fold reads as broken (T1 round 1). Fully hidden text is fine:
      // it scrolls into view. Partially covered text means the fold lands mid-element.
      // Only see-through bars count: under an opaque bar a half-hidden row is normal scrolling, and designers were
      // adding dead space just to move the fold (round 3-4). Opaque = background alpha >= 0.95.
      const seeThrough = b => { const c = parse(getComputedStyle(b).backgroundColor); return !c || c.a < 0.95; };  // blur on a >=95% bar shows nothing through
      const bars = [...document.querySelectorAll('.tabbar, .cta-bar, .composer-dock')].filter(visible).filter(seeThrough).map(b => b.getBoundingClientRect());
      const cut = [];
      if (bars.length) {
        const w2 = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        const seen2 = new Set();
        while (w2.nextNode()) {
          const el = w2.currentNode.parentElement;
          if (!el || seen2.has(el) || !w2.currentNode.textContent.trim() || !visible(el) || el.closest('.tabbar, .cta-bar, .composer-dock, .sheet')) continue;
          seen2.add(el);
          const r = el.getBoundingClientRect();
          for (const b of bars) {
            const overlap = Math.min(r.bottom, b.bottom) - Math.max(r.top, b.top);
            if (overlap > 2 && r.top < b.top - 2 && r.left < b.right && r.right > b.left) { cut.push(w2.currentNode.textContent.trim().slice(0, 24)); break; }
          }
        }
      }
      if (cut.length) out.push({ check: 'text-cut-by-bar', detail: cut.slice(0, 4).join('; ') + ' — end the fold on a gap, add bottom padding or a solid bar backdrop' });

      // Planned font silently falling back (T4 round 2: SF Pro Rounded promised, plain grotesk rendered).
      const GENERIC = new Set(['serif','sans-serif','monospace','system-ui','-apple-system','blinkmacsystemfont','cursive','fantasy','emoji','math','inherit','initial']);
      // Platform UI fonts present on the real device (falling back here to the same-looking system face) are not a designer error.
      ['roboto','google sans','google sans text','roboto flex','sf pro','sf pro text','sf pro display','segoe ui'].forEach(f => GENERIC.add(f));
      const probe = document.createElement('span'); probe.textContent = 'Hamburgefonstiv 0123'; probe.style.cssText = 'position:absolute;visibility:hidden;font-size:40px;white-space:nowrap'; document.body.appendChild(probe);
      const width = f => { probe.style.fontFamily = f; return probe.getBoundingClientRect().width; };
      const missing = new Set();
      const firsts = new Set([...document.querySelectorAll('body *')].filter(e => e.childElementCount === 0 && e.textContent.trim() && visible(e)).map(e => getComputedStyle(e).fontFamily.split(',')[0].trim().replace(/^["']|["']$/g, '')));
      for (const f of firsts) {
        const k = f.toLowerCase();
        if (GENERIC.has(k)) continue;
        if (k.startsWith('ui-')) { missing.add(f); continue; }   // ui-rounded/ui-serif do not resolve in headless Chromium
        if (Math.abs(width(`"${f}", monospace`) - width('monospace')) < 0.5 && Math.abs(width(`"${f}", serif`) - width('serif')) < 0.5) missing.add(f);
      }
      probe.remove();
      if (missing.size) out.push({ check: 'font-fallback', detail: [...missing].join(', ') + ' not available; text renders in the next family — pick a family from token-plan.md' });

      // Content cut off inside a box with no cue (T5 round 2: tab rows and table cells clipped mid-word at 390px).
      // Scrollers that fade (mask-image), show an ellipsis, or are carousels/chip rows (peek is the cue) are fine.
      const clipped = [];
      document.querySelectorAll('body *').forEach(el => {
        const s = getComputedStyle(el);
        if (!['hidden', 'auto', 'scroll', 'clip'].includes(s.overflowX) || !visible(el)) return;
        if (el.scrollWidth <= el.clientWidth + 4 || el.clientWidth < 40) return;
        if (s.textOverflow === 'ellipsis' || (s.maskImage && s.maskImage !== 'none') || (s.webkitMaskImage && s.webkitMaskImage !== 'none')) return;
        if (el.closest('.carousel, .chip-row, .sidebar, .ph, .sr-only, [data-scroll-ok]')) return;
        // Only text that actually crosses the box edge counts (rounded tiles clip art, not words).
        const box = el.getBoundingClientRect();
        const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        let crosses = false;
        while (!crosses && tw.nextNode()) {
          if (!tw.currentNode.textContent.trim()) continue;
          const rg = document.createRange(); rg.selectNodeContents(tw.currentNode);
          for (const r of rg.getClientRects()) if (r.width && (r.right > box.right + 2 || r.left < box.left - 2)) { crosses = true; break; }
        }
        if (!crosses) return;
        clipped.push(`${el.tagName.toLowerCase()}${el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\s+/)[0] : ''} "${el.innerText.trim().replace(/\s+/g, ' ').slice(0, 20)}"`);
      });
      if (clipped.length) out.push({ check: 'clipped-content', detail: clipped.slice(0, 4).join('; ') + (clipped.length > 4 ? ` (+${clipped.length - 4})` : '') + ' — wrap, ellipsis, fade cue, or hide the column' });

      // A fixed layer (modal, sheet, toast, bar) that starts on screen but runs past the viewport edge: its
      // footer buttons are unreachable (T5 r3-r4: 390px create-deal modal, missed by two critics).
      const off = [];
      document.querySelectorAll('body *').forEach(el => {
        if (getComputedStyle(el).position !== 'fixed' || !visible(el) || !el.innerText.trim()) return;
        const r = el.getBoundingClientRect();
        if (r.top < innerHeight && r.bottom > innerHeight + 2 || r.left < innerWidth && r.right > innerWidth + 2)
          off.push(`${el.tagName.toLowerCase()}${typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/)[0] : ''} ends ${Math.round(Math.max(r.bottom - innerHeight, r.right - innerWidth))}px past the viewport`);
      });
      if (off.length) out.push({ check: 'fixed-off-screen', detail: off.slice(0, 3).join('; ') + ' — cap with max-block-size: calc(100dvh - 2*gap) and scroll the body' });

      document.querySelectorAll('button:not([aria-label]), a:not([aria-label])').forEach(el => {
        if (visible(el) && !el.innerText.trim() && el.querySelector('svg')) out.push({ check: 'icon-button-label', detail: el.outerHTML.slice(0, 60) });
      });
      return out;
    }, cfg.minTarget);

    if (errors.length) issues.push({ run, check: 'console-error', detail: errors.slice(0, 3).join(' | ') });
    found.forEach(f => issues.push({ run, ...f }));
    await page.close();
  }
  report.push({ file, issues: [...staticIssues, ...issues] });
}
await browser.close();

if (asJson) { console.log(JSON.stringify(report, null, 2)); }
else {
  let total = 0;
  for (const r of report) {
    total += r.issues.length;
    console.log(`${r.issues.length ? '✗' : '✓'} ${r.file}`);
    r.issues.forEach(i => console.log(`   [${i.run ?? 'static'}] ${i.check}: ${i.detail}`));
  }
  console.log(`\n${report.length} files, ${total} issues`);
}
