"""Dependency-light helpers shared by the TTS runner scripts (sentence split, silence trim).

The runners execute under `python -I` in their own venvs, so they load this file by path
rather than importing the cimcime package. numpy is imported lazily so the helpers that do
not need it stay testable in the main env."""
import re

SENTENCE_GAP_SECONDS = 0.06
TRIM_THRESHOLD = 0.02  # fraction of the clip's peak
TRIM_KEEP_SECONDS = 0.03


def split_sentences(text: str) -> list[str]:
    """Split at sentence-ending marks, keeping the mark; drops pieces with no word characters."""
    parts = re.findall(r"[^.!?…]+(?:\.\.\.|[.!?…])*", " ".join(text.split()))
    return [p.strip() for p in parts if re.search(r"\w", p)]


def trim_silence(audio, sr: int, threshold: float = TRIM_THRESHOLD, keep: float = TRIM_KEEP_SECONDS):
    """Cut leading/trailing samples below threshold*peak, keeping `keep` seconds of margin."""
    import numpy as np

    a = np.asarray(audio, dtype="float32").reshape(-1)
    if a.size == 0:
        return a
    idx = np.where(np.abs(a) > threshold * np.abs(a).max())[0]
    if len(idx) == 0:
        return a
    pad = int(keep * sr)
    return a[max(0, idx[0] - pad): idx[-1] + 1 + pad]


def join_with_gaps(clips: list, sr: int, gap: float = SENTENCE_GAP_SECONDS):
    import numpy as np

    pause = np.zeros(int(gap * sr), dtype="float32")
    out = []
    for i, clip in enumerate(clips):
        if i:
            out.append(pause)
        out.append(clip)
    return np.concatenate(out).astype("float32")
