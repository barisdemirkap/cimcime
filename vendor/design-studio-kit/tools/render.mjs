// Usage: node tools/render.mjs <file.html> [ios|android|web|tablet] [out.png] [--clip x,y,w,h]
// --clip writes only that region (CSS px, at 2x) for zoom checks; no full-length shot.
import { chromium } from 'playwright';
import path from 'node:path';
import fs from 'node:fs';

const VIEWPORTS = {
  ios: { width: 390, height: 844, deviceScaleFactor: 2 },
  android: { width: 412, height: 915, deviceScaleFactor: 2 },
  tablet: { width: 820, height: 1180, deviceScaleFactor: 2 },
  web: { width: 1440, height: 900, deviceScaleFactor: 2 },  // 2x so crops are sharp (vendor zoom-check advice)
};

const argv = process.argv.slice(2);
const clipAt = argv.indexOf('--clip');
const clip = clipAt >= 0 ? (([x, y, width, height]) => ({ x, y, width, height }))(argv.splice(clipAt, 2)[1].split(',').map(Number)) : null;
const [file, preset = 'ios', out] = argv;
if (!file) { console.error('file required'); process.exit(1); }
const vp = VIEWPORTS[preset];
const target = out ?? file.replace(/\.html$/, `.${preset}.png`);

// CHROMIUM_PATH overrides; otherwise Playwright's own installed browser (`npx playwright install chromium`).
const LOCAL = process.env.HOME + '/Library/Caches/ms-playwright/chromium_headless_shell-1243/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const executablePath = process.env.CHROMIUM_PATH || (fs.existsSync(LOCAL) ? LOCAL : undefined);
const browser = await chromium.launch({ executablePath });
const page = await browser.newPage({ viewport: { width: vp.width, height: vp.height }, deviceScaleFactor: vp.deviceScaleFactor });
const errors = [];
page.on('pageerror', e => errors.push(e.message));
page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
await page.goto('file://' + path.resolve(file));
// Mobile templates carry one markup for both platforms; the preset picks the platform.
if (preset === 'ios' || preset === 'android') {
  await page.evaluate(p => { if (document.documentElement.dataset.platform !== 'web') document.documentElement.dataset.platform = p; }, preset);
}
await page.waitForTimeout(300);
const overflowX = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
if (clip) {
  await page.screenshot({ path: target, clip, fullPage: true });
  await browser.close();
  console.log(JSON.stringify({ out: target, clip, preset, overflowX, errors }));
  process.exit(0);
}
await page.screenshot({ path: target, fullPage: preset === 'web' });
// Mobile: also a full-length shot with pinned bars put back into the flow, so content
// hidden behind the tab bar or CTA bar in the fold shot can be reviewed.
let full = null;
if (preset !== 'web' && await page.evaluate(() => document.documentElement.scrollHeight > window.innerHeight + 4)) {
  await page.addStyleTag({ content: '.tabbar,.cta-bar,.composer-dock,.fab{position:relative!important;inset:auto!important;bottom:auto!important}.screen{min-height:0!important}' });
  full = target.replace(/\.png$/, '.full.png');
  await page.screenshot({ path: full, fullPage: true });
}
await browser.close();
console.log(JSON.stringify({ out: target, full, preset, overflowX, errors }));
