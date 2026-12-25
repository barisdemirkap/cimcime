# Third-party notices

## Matt Pocock skills (`.claude/skills/`)

Source: https://github.com/mattpocock/skills (MIT). The `pr` skill additionally credits Dex Horthy's `show-me`.

```
MIT License

Copyright (c) 2026 Matt Pocock

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## natural-writing skill (`.claude/skills/natural-writing/`)

Restates ideas from Wikipedia's "Signs of AI writing"
(https://en.wikipedia.org/wiki/Wikipedia:Signs_of_AI_writing), by Wikipedia contributors, CC BY-SA 4.0. Also keeps
ideas from stop-slop (https://github.com/hardikpandya/stop-slop), MIT, Copyright (c) 2025 Hardik Pandya; its licence
is in `LICENSE-stop-slop` in that directory. Revisions and commits are in its `SOURCES.md`.

## axe-core (not vendored)

`scripts/design_delivery/trial/a11y_check.py` can inject axe-core (MPL-2.0, https://github.com/dequelabs/axe-core) into
pages for the accessibility check. No axe-core code is copied into this repository. Install it yourself
(`npm install axe-core`) and pass `--axe node_modules/axe-core/axe.min.js` or set `AXE_JS`. Playwright (Apache-2.0) is
likewise an optional, separately installed dependency of the browser-based checks.

## IBM Plex Sans (named, not shipped)

`docs/design-system/tokens.css` and the example client file name IBM Plex Sans (SIL OFL 1.1) as an example typeface.
No font file is included.
