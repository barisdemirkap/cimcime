import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "scripts" / "design_delivery"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import auto_common as ac  # noqa: E402
from auto_png import encode, solid  # noqa: E402


def _pattern(w, h):
    return bytes(v for y in range(h) for x in range(w) for v in ((x * 40) % 256, (y * 60) % 256, (x + y) % 256, 255 - x))


@pytest.mark.parametrize("ctype", [0, 2, 3, 4, 6])
def test_png_roundtrip_all_colour_types_and_filters(ctype):
    w, h = 7, 5
    rgba = bytearray(_pattern(w, h))
    palette = None
    if ctype == 0:  # grey: r == g == b, no alpha channel
        for i in range(0, len(rgba), 4):
            rgba[i + 1] = rgba[i + 2] = rgba[i]
        rgba[3::4] = b"\xff" * (w * h)
    elif ctype == 2:
        rgba[3::4] = b"\xff" * (w * h)
    elif ctype == 3:
        palette = [(i * 50, 255 - i * 50, 7) for i in range(5)]
        for i in range(w * h):
            rgba[4 * i:4 * i + 3] = bytes(palette[(i * 3) % 5])
        rgba[3::4] = b"\xff" * (w * h)
    elif ctype == 4:
        for i in range(0, len(rgba), 4):
            rgba[i + 1] = rgba[i + 2] = rgba[i]
    data = encode(w, h, bytes(rgba), colour_type=ctype, filters=(0, 1, 2, 3, 4), palette=palette)
    W, H, out = ac.decode_png(data)
    assert (W, H) == (w, h)
    expect = bytes(rgba)
    if ctype == 0:
        expect = bytes(v for i in range(0, len(rgba), 4) for v in (rgba[i], rgba[i], rgba[i], 255))
    if ctype == 4:
        expect = bytes(v for i in range(0, len(rgba), 4) for v in (rgba[i], rgba[i], rgba[i], rgba[i + 3]))
    assert out == expect


def test_decode_rejects_non_png():
    with pytest.raises(ValueError):
        ac.decode_png(b"GIF89a" + b"\x00" * 20)


def test_pixel_reads_rgba():
    rgba = solid(3, 2, (10, 20, 30), 200)
    assert ac.pixel(rgba, 3, 2, 1) == (10, 20, 30, 200)


def test_digest_changes_with_content_and_is_stable(tmp_path):
    d = tmp_path / "screens"
    d.mkdir()
    (d / "a.tr.html").write_text("<p>a</p>")
    first = ac.screens_digest(d)
    assert ac.screens_digest(d) == first
    (d / "a.tr.html").write_text("<p>b</p>")
    assert ac.screens_digest(d) != first
    assert ac.screens_digest(tmp_path / "missing") == ac.screens_digest(tmp_path / "missing")


def test_result_roundtrip_and_problems(tmp_path):
    p = tmp_path / "AU1.json"
    assert ac.load_result(p) is None
    res = ac.write_result(p, "AU1", "t", [], "abc")
    assert res["pass"] is True and ac.load_result(p) == res
    assert ac.result_problems(res, "AU1", "abc") == []
    assert ac.result_problems(None, "AU1", "abc")[0].startswith("AU1 automation result missing")
    assert "names another check" in ac.result_problems(res, "AU2", "abc")[0]
    assert "stale" in ac.result_problems(res, "AU1", "xyz")[0]
    assert ac.result_problems(res, "AU1", None) == []
    failing = ac.write_result(p, "AU1", "t", ["bad"], "abc")
    assert failing["pass"] is False
    assert "fails" in ac.result_problems(failing, "AU1", "abc")[0]


def test_result_path(tmp_path):
    assert ac.result_path(tmp_path, "AU5") == tmp_path / "self-check" / "auto" / "AU5.json"


def test_css_rgb_parsing():
    assert ac.parse_css_rgb("rgb(1, 2, 3)") == (1.0, 2.0, 3.0, 1.0)
    assert ac.parse_css_rgb("rgba(1 2 3 / 50%)") == (1.0, 2.0, 3.0, 0.5)
    assert ac.parse_css_rgb("rgba(1, 2, 3, 0.25)")[3] == 0.25
    assert ac.parse_css_rgb("transparent") is None
    assert ac.parse_css_rgb(None) is None


def test_hex_and_colour_maths():
    assert ac.hex_to_rgb("#fff") == (255, 255, 255)
    assert ac.hex_to_rgb("#1B2F52") == (0x1B, 0x2F, 0x52)
    lab = ac.srgb_to_lab((27, 47, 82))
    assert ac.delta_e(lab, lab) == 0
    assert ac.delta_e(ac.srgb_to_lab((0, 0, 0)), ac.srgb_to_lab((255, 255, 255))) > 90
    L, C, H = ac.srgb_to_oklch((0, 0, 0))
    assert L == pytest.approx(0, abs=1e-6) and C == pytest.approx(0, abs=1e-6)
    L, C, H = ac.srgb_to_oklch((0x1B, 0x2F, 0x52))
    assert L == pytest.approx(0.308, abs=0.01) and H == pytest.approx(260.9, abs=2)
    assert ac.hue_in(261, [240, 280]) and not ac.hue_in(223, [240, 280])


def test_kmeans_finds_two_clusters():
    pts = [(10, 10, 10)] * 30 + [(200, 200, 200)] * 10
    clusters = ac.kmeans(pts, k=2)
    assert [c for _, c in clusters] == [30, 10]
    assert clusters[0][0] == (10, 10, 10)
    assert ac.kmeans([]) == []


def test_opaque_points_respect_alpha():
    rgba = bytes([1, 2, 3, 255, 4, 5, 6, 0])
    assert ac.opaque_rgb_points(rgba, 2, 1) == [(1, 2, 3)]
