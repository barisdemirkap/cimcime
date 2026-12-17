"""Shared helpers for the automation checks AU1-AU7 (docs/design-delivery.md, design review "Automation sketches").

Stdlib only. Playwright is imported lazily by the scripts that need a browser, never here.

  result files   <delivery>/self-check/auto/<A#>.json, written by each check, read by scripts/design_delivery/gate_check.py (G8)
                 and by scripts/design_delivery/build_acceptance.py (B4). Each result carries the sha256 of the screens it
                 measured, so a result left over from an earlier edit does not pass the gate.
  PNG decoder   8-bit, non-interlaced PNG (grey, RGB, palette, grey+alpha, RGBA) to RGBA bytes.
  colour        sRGB -> CIE Lab (dE76), OKLCH (lightness, chroma, hue), CSS colour strings, k-means.
"""
from __future__ import annotations

import hashlib
import json
import math
import pathlib
import re
import struct
import zlib

AUTO_DIR = "self-check/auto"
PNG_SIG = b"\x89PNG\r\n\x1a\n"


# ---------- results ----------

def screens_digest(screens_dir: pathlib.Path) -> str:
    """sha256 over the sorted names and bytes of the HTML screens. Changes when any screen changes."""
    h = hashlib.sha256()
    for f in sorted(screens_dir.glob("*.html")) if screens_dir.is_dir() else []:
        h.update(f.name.encode("utf-8") + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def write_result(path: pathlib.Path, check_id: str, tool: str, problems: list[str], screens_sha256: str | None,
                 notes: list[str] | None = None) -> dict:
    res = {"id": check_id, "tool": tool, "pass": not problems, "problems": problems,
           "notes": notes or [], "screens_sha256": screens_sha256}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return res


def result_path(delivery: pathlib.Path, check_id: str) -> pathlib.Path:
    return delivery / AUTO_DIR / f"{check_id}.json"


def load_result(path: pathlib.Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def result_problems(res: dict | None, check_id: str, current_digest: str | None) -> list[str]:
    """Problems that stop a gate: missing, failing, malformed or stale result for one check."""
    if res is None:
        return [f"{check_id} automation result missing or unreadable"]
    out = []
    if res.get("id") != check_id:
        out.append(f"{check_id} result file names another check ({res.get('id')})")
    if res.get("pass") is not True:
        out.append(f"{check_id} automation check fails: {len(res.get('problems', []))} problem(s)")
    if current_digest is not None and res.get("screens_sha256") != current_digest:
        out.append(f"{check_id} result is stale: screens changed since it was measured")
    return out


# ---------- PNG ----------

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def decode_png(data: bytes) -> tuple[int, int, bytes]:
    """Return (width, height, RGBA bytes). Raises ValueError for anything outside 8-bit non-interlaced PNG."""
    if data[:8] != PNG_SIG:
        raise ValueError("not a PNG")
    pos, idat, plte, ihdr = 8, [], None, None
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            plte = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    if ihdr is None:
        raise ValueError("PNG has no IHDR")
    w, h, depth, ctype, _, _, interlace = ihdr
    if depth != 8 or interlace != 0:
        raise ValueError(f"unsupported PNG: bit depth {depth}, interlace {interlace}")
    chans = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if chans is None or (ctype == 3 and plte is None):
        raise ValueError(f"unsupported PNG colour type {ctype}")
    raw = zlib.decompress(b"".join(idat))
    stride = w * chans
    out = bytearray(w * h * 4)
    prev = bytearray(stride)
    p = 0
    for y in range(h):
        f = raw[p]
        line = bytearray(raw[p + 1:p + 1 + stride])
        p += 1 + stride
        if f == 1:
            for i in range(chans, stride):
                line[i] = (line[i] + line[i - chans]) & 0xFF
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif f == 3:
            for i in range(stride):
                left = line[i - chans] if i >= chans else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif f == 4:
            for i in range(stride):
                a = line[i - chans] if i >= chans else 0
                c = prev[i - chans] if i >= chans else 0
                line[i] = (line[i] + _paeth(a, prev[i], c)) & 0xFF
        elif f != 0:
            raise ValueError(f"bad PNG filter {f}")
        base = y * w * 4
        for x in range(w):
            s = x * chans
            o = base + x * 4
            if ctype == 0:
                out[o:o + 3] = bytes((line[s],) * 3); out[o + 3] = 255
            elif ctype == 2:
                out[o:o + 3] = line[s:s + 3]; out[o + 3] = 255
            elif ctype == 3:
                idx = line[s] * 3
                out[o:o + 3] = plte[idx:idx + 3]; out[o + 3] = 255
            elif ctype == 4:
                out[o:o + 3] = bytes((line[s],) * 3); out[o + 3] = line[s + 1]
            else:
                out[o:o + 4] = line[s:s + 4]
        prev = line
    return w, h, bytes(out)


def pixel(rgba: bytes, w: int, x: int, y: int) -> tuple[int, int, int, int]:
    o = (y * w + x) * 4
    return rgba[o], rgba[o + 1], rgba[o + 2], rgba[o + 3]


# ---------- colour ----------

_CSS_RGB = re.compile(r"rgba?\(\s*([\d.]+)[ ,]+([\d.]+)[ ,/]+([\d.]+)(?:[ ,/]+([\d.]+%?))?\s*\)")


def parse_css_rgb(s: str) -> tuple[float, float, float, float] | None:
    """'rgb(1, 2, 3)' or 'rgba(1 2 3 / 0.5)' from getComputedStyle -> (r, g, b, alpha 0..1)."""
    m = _CSS_RGB.search(s or "")
    if not m:
        return None
    a = m.group(4)
    alpha = 1.0 if a is None else (float(a[:-1]) / 100 if a.endswith("%") else float(a))
    return float(m.group(1)), float(m.group(2)), float(m.group(3)), alpha


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _lin(c: float) -> float:
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def srgb_to_lab(rgb) -> tuple[float, float, float]:
    r, g, b = (_lin(v) for v in rgb[:3])
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    def f(t):
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def delta_e(lab1, lab2) -> float:
    """CIE76 colour difference."""
    return math.dist(lab1, lab2)


def srgb_to_oklch(rgb) -> tuple[float, float, float]:
    """(L 0..1, chroma, hue degrees 0..360) for an sRGB colour."""
    r, g, b = (_lin(v) for v in rgb[:3])
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_, m_, s_ = (math.copysign(abs(v) ** (1 / 3), v) for v in (l, m, s))
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return L, math.hypot(a, bb), math.degrees(math.atan2(bb, a)) % 360


def hue_in(hue: float, band: list[float]) -> bool:
    lo, hi = band
    return lo <= hue <= hi


def kmeans(points: list[tuple[int, int, int]], k: int = 3, iters: int = 20, cap: int = 4000):
    """Deterministic k-means on RGB points. Returns [(centroid rgb, member count)] sorted largest first."""
    if not points:
        return []
    if len(points) > cap:
        step = len(points) / cap
        points = [points[int(i * step)] for i in range(cap)]
    k = min(k, len(points))
    cents = [tuple(float(v) for v in points[i * len(points) // k]) for i in range(k)]
    counts = [0] * k
    for _ in range(iters):
        sums = [[0.0, 0.0, 0.0] for _ in range(k)]
        counts = [0] * k
        for p in points:
            j = min(range(k), key=lambda i: sum((p[c] - cents[i][c]) ** 2 for c in range(3)))
            counts[j] += 1
            for c in range(3):
                sums[j][c] += p[c]
        new = [tuple(s / counts[i] for s in sums[i]) if counts[i] else cents[i] for i in range(k)]
        if new == cents:
            break
        cents = new
    return sorted(((tuple(round(v) for v in cents[i]), counts[i]) for i in range(k)), key=lambda t: -t[1])


def opaque_rgb_points(rgba: bytes, w: int, h: int, min_alpha: int = 128) -> list[tuple[int, int, int]]:
    return [(rgba[o], rgba[o + 1], rgba[o + 2]) for o in range(0, w * h * 4, 4) if rgba[o + 3] >= min_alpha]
