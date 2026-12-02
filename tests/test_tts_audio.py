import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "tts_audio", Path(__file__).parent.parent / "src" / "cimcime" / "tts_audio.py"
)
tts_audio = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tts_audio)


def test_split_sentences_keeps_marks_and_drops_empty():
    assert tts_audio.split_sentences("Merhaba! Ben Cimcime.  Nasılsın?? ...") == [
        "Merhaba!", "Ben Cimcime.", "Nasılsın??",
    ]


def test_split_sentences_without_marks_is_one_sentence():
    assert tts_audio.split_sentences("tek cümle") == ["tek cümle"]


def test_trim_silence_cuts_edges_keeping_margin():
    np = pytest.importorskip("numpy")
    sr = 1000
    a = np.zeros(1000, dtype="float32")
    a[400:600] = 1.0
    out = tts_audio.trim_silence(a, sr)
    assert len(out) == 200 + 2 * 30


def test_trim_silence_all_silent_unchanged():
    np = pytest.importorskip("numpy")
    a = np.zeros(100, dtype="float32")
    assert len(tts_audio.trim_silence(a, 1000)) == 100


def test_join_with_gaps_inserts_pause_between_clips_only():
    np = pytest.importorskip("numpy")
    out = tts_audio.join_with_gaps([np.ones(10), np.ones(10)], 1000, gap=0.06)
    assert len(out) == 10 + 60 + 10
