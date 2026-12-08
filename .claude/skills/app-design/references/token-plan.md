# Token plan format

Write this to `designs/<app>/plan.md` before building. Keep the token part under 40 lines; the directions,
done-when, click path and data sheet come on top.

```
## Directions (write 3, pick 1)
A <name>: bg, display type, accent, radius, signature, one sentence of mood. Source in the subject's world.
B ...
C ...
Picked: <letter>, because <fit to sector and audience>. Distance from studio house style: <what differs>.
Why the others lost: <one line each>.

## Done when (contract the critic will check)
- The primary job works end to end along the click path, every filled button lands on a screen in the set.
- <3-5 product-specific promises, e.g. "the balance card is the only marigold surface", "every price is total-in">
```


```
## Subject
<product> for <audience>. Primary job: <the one thing a user comes to do>.
Feel in three words: <word>, <word>, <word> — each tied to the subject, not generic ("calm", "clean" alone don't count).

## Color (4-6, named for this product)
- <name> #RRGGBB — bg
- <name> #RRGGBB — surface / grouped background
- <name> #RRGGBB — ink (text)
- <name> #RRGGBB — accent = the main verb (<which verb>)
- <name> #RRGGBB — support (charts, tags, illustration) — optional
Contrast checked: ink on bg x:1, accent text on accent y:1, ink-2 on bg z:1.

## Type
Display: <family or system> <weight>, used for <titles / numbers>.
Body: <family or system>.
Scale used: large title, title2, headline, body, footnote (from tokens) — any overrides and why.

## Shape and density
Radius: control <n>, card <n>, sheet <n> — personality: utilitarian (4-8) / neutral (10-14) / soft (16-28).
Density: <airy consumer | standard | dense product UI>.

## Signature element
One thing that makes this product recognisable (e.g. a balance card treatment, a progress path, a map-first home).
Everything else stays quiet.

## Principles (3)
1. ...
2. ...
3. ...

## Generic check
Compared with references/generic-defaults.md and <the 2-3 data/apps files read>. Changed: <one line>.
```

## Writing theme.css

Override semantic slots only. Example:

```css
:root {
  --bg: #fbfaf7; --surface: #ffffff; --surface-2: #f1efe9; --surface-3: #e4e1d8;
  --ink: #1c1b18; --ink-2: #5d5a52; --ink-3: #8a867c;
  --line: #e7e4dc; --line-strong: #c9c4b8;
  --accent: #0f5c4a; --on-accent: #ffffff; --accent-soft: #dcebe6;
  --r-control: 12px; --r-card: 18px;
  --font-display: "New York", ui-serif, Georgia, serif;
}
[data-platform="android"] { --r-control: 20px; }
@media (prefers-color-scheme: dark) { :root { /* dark values */ } }
```

Fonts: at most 2 families (display + body). No external font URLs. Our renderer (headless Chromium on macOS)
renders these installed families by name; prefer them for display type, with a system fallback:
- Serif: Iowan Old Style, Charter, Baskerville, Hoefler Text, Big Caslon, Didot, Bodoni 72, Athelas, Cochin, Palatino, Georgia
- Sans: Avenir Next, Avenir Next Condensed, Futura, Gill Sans, Optima, Seravek, Helvetica Neue, Galvji, Skia
- Slab / display: Rockwell, Superclarendon, American Typewriter, Copperplate, DIN Alternate, DIN Condensed
- Mono: Menlo
They do NOT render here (silent fallback): SF Pro Rounded, New York, SF Mono, ui-rounded. System UI text
(-apple-system / system-ui, Roboto on Android) is fine for body. These are mock fonts: README names the licensed
equivalent a shipping app would use (e.g. Iowan Old Style → Source Serif). `tools/check.mjs` flags a first-choice
family that falls back.
