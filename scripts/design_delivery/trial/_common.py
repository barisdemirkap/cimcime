"""Shared helpers for the trial rubric tools (criteria 2 and 3). Deterministic: no network, fixed viewports."""
import json, pathlib, sys, hashlib

VIEWPORTS = {360: 800, 768: 1024, 1280: 800}  # same sizes as the delivery's build/render.py


def delivery_dir(arg):
    p = pathlib.Path(arg).expanduser().resolve()
    if not (p / "screens").is_dir() or not (p / "tokens.json").is_file():
        sys.exit(f"{p} is not a delivery directory (needs screens/ and tokens.json)")
    return p


def screen_files(d):
    return sorted((d / "screens").glob("*.html"))


def lang_of(path):
    return path.name.split(".")[-2]  # name.<lang>.html


def write_json(path, obj):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def sha256(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def plain_value(v):
    """DTCG 2025.10 object values -> the plain string older tokens.json files carry.
    colour {colorSpace, components, hex} -> hex; dimension/duration {value, unit} -> '<value><unit>'.
    Anything else (strings, numbers, lists) is returned unchanged."""
    if isinstance(v, dict):
        if "hex" in v:
            return v["hex"]
        if "value" in v and "unit" in v:
            n = v["value"]
            if isinstance(n, float) and n == int(n):
                n = int(n)
            return f"{n}{v['unit']}"
    return v


def flatten_tokens(d):
    """tokens.json (DTCG) -> {'color.ink': value, ...}; var name is '--' + dotted path with '.' -> '-'."""
    out = {}
    def walk(n, p):
        for k, v in n.items():
            if k.startswith("$"):
                continue
            if "$value" in v:
                out[p + k] = plain_value(v["$value"])
            else:
                walk(v, p + k + ".")
    walk(d, "")
    return out


def hex_to_rgba(h):
    h = h.lstrip("#")
    if len(h) in (3, 4):
        h = "".join(c * 2 for c in h)
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
    return (r, g, b, round(a, 2))
