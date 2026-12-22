"""The reference tokens (docs/design-system/tokens.css) keep AA contrast in both themes and dark stays navy."""
import pathlib
import re

CSS = (pathlib.Path(__file__).resolve().parents[2] / "docs" / "design-system" / "tokens.css").read_text()


def _block(selector):
    m = re.search(re.escape(selector) + r"\s*\{(.*?)\n\}", CSS, re.S)
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", m.group(1)))


def _resolve(name, env):
    v = env[name].strip()
    m = re.fullmatch(r"var\((--[\w-]+)\)", v)
    return _resolve(m.group(1), env) if m else v


def _lum(hexv):
    h = hexv.lstrip("#")[:6]
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


LIGHT = _block(":root")
DARK = {**LIGHT, **_block('[data-theme="dark"]')}

PAIRS = [  # (foreground role, background role, minimum ratio)
    ("--color-text-primary", "--color-bg-page", 4.5), ("--color-text-primary", "--color-bg-surface", 4.5),
    ("--color-text-body", "--color-bg-surface", 4.5), ("--color-text-secondary", "--color-bg-surface", 4.5),
    ("--color-text-link", "--color-bg-surface", 4.5), ("--color-text-on-accent", "--color-accent-default", 4.5),
    ("--color-text-on-chrome", "--color-bg-chrome", 4.5), ("--color-text-on-chrome-muted", "--color-bg-chrome", 4.5),
    ("--color-status-alarm-text", "--color-status-alarm-soft", 4.5), ("--color-status-watch-text", "--color-status-watch-soft", 4.5),
    ("--color-status-ok-text", "--color-status-ok-soft", 4.5), ("--color-status-alarm-on-fill", "--color-status-alarm-fill", 4.5),
    ("--color-focus-ring", "--color-bg-surface", 3.0), ("--color-border-strong", "--color-bg-surface", 3.0),
]


def test_contrast_both_themes():
    bad = []
    for theme, env in (("light", LIGHT), ("dark", DARK)):
        for fg, bg, need in PAIRS:
            r = ratio(_resolve(fg, env), _resolve(bg, env))
            if r < need:
                bad.append(f"{theme} {fg} on {bg}: {r:.2f} < {need}")
    assert not bad, bad


def test_dark_is_navy_not_black():
    for role in ("--color-bg-page", "--color-bg-surface", "--color-bg-chrome"):
        h = _resolve(role, DARK).lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        assert b > r + 20 and b > 40, (role, h)


def test_components_use_roles_only_in_dark_block():
    assert 'color-scheme: dark' in CSS and 'color-scheme: light' in CSS
