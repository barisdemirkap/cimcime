"""Pronunciation fixes applied to text before TTS (owner feedback m1990/m1993).

The Turkish voice reads acronyms as words ("dns") and may mangle the name. Respell them so
the voice says English letter names. Display text is untouched; only the spoken copy changes."""
import re

NAME_RESPELL = {"Cimcime": "Cimcime"}  # owner demonstrated the name (m1990); tune here after feedback
LETTERS = {
    "A": "ey", "B": "bi", "C": "si", "D": "di", "E": "i", "F": "ef", "G": "ci", "H": "eyç",
    "I": "ay", "J": "cey", "K": "key", "L": "el", "M": "em", "N": "en", "O": "o", "P": "pi",
    "Q": "kyu", "R": "ar", "S": "es", "T": "ti", "U": "yu", "V": "vi", "W": "dabılyu",
    "X": "eks", "Y": "vay", "Z": "zi",
}
# Acronyms spoken as words rather than letters stay as-is.
AS_WORDS = {"NASA", "JSON"}
_ACRONYM = re.compile(r"\b[A-Z]{2,6}s?\b")


def _spell(m: re.Match) -> str:
    word = m.group(0)
    if word in AS_WORDS:
        return word
    plural = word.endswith("s") and len(word) > 2 and word[:-1].isupper()
    core = word[:-1] if plural else word
    return "".join(LETTERS[c] for c in core) + ("'lar" if plural else "")


def apply(text: str) -> str:
    for src, dst in NAME_RESPELL.items():
        text = text.replace(src, dst)
    return _ACRONYM.sub(_spell, text)
