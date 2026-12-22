"""Test helper: encode small PNG fixtures (8-bit, non-interlaced) for the automation tests. Stdlib only."""
import struct
import zlib


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def _filter(ftype, row, prev, bpp):
    out = bytearray()
    for i, x in enumerate(row):
        a = row[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        pred = {0: 0, 1: a, 2: b, 3: (a + b) // 2, 4: _paeth(a, b, c)}[ftype]
        out.append((x - pred) & 0xFF)
    return bytes([ftype]) + bytes(out)


CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def encode(w, h, rgba, colour_type=6, filters=(0,), palette=None):
    """rgba: w*h*4 bytes. Filters cycle over the rows. Palette (type 3) is a list of (r,g,b); pixels map to it by index."""
    rows = []
    bpp = CHANNELS[colour_type]
    for y in range(h):
        raw = []
        for x in range(w):
            r, g, b, a = rgba[(y * w + x) * 4:(y * w + x) * 4 + 4]
            if colour_type == 0:
                raw += [r]
            elif colour_type == 2:
                raw += [r, g, b]
            elif colour_type == 3:
                raw += [palette.index((r, g, b))]
            elif colour_type == 4:
                raw += [r, a]
            else:
                raw += [r, g, b, a]
        rows.append(bytes(raw))
    stride = w * bpp
    data = bytearray()
    prev = bytes(stride)
    for y, row in enumerate(rows):
        ft = filters[y % len(filters)]
        data += _filter(ft, row, prev, bpp)
        prev = row
    ihdr = struct.pack(">IIBBBBB", w, h, 8, colour_type, 0, 0, 0)
    out = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
    if colour_type == 3:
        out += _chunk(b"PLTE", b"".join(bytes(c) for c in palette))
    out += _chunk(b"IDAT", zlib.compress(bytes(data))) + _chunk(b"IEND", b"")
    return out


def solid(w, h, rgb, alpha=255):
    return bytes([rgb[0], rgb[1], rgb[2], alpha]) * (w * h)
