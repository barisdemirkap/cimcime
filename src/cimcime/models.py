"""Model ids behind the `opus` and `sonnet` aliases. Pure, stdlib-only (model_hook imports it as a bare script).

Owner decision 2026-12-22: Opus means Opus 5.6 and Sonnet means Sonnet 5.6 everywhere; the tier structure
(haiku / sonnet / opus / fable) stays. Cimcime keeps passing aliases (`--model opus`, agent frontmatter
`model: sonnet`, the picker's output); Claude Code resolves them through ALIAS_ENV, set in the `env` block of
~/.claude/settings.json (see .claude/settings.owner.example.json). `cimcime doctor` warns when it is missing.
Haiku and Fable are not mapped: they stay on Claude Code's default for the alias.
"""
from __future__ import annotations

import re

MODEL_IDS = {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6"}

# Claude Code reads these to resolve the aliases (Agent tool, frontmatter, `claude -p --model <alias>`).
ALIAS_ENV = {
    "ANTHROPIC_DEFAULT_OPUS_MODEL": MODEL_IDS["opus"],
    "ANTHROPIC_DEFAULT_SONNET_MODEL": MODEL_IDS["sonnet"],
}

_FAMILY = re.compile(r"^(?:claude-)?(?:\d+(?:[-.]\d+)*-)?(haiku|sonnet|opus|fable)\b", re.IGNORECASE)


def family(model: object) -> str | None:
    """The alias family of a model alias or id (`claude-opus-5-6` -> `opus`, `claude-3-5-sonnet-x` -> `sonnet`),
    or None when it is not a Claude model name (`<synthetic>`, `unknown`, empty)."""
    m = _FAMILY.match(str(model or "").strip())
    return m.group(1).lower() if m else None


def stale_id(model: object) -> str | None:
    """The alias to use instead when `model` is a full opus/sonnet id other than the current one
    (`claude-opus-5-5` -> `opus`); None for aliases, current ids and every other model."""
    text = str(model or "").strip().lower()
    fam = family(text)
    if fam not in MODEL_IDS or not text.startswith("claude-") or text == MODEL_IDS[fam]:
        return None
    return fam
