"""Runs inside the yazgi venv (not the cimcime env), via `python -I`. argv: text_file out_wav voice.

Renders per sentence, trims each sentence's edge silence and joins with short gaps."""
import importlib.util
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from yazgi_tts import YazgiTTS

_spec = importlib.util.spec_from_file_location("tts_audio", Path(__file__).with_name("tts_audio.py"))
tts_audio = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tts_audio)

text = open(sys.argv[1], encoding="utf-8").read().strip()
engine = YazgiTTS()
clips, sr = [], 24000
for sentence in tts_audio.split_sentences(text) or [text]:
    audio = engine.say(sentence, voice=sys.argv[3])
    a, sr = (audio[0], audio[1]) if isinstance(audio, tuple) else (audio, 24000)
    clips.append(tts_audio.trim_silence(np.asarray(a, dtype="float32"), sr))
sf.write(sys.argv[2], tts_audio.join_with_gaps(clips, sr), sr)
