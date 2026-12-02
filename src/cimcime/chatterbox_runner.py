"""Runs inside the chatterbox venv (not the cimcime env), via `python -I`.
argv: text_file out_wav ref_wav.

Renders per sentence with mlx-community/chatterbox-multilingual-v3 (Turkish), trims each
sentence's edge silence and joins with short gaps. Tempo is applied afterwards by voice.py."""
import importlib.util
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from mlx_audio.tts.utils import load_model

_spec = importlib.util.spec_from_file_location("tts_audio", Path(__file__).with_name("tts_audio.py"))
tts_audio = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tts_audio)

text = open(sys.argv[1], encoding="utf-8").read().strip()
model = load_model("mlx-community/chatterbox-multilingual-v3")
sr = model.sample_rate
clips = []
for sentence in tts_audio.split_sentences(text) or [text]:
    parts = [
        np.array(r.audio).reshape(-1)
        for r in model.generate(text=sentence, ref_audio=sys.argv[3], lang_code="tr", exaggeration=0.7, cfg_weight=0.3)
    ]
    clips.append(tts_audio.trim_silence(np.concatenate(parts), sr))
sf.write(sys.argv[2], tts_audio.join_with_gaps(clips, sr), sr)
